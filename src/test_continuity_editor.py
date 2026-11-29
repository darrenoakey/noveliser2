"""Whole-book continuity loop tests using deterministic in-process editor calls.

The production boundary remains the real agentd3 client; only the model's
judgement is supplied here so early exit, iteration limits, rejection and
interruption can be tested exhaustively without network or production data.
"""

import json
from pathlib import Path

import pytest

from continuity_editor import (
    MAX_EDIT_ROUNDS,
    REPORT_NAME,
    ContinuityEditError,
    _recorded_call,
    check_local_edit,
    edit_novel,
    review_manuscript,
)
from models import (
    Chapter,
    ChapterPlan,
    Character,
    CharacterRole,
    ContinuityIssue,
    WritingStyle,
)

CROSSING = "The ferryman pulled the rope, and the boat crossed the river."


def _plan() -> ChapterPlan:
    return ChapterPlan(chapters=[
        Chapter(number=1, title="The river", opening_situation="Ista is at the foundry.",
                chapter_goal="Cross the river.", closing_situation="Ista reaches the far bank.",
                key_events=["A ferryman offers passage"]),
        Chapter(number=2, title="The bell", opening_situation="Ista is at the keep.",
                chapter_goal="Repair the bell.", closing_situation="The bell rings.",
                key_events=["Ista finds the crack"]),
    ])


def _style() -> WritingStyle:
    return WritingStyle(style_description="Material close-third fantasy.", tone="Plain", voice="Close",
                        pacing="Deliberate", narrative_distance="Ista", character_voices=[])


def _characters() -> list[Character]:
    return [Character(name="Ista", biography="An apprentice founder.", role=CharacterRole.PROTAGONIST,
                      traits=["observant"])]


def _content() -> dict[int, dict[int, str]]:
    return {1: {1: "Ista stepped into the ferry. The river took the boat.\n\nShe stood on the far bank."},
            2: {1: "At the keep, Ista opened the bell. The crack was waiting."}}


def _issue(section_id="ch1.s1", quote="The river took the boat.", replacement=CROSSING, issue_id="r1") -> dict:
    return {
        "id": issue_id, "category": "gap", "location": f"{section_id} — crossing",
        "problem": "The reader is suddenly across the river without the crossing.",
        "edit_instruction": "Show the ferryman making the crossing.", "section_id": section_id,
        "quote": quote, "replacement": replacement, "status": "open",
    }


def _tagged(prose: str) -> dict:
    return {"lines": [{"speaker": "NARRATOR", "text": paragraph} for paragraph in prose.split("\n\n")]}


def _seed(novel_dir: Path, content: dict[int, dict[int, str]]) -> None:
    for chapter, sections in content.items():
        for number, text in sections.items():
            (novel_dir / f"chapter_{chapter}_section_{number}.json").write_text(json.dumps({
                "text": text, "lines": _tagged(text)["lines"], "new_facts": [],
                "subagent_id": "conv-writer", "review": {"draft": "original"},
            }), encoding="utf-8")


def _changes(identity, rewrite=None) -> dict:
    """Edit-model stub: replace the line holding each quote, as instructed."""
    changes = []
    for request in identity["requests"]:
        number = next(n for n, line in enumerate(identity["lines"]) if request["quote"] in line["text"])
        line = identity["lines"][number]
        text = (rewrite or (lambda t, r: t.replace(r["quote"], r["replacement"])))(line["text"], request)
        changes.append({"id": request["id"], "first_line": number, "last_line": number,
                        "lines": [{"speaker": line["speaker"], "text": text}]})
    return {"changes": changes}


def _applying_editor(reviews):
    """A model stub: reviews come from ``reviews``; edits apply the replacements."""
    calls = []

    def call(_path, identity, prompt, _system, _title):
        calls.append(identity["stage"])
        if identity["stage"] == "continuity-review":
            return reviews.pop(0)
        return _changes(identity)

    return call, calls


def _run(tmp_path, content, call, **kwargs):
    return edit_novel(tmp_path, _plan(), content, _characters(), _style(), call=call, **kwargs)


