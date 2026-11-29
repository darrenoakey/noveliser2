"""Read the finished novel as a reader, then repair and reread it.

The editor is deliberately separate from the writer. It sees the accepted
manuscript in story order, not the planning conversation or rejected drafts,
and reports every place a reader would stop and say "hang on, what just
happened?", "who's that?" or "how did they get there?", each anchored to an
exact quoted passage with a proposed repair.

A section editor then sees the scene's numbered speaker-tagged lines and
returns replacements only for the line ranges containing each quoted passage;
code splices them in, so tagged lines (and audio) stay correct and the model
never retypes the scene. A revision is accepted only when every changed word
falls inside the quoted passages and each passage was actually changed;
anything else is rejected and journaled, keeping the scene.

After an edit round a fresh reviewer rereads the whole book. A clean rereview
ends the loop, so the ideal run is review -> edit -> clean rereview. At most
``MAX_EDIT_ROUNDS`` edit rounds run; the last one is still verified by a
rereview, and whatever that final reader still flags is recorded as unresolved
rather than presented as clean.

``continuity_report.json`` is the durable journal. Every accepted edit is
journaled before its section checkpoint is rewritten, and model responses are
cached by their full prompt, so a resumed run continues exactly where it
stopped without repeating paid work.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

from pydantic import ValidationError

from agentd3_client import create_subagent, run_to_completion
from brain import _extract_json
from models import ChapterPlan, ContinuityIssue, WritingStyle

MAX_EDIT_ROUNDS = 3
REPORT_NAME = "continuity_report.json"

_REVIEW_SYSTEM = """You are the independent editor of a finished novel. Read as an ordinary reader, not as a planner, critic or assistant.

Do not take actions, call tools, inspect other books or consult any conversation memory. The supplied manuscript and story plan are your only evidence.

Read the COMPLETE manuscript from beginning to end, in order. Mark every place where you stop and think "hang on, what just happened?", "who's that?", "how did they get from there to there?", or "why did they do that?". Look specifically for:
- events, revelations or decisions that are missing or happen off the page without a deliberate transition;
- unclear motives, knowledge, causes and consequences, including a reaction before its cause is shown;
- jumps in time, place, travel, injury, possession, information or emotional state without a bridge;
- characters who are unidentified, confused with another character, suddenly absent/present, or inconsistent in voice, ability, relationship or history;
- contradictions in facts, objects, rules, chronology or the state of a scene;
- setups/payoffs, promises, threats or practical goals that disappear without consequence;
- chapter and scene boundaries that fail to orient the reader.

Find ALL such problems in this one pass; there may be no second chance. Do NOT invent new canon to explain a gap. Prefer the smallest repair supported by text already in the novel. Do not flag mere personal taste, normal ambiguity, deliberate restraint, repetition, rhythm, imagery or prose polish unless it actually causes a story-comprehension discontinuity. Do not demand that every minor character receive a biography. A deliberate reveal or unexplained mystery is not a defect if the text handles it coherently.

Return a JSON object with exactly two keys:
{"issues": [...], "notes": "..."}
Each issue must have exactly these keys:
{"id": "r1", "category": "gap", "location": "ch2.s1 — short description", "problem": "the reader reaction and why it occurs", "edit_instruction": "a precise, minimal local repair", "section_id": "ch2.s1", "quote": "exact current prose", "replacement": "complete replacement prose", "status": "open"}
category is one of: discontinuity, gap, identity, motivation, causality, transition, contradiction, payoff.
section_id is the label shown in the manuscript, such as ch2.s1. quote MUST be copied character-for-character from that section, MUST occur only once in it, and should be one to three whole sentences at the point where the repair belongs (to add a bridge, quote the sentence it attaches to and include that sentence in the replacement). replacement is the complete new prose for the quoted passage. Preserve plot events, chronology, character identities, established facts and the author's voice. If nothing needs repair, return {"issues": [], "notes": "No reader-blocking discontinuities found."}. Output only JSON, no markdown fence or commentary."""

