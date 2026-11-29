import re
from enum import Enum

from pydantic import BaseModel, Field, field_validator


# ##################################################################
# plot type enum
# christopher booker's seven basic plots - the fundamental story archetypes
class PlotTypeEnum(str, Enum):
    OVERCOMING_THE_MONSTER = "Overcoming the Monster"
    RAGS_TO_RICHES = "Rags to Riches"
    THE_QUEST = "The Quest"
    VOYAGE_AND_RETURN = "Voyage and Return"
    COMEDY = "Comedy"
    TRAGEDY = "Tragedy"
    REBIRTH = "Rebirth"


# ##################################################################
# universal theme
# the 27 universal literary themes that recur across all storytelling
class UniversalTheme(str, Enum):
    LOVE_AND_RELATIONSHIPS = "Love and Relationships"
    GOOD_VS_EVIL = "Good vs Evil"
    COMING_OF_AGE = "Coming of Age"
    DEATH_AND_LOSS = "Death and Loss"
    POWER_AND_CORRUPTION = "Power and Corruption"
    REDEMPTION = "Redemption"
    SURVIVAL = "Survival"
    IDENTITY_AND_SELF = "Identity and Self-Discovery"
    FREEDOM_VS_OPPRESSION = "Freedom vs Oppression"
    SACRIFICE = "Sacrifice"
    JUSTICE = "Justice"
    BETRAYAL = "Betrayal"
    FORGIVENESS = "Forgiveness"
    FAMILY = "Family"
    FRIENDSHIP = "Friendship"
    COURAGE = "Courage"
    LOYALTY = "Loyalty"
    TRUTH_VS_DECEPTION = "Truth vs Deception"
    HOPE = "Hope"
    REVENGE = "Revenge"
    TIME_AND_CHANGE = "Time and Change"
    TRADITION_VS_PROGRESS = "Tradition vs Progress"
    NATURE_AND_HUMANITY = "Nature and Humanity"
    SCIENCE_AND_ETHICS = "Science and Ethics"
    CULTURAL_EXCHANGE = "Cultural Exchange"
    FATE_VS_FREE_WILL = "Fate vs Free Will"
    ISOLATION_AND_BELONGING = "Isolation and Belonging"


# ##################################################################
# character role
# the four types of character roles in a story
class CharacterRole(str, Enum):
    PROTAGONIST = "protagonist"
    ANTAGONIST = "antagonist"
    SUPPORTING = "supporting"
    MINOR = "minor"


# ##################################################################
# book status
# tracks the generation state of a novel
class BookStatus(str, Enum):
    ONGOING = "ongoing"
    FINISHED = "finished"
    FAILED = "failed"


# ##################################################################
# title
# the generated title for the novel
class Title(BaseModel):
    title: str = Field(description="A compelling, memorable novel title")


# ##################################################################
# plot type
# the determined plot archetype with reasoning
class PlotType(BaseModel):
    plot_type: PlotTypeEnum = Field(description="The basic plot type that best fits the story")
    reasoning: str = Field(description="Explanation of why this plot type was chosen")


# ##################################################################
# theme selection
# the chosen universal themes for the story
class ThemeSelection(BaseModel):
    themes: list[UniversalTheme] = Field(description="2-3 universal themes that best fit the story")
    reasoning: str = Field(description="Explanation of why these themes were chosen")


# ##################################################################
# character
# a single character with biography and traits
class Character(BaseModel):
    name: str = Field(description="Character name")
    biography: str = Field(description="Character backstory and description")
    role: CharacterRole = Field(description="Role in the story")
    traits: list[str] = Field(description="Personality traits")
    wound: str = Field(
        default="",
        description="Defining past pain (betrayal/abandonment/humiliation) that taught them the world is dangerous",
    )
    lie: str = Field(default="", description="One-sentence false belief built to survive the wound")
    want: str = Field(default="", description="Concrete external goal they pursue in the plot")
    need: str = Field(
        default="", description="Internal truth they must accept to become whole (often the opposite of the Lie)"
    )
    arc: str = Field(default="", description="Arc type: positive change, flat, disillusionment, or corruption")