def test_ideal_run_is_review_edit_clean_rereview(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    call, calls = _applying_editor([
        {"issues": [_issue()], "notes": "One missing crossing."},
        {"issues": [], "notes": "The crossing is now clear."},
    ])

    report = _run(tmp_path, content, call)

    assert report["status"] == "clean"
    assert report["rounds_used"] == 1
    assert calls == ["continuity-review", "continuity-edit", "continuity-review"]
    assert CROSSING in content[1][1]
    assert "She stood on the far bank." in content[1][1]
    saved = json.loads((tmp_path / "chapter_1_section_1.json").read_text())
    assert saved["text"] == content[1][1]
    assert saved["lines"][0] == {"speaker": "NARRATOR", "text": f"Ista stepped into the ferry. {CROSSING}"}
    assert saved["subagent_id"] == "conv-writer"
    assert saved["review"]["draft"] == "original"
    assert saved["review"]["continuity_edits"] == [{"issue_ids": ["r1"]}]
    assert json.loads((tmp_path / REPORT_NAME).read_text()) == report


def test_already_clean_book_stops_after_one_review(tmp_path: Path):
    call, calls = _applying_editor([{"issues": [], "notes": "No reader-blocking problems."}])
    report = _run(tmp_path, _content(), call)
    assert report["status"] == "clean"
    assert report["rounds_used"] == 0
    assert calls == ["continuity-review"]
    assert report["unresolved_issues"] == []


def test_cap_verifies_last_edit_round_and_reports_remaining_issues(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    reviews = [
        {"issues": [_issue("ch2.s1", "The crack was waiting." if n == 0 else f"Note {n}.",
                           f"The crack was waiting. Note {n + 1}." if n == 0 else f"Note {n + 1}.")],
         "notes": "Still confused."}
        for n in range(MAX_EDIT_ROUNDS + 1)
    ]
    call, calls = _applying_editor(reviews)

    report = _run(tmp_path, content, call)

    assert report["status"] == "unresolved"
    assert report["rounds_used"] == MAX_EDIT_ROUNDS
    assert calls.count("continuity-review") == MAX_EDIT_ROUNDS + 1
    assert calls.count("continuity-edit") == MAX_EDIT_ROUNDS
    assert [issue["status"] for issue in report["unresolved_issues"]] == ["unresolved"]
    assert content[2][1].endswith(f"Note {MAX_EDIT_ROUNDS}.")


def test_lower_cap_is_respected(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    call, calls = _applying_editor([
        {"issues": [_issue()], "notes": "Gap."},
        {"issues": [_issue("ch2.s1", "The crack was waiting.", "The crack she feared was waiting.")],
         "notes": "Another."},
    ])
    report = _run(tmp_path, content, call, max_rounds=1)
    assert report["status"] == "unresolved"
    assert calls == ["continuity-review", "continuity-edit", "continuity-review"]
    assert content[2][1] == _content()[2][1]


@pytest.mark.parametrize("rounds", [0, 4, True, 1.5])
def test_round_limit_rejects_values_outside_one_to_three(tmp_path: Path, rounds):
    with pytest.raises(ValueError):
        _run(tmp_path, _content(), lambda *_: {}, max_rounds=rounds)


def test_rewrite_outside_requested_passage_is_rejected_and_scene_kept(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    reviews = [{"issues": [_issue()], "notes": "Gap."}, {"issues": [_issue()], "notes": "Gap persists."}]

    def call(_path, identity, _prompt, _system, _title):
        if identity["stage"] == "continuity-review":
            return reviews.pop(0)
        return _changes(identity, lambda text, request: text.replace(request["quote"], request["replacement"])
                        .replace("stepped", "climbed"))

    report = _run(tmp_path, content, call, max_rounds=1)

    assert content[1][1] == _content()[1][1]
    rejected = report["reviews"][0]["edits"][0]
    assert "outside the requested passages" in rejected["rejected"]
    assert report["status"] == "unresolved"


def test_unanchored_issue_is_not_clean_and_not_sent_to_editor(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    call, calls = _applying_editor([
        {"issues": [_issue(quote="The boat sank.")], "notes": "Bad anchor."},
        {"issues": [], "notes": "Fine."},
    ])
    report = _run(tmp_path, content, call)
    assert calls == ["continuity-review", "continuity-review"]
    assert report["reviews"][0]["unanchored"][0]["reason"] == "quote occurs 0 times in ch1.s1"
    assert report["status"] == "clean"


def test_interrupted_edit_round_resumes_without_repeating_work(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    review = {"issues": [_issue(), _issue("ch2.s1", "The crack was waiting.", "The crack she feared was waiting.",
                                          "r2")], "notes": "Two gaps."}
    first_calls = []

    def interrupted(_path, identity, _prompt, _system, _title):
        first_calls.append(identity["stage"])
        if identity["stage"] == "continuity-review":
            return review
        if identity["section_id"] == "ch2.s1":
            raise KeyboardInterrupt
        return _changes(identity)

    with pytest.raises(KeyboardInterrupt):
        _run(tmp_path, content, interrupted)
    assert first_calls == ["continuity-review", "continuity-edit", "continuity-edit"]

    # A fresh process loads the (already edited) checkpoint text for ch1.s1.
    resumed_content = _content()
    resumed_content[1][1] = json.loads((tmp_path / "chapter_1_section_1.json").read_text())["text"]
    call, calls = _applying_editor([{"issues": [], "notes": "Clear."}])
    original_call = call

    def resumed(path, identity, prompt, system, title):
        assert identity.get("section_id") != "ch1.s1"
        return original_call(path, identity, prompt, system, title)

    report = _run(tmp_path, resumed_content, resumed)

    assert calls == ["continuity-edit", "continuity-review"]
    assert report["status"] == "clean"
    assert CROSSING in resumed_content[1][1]
    assert "she feared" in resumed_content[2][1]


def test_completed_journal_restores_edits_into_fresh_content(tmp_path: Path):
    content = _content()
    _seed(tmp_path, content)
    call, _ = _applying_editor([{"issues": [_issue()], "notes": "Gap."}, {"issues": [], "notes": "Clear."}])
    _run(tmp_path, content, call)

    fresh = _content()
    report = _run(tmp_path, fresh, lambda *_: pytest.fail("no model call on a completed journal"))
    assert report["status"] == "clean"
    assert CROSSING in fresh[1][1]


def test_check_local_edit_allows_bridge_and_retagging_but_not_collateral_changes():
    original = 'Ista stepped into the ferry. The river took the boat.\n\nShe stood on the far bank.'
    issue = ContinuityIssue.model_validate(_issue())
    check_local_edit(original, f"Ista stepped into the ferry. {CROSSING}\n\nShe stood on the far bank.", [issue])
    # Paragraph breaks and quotation marks moved by tagging are not word edits.
    check_local_edit(original, f"Ista stepped into the ferry.\n\n{CROSSING} She stood on the far bank.", [issue])
    with pytest.raises(ContinuityEditError, match="unchanged"):
        check_local_edit(original, original, [issue])
    with pytest.raises(ContinuityEditError, match="outside"):
        check_local_edit(original, f"Ista stepped into the ferry. {CROSSING}\n\nShe stood on the near bank.", [issue])
    with pytest.raises(ContinuityEditError, match="outside"):
        check_local_edit(original, f"Ista stepped into the ferry. {CROSSING}\n\nShe stood on the far bank. Then it rained.",
                         [issue])


def test_review_prompt_contains_whole_manuscript_in_order_and_story_plan(tmp_path: Path):
    seen = {}

    def call(_path, _identity, prompt, system, _title):
        seen.update(prompt=prompt, system=system)
        return {"issues": [], "notes": "Clear."}

    sections = {
        f"ch{c}.s{n}": {"section_id": f"ch{c}.s{n}", "chapter_number": c, "chapter_title": t, "text": text}
        for c, t in ((1, "The river"), (2, "The bell")) for n, text in _content()[c].items()
    }
    issues, unanchored, notes = review_manuscript(tmp_path, sections, _plan(), _style(), call=call)
    assert (issues, unanchored, notes) == ([], [], "Clear.")
    assert seen["prompt"].index("<<<ch1.s1") < seen["prompt"].index("<<<ch2.s1")
    assert "Cross the river." in seen["prompt"]
    assert "who's that?" in seen["system"]


def test_malformed_review_fails_closed(tmp_path: Path):
    with pytest.raises(ContinuityEditError):
        _run(tmp_path, _content(), lambda *_: {"problems": []})


def test_recorded_call_reuses_cache_only_for_identical_identity(tmp_path: Path, monkeypatch):
    import continuity_editor

    runs = []
    monkeypatch.setattr(continuity_editor, "create_subagent", lambda **_: "conv-x")
    monkeypatch.setattr(continuity_editor, "run_to_completion",
                        lambda _conv, prompt: runs.append(prompt) or '{"issues": [], "notes": "ok"}')
    path = tmp_path / "cache.json"
    assert _recorded_call(path, {"a": 1}, "p", "s", "t") == {"issues": [], "notes": "ok"}
    assert _recorded_call(path, {"a": 1}, "p", "s", "t") == {"issues": [], "notes": "ok"}
    assert len(runs) == 1
    _recorded_call(path, {"a": 2}, "p", "s", "t")
    assert len(runs) == 2


def test_splice_keeps_attribution_lines_and_tags_new_speech(tmp_path: Path):
    content = {1: {1: '"Hold the rope."\n\nTavit said it twice.\n\nThe river took the boat.'}, 2: {1: "The bell."}}
    _seed(tmp_path, content)
    lines = [{"speaker": "Tavit", "text": "Hold the rope."}, {"speaker": "NARRATOR", "text": "Tavit said it twice."},
             {"speaker": "NARRATOR", "text": "The river took the boat."}]
    checkpoint = tmp_path / "chapter_1_section_1.json"
    checkpoint.write_text(json.dumps({**json.loads(checkpoint.read_text()), "lines": lines}))
    reviews = [{"issues": [_issue()], "notes": "Gap."}, {"issues": [], "notes": "Clear."}]

    def call(_path, identity, _prompt, _system, _title):
        if identity["stage"] == "continuity-review":
            return reviews.pop(0)
        assert identity["lines"] == lines
        return {"changes": [{"id": "r1", "first_line": 2, "last_line": 2, "lines": [
            {"speaker": "NARRATOR", "text": CROSSING}, {"speaker": "Tavit", "text": "Far bank."}]}]}

    _issue_with_speech = _issue(replacement=f'{CROSSING} "Far bank."')
    reviews[0]["issues"] = [_issue_with_speech]
    report = _run(tmp_path, content, call)

    assert report["status"] == "clean"
    saved = json.loads(checkpoint.read_text())
    assert saved["lines"][:2] == lines[:2]
    assert saved["lines"][2:] == [{"speaker": "NARRATOR", "text": CROSSING}, {"speaker": "Tavit", "text": "Far bank."}]
    assert content[1][1] == f'"Hold the rope."\n\nTavit said it twice.\n\n{CROSSING}\n\n"Far bank."'


@pytest.mark.parametrize("response", [
    {"changes": []},
    {"changes": [{"id": "r9", "first_line": 0, "last_line": 0, "lines": [{"speaker": "NARRATOR", "text": "x"}]}]},
    {"changes": [{"id": "r1", "first_line": 0, "last_line": 99, "lines": [{"speaker": "NARRATOR", "text": "x"}]}]},
    {"changes": [{"id": "r1", "first_line": 0, "last_line": 0, "lines": []}]},
    {"error": "Contradicts the scene."},
])
def test_malformed_edit_response_is_rejected_and_scene_kept(tmp_path: Path, response):
    content = _content()
    _seed(tmp_path, content)
    reviews = [{"issues": [_issue()], "notes": "Gap."}, {"issues": [_issue()], "notes": "Gap."}]

    def call(_path, identity, _prompt, _system, _title):
        return reviews.pop(0) if identity["stage"] == "continuity-review" else response

    report = _run(tmp_path, content, call, max_rounds=1)
    assert content == _content()
    assert "rejected" in report["reviews"][0]["edits"][0]


def test_check_local_edit_accepts_insertion_the_diff_aligns_past_a_repeated_word():
    original = "Mara appeared beside the rail with a pair of wooden tongs. She broke the wire."
    issue = ContinuityIssue.model_validate(_issue(
        quote="Mara appeared beside the rail with a pair of wooden tongs.",
        replacement="Mara appeared beside the rail with a pair of wooden tongs. She had climbed."))
    check_local_edit(original, "Mara appeared beside the rail with a pair of wooden tongs. She must have "
                     "climbed up on her arms; the brace hung loose. She broke the wire.", [issue])
    with pytest.raises(ContinuityEditError, match="outside"):
        check_local_edit(original, "Mara appeared beside the rail with a pair of wooden tongs. She had climbed. "
                         "She broke the wire. It rang.", [issue])


def test_check_local_edit_deletion_inside_quote_only():
    original = "The bell the bell rang. Ista ran."
    issue = ContinuityIssue.model_validate(_issue(quote="The bell the bell rang.", replacement="The bell rang."))
    check_local_edit(original, "The bell rang. Ista ran.", [issue])
    with pytest.raises(ContinuityEditError, match="outside"):
        check_local_edit(original, "The bell the bell rang.", [issue])