_EDITOR_SYSTEM = """You are a continuity editor applying a reader's precise change requests to one scene of literary fiction.

You are NOT an agent or assistant. Do not take actions, call tools, or consult other conversations. The scene, the cast and the supplied requests are your only evidence.

The scene is given as numbered speaker-tagged lines: NARRATOR for narration (including dialogue attributions such as "he said"), a cast name for words spoken aloud. Each request quotes a passage and proposes replacement prose. For each request, choose the smallest run of consecutive lines that contains the quoted passage and rewrite just those lines: use the proposed replacement, adjusting its wording only where needed to fit the neighbouring sentences, the scene's voice and accepted canon. Every word in those lines outside the quoted passage must stay exactly as it is, including attributions. Do not add a recap, moral, new subplot, new character or exposition dump.

Return a JSON object {"changes": [...]} with exactly one change per request:
{"id": "r1", "first_line": 12, "last_line": 13, "lines": [{"speaker": "NARRATOR", "text": "..."}, ...]}
first_line and last_line are the inclusive numbers of the lines being replaced; lines is their complete replacement, in order. Spoken text carries no quotation marks. Changes must not overlap. If a request cannot be done without contradicting the scene or canon, return {"error": "..."} explaining why. Output only JSON, no markdown fence or commentary."""

Call = Callable[[Path, dict, str, str, str], dict]


class ContinuityEditError(RuntimeError):
    """A review or edit could not be applied safely."""


# ##################################################################
# durable io

def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _load_response(path: Path, identity: dict) -> dict | None:
    """A cache hit must match the entire prompt and model, not just its filename."""
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if cached.get("identity") != identity or not isinstance(cached.get("response"), dict):
        return None
    return cached["response"]


def _recorded_call(path: Path, identity: dict, prompt: str, system: str, title: str) -> dict:
    cached = _load_response(path, identity)
    if cached is not None:
        return cached
    conversation = create_subagent(system_prompt=system, title=title)
    raw = run_to_completion(conversation, prompt)
    try:
        response = _extract_json(raw)
    except (TypeError, ValueError) as exc:
        raise ContinuityEditError(f"{title} returned invalid JSON: {exc}") from exc
    _atomic_json(path, {"identity": identity, "response": response})
    return response


def _cache_path(novel_dir: Path, kind: str, identity: dict) -> Path:
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return novel_dir / "continuity_cache" / kind / f"{digest}.json"


def _model_identity(stage: str) -> dict:
    # Include the effective configured model as well as any explicit override.
    from agentd3_client import _api_base, _overrides, get_prose_model

    return {
        "stage": stage,
        "prose_model": get_prose_model(),
        "api_base": _api_base(),
        "prose_model_override": _overrides.get("prose_model"),
    }


# ##################################################################
# review

def _render_story_context(chapter_plan: ChapterPlan, writing_style: WritingStyle) -> str:
    chapters = "\n".join(
        f"Chapter {chapter.number}: {chapter.title}\n"
        f"  Starts: {chapter.opening_situation}\n"
        f"  Goal: {chapter.chapter_goal}\n"
        f"  Key events: {'; '.join(chapter.key_events)}\n"
        f"  Ends: {chapter.closing_situation}"
        for chapter in chapter_plan.chapters
    )
    return (
        f"STORY PLAN (the author's intent; judge the prose as a reader receives it):\n{chapters}\n\n"
        f"WRITING STYLE (repairs must preserve it):\n{writing_style.style_description}\n"
        f"Tone: {writing_style.tone}\nVoice: {writing_style.voice}\nViewpoint: {writing_style.narrative_distance}"
    )


def _section_key(section_id: str) -> tuple[int, int]:
    match = re.fullmatch(r"ch(\d+)\.s(\d+)", section_id)
    if not match:
        raise ContinuityEditError(f"Invalid section id: {section_id}")
    return int(match.group(1)), int(match.group(2))