# ##################################################################
# characters list
# the full cast of characters for the novel
class CharactersList(BaseModel):
    characters: list[Character] = Field(description="3-8 characters for the story")


# ##################################################################
# character voice
# how one character talks, so dialogue never sounds interchangeable
class CharacterVoice(BaseModel):
    name: str = Field(description="Character name, spelled exactly as in the cast")
    diction: str = Field(
        default="", description="Where their words come from: job, age, region, class, history; sample nouns/verbs"
    )
    dialogue_habits: str = Field(
        default="", description="Sentence habits and how they dodge painful subjects (deflect, joke, go practical)"
    )
    never_says: str = Field(default="", description="Words or registers this character would never use")


# leading name of a free-text voice: "ELENA MARCHETTI (Chicago...)" or "Marcus Reid: ..."
_VOICE_NAME = re.compile(r"^\s*([A-Z][A-Za-z'.\- ]{1,60}?)\s*(?:\(|:|—|-\s)")


# ##################################################################
# voice from text
# turn a free-text voice description into a CharacterVoice, keeping all text
def voice_from_text(text: str) -> dict:
    match = _VOICE_NAME.match(text)
    if not match:
        return {"name": "", "diction": text.strip()}
    name = match.group(1).strip()
    if name.isupper():
        name = name.title()
    return {"name": name, "diction": text.strip()}


# ##################################################################
# writing style
# defines the narrative voice and style for consistency. the fields after
# examples were added later and default to empty so old writing_style.json
# checkpoints still load; craft.render_style_block fills gaps from house rules.
class WritingStyle(BaseModel):
    style_description: str = Field(description="Overall writing style")
    tone: str = Field(description="Emotional tone of the narrative")
    voice: str = Field(description="Narrative perspective and voice")
    pacing: str = Field(description="Story pacing approach")
    examples: list[str] = Field(default_factory=list, description="2-3 example sentences showing the style")
    narrative_distance: str = Field(
        default="", description="POV discipline: whose head, how close, when the camera pulls back or pushes in"
    )
    character_voices: list[CharacterVoice] = Field(
        default_factory=list,
        description='One JSON object per speaking character: {"name": exact cast name, "diction": ..., '
        '"dialogue_habits": ..., "never_says": ...}',
    )
    rhythm: str = Field(default="", description="How sentence and paragraph length move; how paragraphs end")
    imagery_sources: str = Field(
        default="",
        description="Source domains for comparisons per POV character, and setting cliches to avoid",
    )
    positive_examples: list[str] = Field(
        default_factory=list, description="3-4 original 2-5 sentence passages in this style, each showing one skill"
    )
    revision_brief: str = Field(default="", description="Book-specific editor's checklist for each finished scene")

    # ##################################################################
    # coerce voices
    # models sometimes return each voice as one string ("NAME (notes): ...");
    # keep that content rather than failing the whole style
    @field_validator("character_voices", mode="before")
    @classmethod
    def coerce_voices(cls, value):
        if not isinstance(value, list):
            return value
        return [voice_from_text(v) if isinstance(v, str) else v for v in value]

    # ##################################################################
    # is rich
    # true once the concrete craft fields exist; old checkpoints are not
    def is_rich(self) -> bool:
        return bool(self.narrative_distance and self.character_voices and self.rhythm and self.positive_examples)


# ##################################################################
# enhanced outline
# the story outline enriched with humor and romance elements
class EnhancedOutline(BaseModel):
    outline: str = Field(description="The enhanced story outline")
    humor_elements: list[str] = Field(description="Humor elements added to the story")
    romance_elements: list[str] = Field(description="Romance elements added to the story")


# ##################################################################
# chapter
# a single chapter plan with story progression details
class Chapter(BaseModel):
    number: int = Field(description="Chapter number")
    title: str = Field(description="A compelling chapter title")
    opening_situation: str = Field(description="State of affairs at chapter start")
    chapter_goal: str = Field(description="What this chapter achieves in the story arc")
    closing_situation: str = Field(description="State of affairs at chapter end")
    key_events: list[str] = Field(description="Major plot points and story beats")