def _render_manuscript(sections: dict[str, dict]) -> str:
    return "\n\n".join(
        f"<<<{section_id} | Chapter {sections[section_id]['chapter_number']}: "
        f"{sections[section_id]['chapter_title']}>>>\n{sections[section_id]['text']}"
        for section_id in sorted(sections, key=_section_key)
    )


def _validate_issues(response: dict, sections: dict[str, dict]) -> tuple[list[ContinuityIssue], list[dict]]:
    """Split a review into editable issues and reader problems that cannot be anchored.

    A malformed review structure fails closed. An individual issue whose anchor
    is not exact, unique prose is still a reader problem, so it is kept (and
    keeps the review from being clean) but is not sent to the section editor.
    """
    if not isinstance(response.get("issues"), list) or not isinstance(response.get("notes"), str):
        raise ContinuityEditError("Continuity review must contain an issues list and notes string")
    issues: list[ContinuityIssue] = []
    unanchored: list[dict] = []
    ids: set[str] = set()
    for raw in response["issues"]:
        try:
            issue = ContinuityIssue.model_validate(raw)
        except ValidationError as exc:
            unanchored.append({"issue": raw, "reason": f"invalid issue: {exc.errors()[0]['msg']}"})
            continue
        if issue.id in ids:
            issue = issue.model_copy(update={"id": f"{issue.id}-{len(ids) + 1}"})
        ids.add(issue.id)
        reason = None
        if issue.section_id not in sections:
            reason = f"unknown section {issue.section_id}"
        elif (count := sections[issue.section_id]["text"].count(issue.quote)) != 1:
            reason = f"quote occurs {count} times in {issue.section_id}"
        elif issue.replacement.strip() == issue.quote.strip():
            reason = "replacement does not change the quoted prose"
        if reason:
            unanchored.append({"issue": issue.model_dump(), "reason": reason})
        else:
            issues.append(issue)
    return issues, unanchored


def review_manuscript(
    novel_dir: Path,
    sections: dict[str, dict],
    chapter_plan: ChapterPlan,
    writing_style: WritingStyle,
    call: Call | None = None,
) -> tuple[list[ContinuityIssue], list[dict], str]:
    """One fresh reader pass over the complete current manuscript."""
    story = _render_story_context(chapter_plan, writing_style)
    manuscript = _render_manuscript(sections)
    identity = {**_model_identity("continuity-review"), "manuscript": manuscript, "story": story}
    response = (call or _recorded_call)(
        _cache_path(novel_dir, "reviews", identity),
        identity,
        f"{story}\n\nRead this complete manuscript in order and return the JSON review now.\n\n{manuscript}",
        _REVIEW_SYSTEM,
        f"noveliser2 continuity review {len(sections)} sections",
    )
    issues, unanchored = _validate_issues(response, sections)
    return issues, unanchored, response["notes"].strip()


# ##################################################################
# edit

_WORD = re.compile(r"\w+(?:['’]\w+)*")


def _words(text: str) -> list[tuple[str, int, int]]:
    return [(match.group().lower(), match.start(), match.end()) for match in _WORD.finditer(text)]


def _local_insertion(words: list[str], owner: list, gap: int, inserted: list[str]) -> list[str]:
    """Quoted passages an insertion abuts, at any equivalent diff position.

    Inserting "she must have ... ankle she" after "tongs. She" is the same
    edit as inserting "she must have ... ankle" after "tongs.": a word diff
    may place an insertion anywhere it can slide across repeated words.
    """
    positions, segment, position = {gap}, list(inserted), gap
    while position > 0 and segment[-1] == words[position - 1]:
        segment = [words[position - 1], *segment[:-1]]
        position -= 1
        positions.add(position)
    segment, position = list(inserted), gap
    while position < len(words) and segment[0] == words[position]:
        segment = [*segment[1:], words[position]]
        position += 1
        positions.add(position)
    return sorted({owner[k] for p in positions for k in (p - 1, p) if 0 <= k < len(owner) and owner[k]})