# ##################################################################
# chapter plan
# the complete chapter breakdown for the novel
class ChapterPlan(BaseModel):
    chapters: list[Chapter] = Field(description="All chapters of the novel")


# ##################################################################
# section
# a subsection of a chapter with specific goals
class Section(BaseModel):
    number: int = Field(description="Section number within the chapter")
    goal: str = Field(description="What this section accomplishes")
    key_events: str = Field(description="Specific events and story beats")
    scene_type: str = Field(
        default="scene",
        description="'scene' (proactive: goal/conflict/disaster) or 'sequel' (reactive: reaction/dilemma/decision)",
    )
    disaster: str = Field(
        default="", description="The setback that ends a scene, or the hard decision/new risk that ends a sequel"
    )


# ##################################################################
# section plan
# all sections for a single chapter
class SectionPlan(BaseModel):
    sections: list[Section] = Field(description="All sections of the chapter")


# ##################################################################
# fact
# a single canonical fact about a subject in the story
class Fact(BaseModel):
    subject: str = Field(description="The entity the fact is about (character, place, object) - use the canonical name")
    attribute: str = Field(
        description="Short snake_case attribute name (e.g. 'breed', 'eye_color', 'occupation', 'location')"
    )
    value: str = Field(description="The value of the attribute, kept short (e.g. 'golden retriever', 'blue', 'doctor')")
    first_seen: str = Field(default="", description="Where this fact was first established, e.g. 'ch1.s2'")


# ##################################################################
# section result
# the generated prose for a section. new_facts is retained for backward
# compatibility with checkpoint files written by the old fact-ledger pipeline;
# the current retrieval-memory pipeline leaves it empty.
class ContinuityIssue(BaseModel):
    id: str = Field(min_length=1, description="Stable identifier for this reader reaction")
    category: str = Field(min_length=1, description="Discontinuity, gap, identity, motivation, causality or transition")
    location: str = Field(min_length=1, description="Chapter/section and the exact quoted passage")
    problem: str = Field(min_length=1, description="What confused or broke immersion for the reader")
    edit_instruction: str = Field(min_length=1, description="Concrete local repair that preserves established canon")
    section_id: str = Field(pattern=r"^ch[1-9]\d*\.s[1-9]\d*$", description="Section to repair, e.g. ch2.s1")
    quote: str = Field(min_length=1, description="Exact current prose to replace or anchor the repair")
    replacement: str = Field(min_length=1, description="Complete replacement for quote")
    status: str = Field(default="open", pattern="^(open|fixed|unresolved)$")


class SectionResult(BaseModel):
    text: str = Field(description="The narrative text")
    new_facts: list[Fact] = Field(
        default_factory=list,
        description="(legacy) facts established in this section; unused by the retrieval-memory pipeline",
    )
    subagent_id: str | None = Field(
        default=None, description="The agentd3 daemon conversation id that wrote this prose"
    )
    lines: list[dict] = Field(
        default_factory=list,
        description="Speaker-tagged lines from the model: [{speaker, text}] for audio generation",
    )
    review: dict = Field(
        default_factory=dict, description="Prose-device counts for the draft and any revision (prose_checks)"
    )


# ##################################################################
# epub result
# paths to the final generated epub and cover
class EpubResult(BaseModel):
    epub_path: str = Field(description="Path to the generated EPUB file")
    cover_path: str = Field(description="Path to the cover image")


# ##################################################################
# book metadata
# tracks the full state of a novel generation
class BookMetadata(BaseModel):
    title: str
    description: str
    status: BookStatus
    created_at: str
    updated_at: str
    author: str
    num_chapters: int
    sections_per_chapter: int
    completed_steps: list[str] = []
    current_step: str | None = None
    epub_path: str | None = None
    cover_path: str | None = None
    style_directive: str | None = None