def _local_deletion(words: list[str], owner: list, start: int, end: int) -> list[str]:
    """Quoted passages wholly containing a deletion at any equivalent position."""
    size, windows = end - start, {start}
    k = start
    while k > 0 and words[k - 1] == words[k + size - 1]:
        k -= 1
        windows.add(k)
    k = start
    while k + size < len(words) and words[k] == words[k + size]:
        k += 1
        windows.add(k)
    for k in sorted(windows):
        if None not in owner[k:k + size]:
            return sorted(set(owner[k:k + size]))
    return []


def check_local_edit(original: str, revised: str, issues: list[ContinuityIssue]) -> None:
    """Fail unless the revision changes every quoted passage and nothing else.

    Comparison is word-level, so quotation marks, paragraph breaks and other
    punctuation that move when narration is re-tagged do not count as edits,
    but any reworded, added or dropped word outside a quoted passage does.
    """
    spans = []
    for issue in issues:
        if original.count(issue.quote) != 1:
            raise ContinuityEditError(f"{issue.id} anchor no longer occurs exactly once")
        start = original.index(issue.quote)
        spans.append((start, start + len(issue.quote), issue.id))
    before, after = _words(original), _words(revised)
    owner = [next((issue_id for start, end, issue_id in spans if s < end and e > start), None)
             for _, s, e in before]
    words_before, words_after = [w for w, _, _ in before], [w for w, _, _ in after]
    changed: set[str] = set()
    matcher = difflib.SequenceMatcher(None, words_before, words_after, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            # Replaced words must all belong to quoted passages.
            touched = owner[i1:i2] if None not in owner[i1:i2] else []
        elif tag == "delete":
            touched = _local_deletion(words_before, owner, i1, i2)
        else:
            touched = _local_insertion(words_before, owner, i1, words_after[j1:j2])
        if not touched:
            context = " ".join(words_before[max(i1 - 4, 0):i2 + 4])
            raise ContinuityEditError(f"edit changed prose outside the requested passages near: {context!r}")
        changed.update(touched)
    missing = sorted({issue_id for _, _, issue_id in spans} - changed)
    if missing:
        raise ContinuityEditError(f"edit left requested passages unchanged: {', '.join(missing)}")


def _render_cast(characters: list) -> str:
    return "\n".join(f"- {character.name}: {character.biography}" for character in characters)


def _clean_line(line) -> dict:
    if not isinstance(line, dict) or not isinstance(line.get("speaker"), str) or not isinstance(line.get("text"), str):
        raise ContinuityEditError("edit contains an invalid tagged line")
    speaker, text = line["speaker"].strip(), line["text"].strip()
    if not speaker or not text:
        raise ContinuityEditError("edit contains a blank tagged line")
    return {"speaker": speaker, "text": text}


def _splice(lines: list[dict], response: dict, issues: list[ContinuityIssue]) -> list[dict]:
    """Replace each requested line range; ranges are validated, never guessed."""
    if "error" in response:
        raise ContinuityEditError(f"editor declined: {response['error']}")
    changes = response.get("changes")
    if not isinstance(changes, list) or sorted(str(c.get("id")) for c in changes if isinstance(c, dict)) != sorted(
        issue.id for issue in issues
    ) or len(changes) != len(issues):
        raise ContinuityEditError("edit must return exactly one change per request")
    spans = []
    for change in changes:
        first, last, replacement = change.get("first_line"), change.get("last_line"), change.get("lines")
        if not all(isinstance(n, int) and not isinstance(n, bool) for n in (first, last)) or not 0 <= first <= last < len(lines):
            raise ContinuityEditError(f"{change['id']} has an invalid line range")
        if not isinstance(replacement, list) or not replacement:
            raise ContinuityEditError(f"{change['id']} has no replacement lines")
        spans.append((first, last, [_clean_line(line) for line in replacement]))
    spans.sort()
    if any(previous[1] >= current[0] for previous, current in pairwise(spans)):
        raise ContinuityEditError("edit changes overlap")
    revised = list(lines)
    for first, last, replacement in reversed(spans):
        revised[first:last + 1] = replacement
    return revised


def _section_lines(novel_dir: Path, section: dict) -> list[dict]:
    """The section's accepted tagged lines; a pre-tagging checkpoint is narration."""
    data = json.loads(_checkpoint(novel_dir, section["section_id"]).read_text(encoding="utf-8"))
    lines = data.get("lines") or [
        {"speaker": "NARRATOR", "text": paragraph.strip()}
        for paragraph in data["text"].split("\n\n") if paragraph.strip()
    ]
    return [_clean_line(line) for line in lines]


def edit_section(
    novel_dir: Path,
    section: dict,
    issues: list[ContinuityIssue],
    characters: list,
    call: Call | None = None,
) -> dict:
    """Apply one scene's reader repairs; return its accepted text and tagged lines."""
    from sanitize import sanitize_prose
    from write_section import _prose_from_lines

    lines = _section_lines(novel_dir, section)
    requests = [
        {key: issue.model_dump()[key] for key in ("id", "problem", "edit_instruction", "quote", "replacement")}
        for issue in issues
    ]
    cast = _render_cast(characters)
    numbered = "\n".join(f"{number}. {line['speaker']}: {line['text']}" for number, line in enumerate(lines))
    identity = {
        **_model_identity("continuity-edit"),
        "section_id": section["section_id"],
        "lines": lines,
        "requests": requests,
        "cast": cast,
    }
    response = (call or _recorded_call)(
        _cache_path(novel_dir, "edits", identity),
        identity,
        "Apply every request to this scene and return the JSON line changes.\n\n"
        f"SCENE {section['section_id']}:\n{numbered}\n\n"
        f"CAST:\n{cast}\n\nREQUESTS:\n{json.dumps(requests, indent=2, ensure_ascii=False)}",
        _EDITOR_SYSTEM,
        f"noveliser2 continuity edit {section['section_id']}",
    )
    revised_lines = _splice(lines, response, issues)
    # Compare like with like: the accepted scene and its revision, both
    # rendered from tagged lines exactly as the writer renders them.
    original = sanitize_prose(_prose_from_lines(lines))
    revised = sanitize_prose(_prose_from_lines(revised_lines))
    check_local_edit(original, revised, issues)
    return {"text": revised, "lines": revised_lines}


# ##################################################################
# section checkpoints

def _checkpoint(novel_dir: Path, section_id: str) -> Path:
    from record import _step_file_name

    chapter, number = _section_key(section_id)
    # The same step name the pipeline records each accepted section under.
    return novel_dir / _step_file_name(f"Write chapter {chapter} section {number}")


def _apply_to_checkpoint(novel_dir: Path, section_id: str, edit: dict) -> None:
    """Idempotently write an accepted repair into the section's checkpoint."""
    path = _checkpoint(novel_dir, section_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("text") == edit["text"] and data.get("lines") == edit["lines"]:
        return
    review = dict(data.get("review") or {})
    review.setdefault("continuity_edits", []).append({"issue_ids": edit["issue_ids"]})
    data.update(text=edit["text"], lines=edit["lines"], review=review)
    _atomic_json(path, data)


def _accepted_edits(journal: dict):
    for review in journal.get("reviews", []):
        for edit in review.get("edits", []):
            if "text" in edit:
                yield edit


# ##################################################################
# loop

def _load_journal(novel_dir: Path, max_rounds: int) -> dict:
    path = novel_dir / REPORT_NAME
    if not path.exists():
        return {"status": "in_progress", "max_rounds": max_rounds, "rounds_used": 0,
                "unresolved_issues": [], "reviews": []}
    journal = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(journal.get("reviews"), list) or journal.get("status") not in {"in_progress", "clean", "unresolved"}:
        raise ContinuityEditError(f"{path} is not a continuity edit journal")
    if journal["status"] == "in_progress":
        # A resumed run may lower or raise the cap; never beyond what is done.
        journal["max_rounds"] = max(max_rounds, journal["rounds_used"])
    return journal


def edit_novel(
    novel_dir: Path,
    chapter_plan: ChapterPlan,
    content_by_chapter: dict[int, dict[int, str]],
    characters: list,
    writing_style: WritingStyle,
    max_rounds: int = MAX_EDIT_ROUNDS,
    call: Call | None = None,
) -> dict:
    """Review, edit flagged scenes, reread; stop clean or after ``max_rounds`` edits.

    Continues ``continuity_report.json`` when present. ``content_by_chapter``
    is updated in place with every accepted repair, including on resume and
    when the journal is already complete.
    """
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or not 1 <= max_rounds <= MAX_EDIT_ROUNDS:
        raise ValueError(f"max_rounds must be between 1 and {MAX_EDIT_ROUNDS}")
    journal = _load_journal(novel_dir, max_rounds)
    report_path = novel_dir / REPORT_NAME

    titles = {chapter.number: chapter.title for chapter in chapter_plan.chapters}
    sections = {
        f"ch{chapter}.s{number}": {"section_id": f"ch{chapter}.s{number}", "chapter_number": chapter,
                                   "chapter_title": titles.get(chapter, ""), "text": text}
        for chapter, numbered in content_by_chapter.items()
        for number, text in numbered.items()
    }

    def accept(section_id: str, edit: dict) -> None:
        _apply_to_checkpoint(novel_dir, section_id, edit)
        chapter, number = _section_key(section_id)
        content_by_chapter[chapter][number] = edit["text"]
        sections[section_id]["text"] = edit["text"]

    for edit in _accepted_edits(journal):
        accept(edit["section_id"], edit)
    if journal["status"] != "in_progress":
        return journal

    while True:
        reviews = journal["reviews"]
        if reviews and not reviews[-1]["edits_complete"]:
            entry = reviews[-1]
            issues = [ContinuityIssue.model_validate(issue) for issue in entry["issues"]]
        else:
            issues, unanchored, notes = review_manuscript(novel_dir, sections, chapter_plan, writing_style, call=call)
            entry = {"review": len(reviews) + 1, "issues": [issue.model_dump() for issue in issues],
                     "unanchored": unanchored, "notes": notes, "edits": [], "edits_complete": False}
            reviews.append(entry)
            if not issues and not unanchored:
                entry["edits_complete"] = True
                journal.update(status="clean", unresolved_issues=[])
            elif journal["rounds_used"] >= journal["max_rounds"]:
                entry["edits_complete"] = True
                journal.update(status="unresolved", unresolved_issues=[
                    *({**issue.model_dump(), "status": "unresolved"} for issue in issues),
                    *({**item["issue"], "status": "unresolved", "reason": item["reason"]} for item in unanchored),
                ])
            else:
                journal["rounds_used"] += 1
            _atomic_json(report_path, journal)
            if journal["status"] != "in_progress":
                return journal

        by_section: dict[str, list[ContinuityIssue]] = {}
        for issue in issues:
            by_section.setdefault(issue.section_id, []).append(issue)
        done = {edit["section_id"] for edit in entry["edits"]}
        for section_id in sorted(set(by_section) - done, key=_section_key):
            issue_ids = [issue.id for issue in by_section[section_id]]
            try:
                edit = edit_section(novel_dir, sections[section_id], by_section[section_id], characters, call=call)
            except ContinuityEditError as exc:
                entry["edits"].append({"section_id": section_id, "issue_ids": issue_ids, "rejected": str(exc)})
                _atomic_json(report_path, journal)
                continue
            edit = {"section_id": section_id, "issue_ids": issue_ids, **edit}
            # Journal first: on interruption the replay restores this edit.
            entry["edits"].append(edit)
            _atomic_json(report_path, journal)
            accept(section_id, edit)
        entry["edits_complete"] = True
        _atomic_json(report_path, journal)
