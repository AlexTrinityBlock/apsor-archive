"""Pure rules for companion stories: persona, lore fragments, weights, and recall.

A companion's story has two layers. The **persona** is the voice that enters a
new conversation's frozen system entry. The **lore** is the librarian's own
memories: short passages that may surface beside the user's search results.
Lore is never archive evidence; the agent tool marks it separately.

Presets ship their default story as files under ``companion/lore``. An account
edits a preset copy-on-write; custom companions own their story outright.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Literal, cast

# How much a memory means to the librarian: everyday things, the past, and
# matters of the heart. A weight is metadata she can see, never a lock: every
# memory is hers to share or keep, whenever she judges the moment right.
LoreWeight = Literal["everyday", "past", "heart"]
# Whose memory a lore item is: one librarian's own life (``personal``), or the
# shared world knowledge every built-in librarian carries (``world``, seeded
# from ``lore/shared``).
LoreKind = Literal["personal", "world"]
StoryLocale = Literal["en", "zh-TW", "zh-CN"]

STORY_LOCALES: tuple[str, ...] = ("en", "zh-TW", "zh-CN")
DEFAULT_LOCALE = "en"

LORE_WEIGHTS: tuple[str, ...] = ("everyday", "past", "heart")
LORE_KINDS: tuple[str, ...] = ("personal", "world")
# Bounds of the optional chronology of a lore item (schema sizes).
ERA_MAX_CHARS = 64
YEARS_MAX_CHARS = 32
# Seed files written before weights used tiers; map them on read.
LEGACY_TIER_WEIGHTS: dict[str, str] = {
    "first": "everyday",
    "familiar": "past",
    "rare": "heart",
}
# Structural limits (schema sizes), not tunables.
PERSONA_MAX_CHARS = 4000
FRAGMENT_MAX_CHARS = 2000
FRAGMENT_KEY_MAX_CHARS = 64
MAX_FRAGMENTS_PER_COMPANION = 200
MAX_THEMES_PER_FRAGMENT = 12
THEME_MAX_CHARS = 40

_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


@dataclass(frozen=True)
class CompanionStoryConfig:
    """Every tunable of companion stories: cadence, thresholds, words, guidance.

    Nothing here has a default: the shipped values live in the seed files
    (``lore/seed/config.json`` and ``lore/seed/templates``), root edits the live
    copy in the database, and services receive it through a config provider.

    - ``max_recalled_fragments``: fragments offered beside one search.
    - ``topical_min_similarity``: cosine bar for topical recall (semantic only;
      there is no keyword gate, so no topic is needed to "unlock" lore).
    - ``untold_bonus`` / ``told_penalty`` / ``told_penalty_cap``: prefer untold
      fragments; each earlier telling lowers a fragment a little.
    - ``story_moment_every_runs``: completed runs between story moments (0 off).
    - ``self_query_window``: how many upcoming untold fragments a self query ranks.
    - ``self_query_phrases`` / ``self_canon_terms``: explicit requests for the
      librarian's own story; canon terms count only as "your ..." / "你的...".
    - ``persona_rules`` / ``lore_guidance`` / ``story_moment_guidance``: text the
      model reads with the persona and with surfaced memories.
    """

    max_recalled_fragments: int
    topical_min_similarity: float
    untold_bonus: float
    told_penalty: float
    told_penalty_cap: int
    story_moment_every_runs: int
    self_query_window: int
    self_query_phrases: tuple[str, ...]
    self_canon_terms: tuple[str, ...]
    persona_rules: str
    lore_guidance: str
    story_moment_guidance: str


# Prompt-template keys the config provider serves (seeded, root-editable).
TEMPLATE_PERSONA_RULES = "persona_rules"
TEMPLATE_EQUAL_ADDRESS_RULE = "equal_address_rule"
TEMPLATE_LORE_GUIDANCE = "lore_guidance"
TEMPLATE_STORY_MOMENT_GUIDANCE = "story_moment_guidance"
TEMPLATE_MEMORY_AGENCY = "memory_agency"
TEMPLATE_CUSTOM_PERSONA_DEFAULT = "custom_persona_default"
TEMPLATE_LIFE_STORY_SYSTEM = "life_story_system"
TEMPLATE_LIFE_STORY_USER = "life_story_user"
TEMPLATE_KEYS: tuple[str, ...] = (
    TEMPLATE_PERSONA_RULES,
    TEMPLATE_EQUAL_ADDRESS_RULE,
    TEMPLATE_MEMORY_AGENCY,
    TEMPLATE_LORE_GUIDANCE,
    TEMPLATE_STORY_MOMENT_GUIDANCE,
    TEMPLATE_CUSTOM_PERSONA_DEFAULT,
    TEMPLATE_LIFE_STORY_SYSTEM,
    TEMPLATE_LIFE_STORY_USER,
)
# Placeholders each template must keep (the code fills them in).
TEMPLATE_PLACEHOLDERS: dict[str, tuple[str, ...]] = {
    TEMPLATE_PERSONA_RULES: (),
    TEMPLATE_EQUAL_ADDRESS_RULE: (),
    TEMPLATE_MEMORY_AGENCY: (),
    TEMPLATE_LORE_GUIDANCE: (),
    TEMPLATE_STORY_MOMENT_GUIDANCE: (),
    TEMPLATE_CUSTOM_PERSONA_DEFAULT: ("name",),
    TEMPLATE_LIFE_STORY_SYSTEM: ("companion_name", "persona", "language"),
    TEMPLATE_LIFE_STORY_USER: ("canon", "memories", "companion_name", "language", "max_chars"),
}


@dataclass(frozen=True)
class LifeStoryConfig:
    """Schedule and budgets of generated life stories (values come from the seed)."""

    enabled: bool
    every_conversations: int
    weight: LoreWeight
    max_per_30d: int
    memory_limit: int
    memory_chars: int
    canon_chars: int
    max_output_tokens: int
    max_chars: int
    require_review: bool
    poll_seconds: int
    max_attempts: int


@dataclass(frozen=True)
class CompanionRuntimeConfig(CompanionStoryConfig):
    """The live companion configuration for one account (or the global one).

    A :class:`CompanionStoryConfig` (so recall and pacing accept it unchanged)
    plus the per-run contribution cap, address rules, life-story schedule,
    prompt templates keyed by ``TEMPLATE_*``, and a version for cache keys.
    """

    max_contributions_per_run: int
    banned_address_terms: tuple[str, ...]
    life_story: LifeStoryConfig
    templates: tuple[tuple[str, str], ...] = ()
    version: int = 0
    # Assistant replies older than this are not offered back as her own "said"
    # memories (they may speak an earlier canon). ``None`` offers every reply.
    said_memory_since: datetime | None = None

    def template(self, key: str, default: str = "") -> str:
        """Return the template body for ``key`` (or ``default`` when absent)."""
        for name, body in self.templates:
            if name == key:
                return body
        return default


StoryItemOrigin = Literal["preset", "admin", "user", "generated"]
STORY_ITEM_ORIGINS: tuple[str, ...] = ("preset", "admin", "user", "generated")


@dataclass(frozen=True)
class StoryItem:
    """One lore passage, whatever layer it came from.

    ``origin`` names the layer: a shipped/root-edited preset item, root's
    per-account override, the account's own copy-on-write edit, or a generated
    life story. Recall and pacing treat every origin the same way.
    """

    key: str
    text: str
    themes: tuple[str, ...]
    weight: LoreWeight
    edited: bool = False
    # Canon entity ids (``lore/canon.json``) this passage mentions; empty for
    # account-written lore.
    refs: tuple[str, ...] = ()
    origin: StoryItemOrigin = "preset"
    # ``personal`` lore is the librarian's own life; ``world`` is the shared
    # world knowledge every built-in librarian carries.
    kind: LoreKind = "personal"
    # The era slug and the Archive years (counted from the first lamp in the
    # Reading Hall; the present is Year 212) the passage is set in, when known.
    era: str | None = None
    years: str | None = None
    # When a generated life story was written (``None`` for every other origin).
    written_at: datetime | None = None


# Backward-compatible name used across the slice and the tests.
LoreFragment = StoryItem


@dataclass(frozen=True)
class PresetStory:
    """The shipped default story of one preset companion."""

    preset_id: str
    name: str
    persona: str
    fragments: tuple[StoryItem, ...]


@dataclass(frozen=True)
class CanonEntry:
    """One canon entity in one locale."""

    entity_id: str
    name: str
    summary: str


WorldDocKind = Literal["bible", "glossary", "world", "terms", "character"]


@dataclass(frozen=True)
class WorldDoc:
    """One world document (bible, glossary, world, terms, character) in one locale."""

    doc_key: str
    locale: str
    kind: WorldDocKind
    title: str
    body_md: str
    version: int = 1


@dataclass(frozen=True)
class Bond:
    """How long one account and one companion have known each other.

    Nothing here gates a memory. The librarian reads these facts and decides
    for herself what to share, and when.
    """

    completed_runs: int = 0
    conversations: int = 0
    # When they first spoke; ``None`` before the first completed run.
    first_met_at: datetime | None = None
    # ``completed_runs`` when the last story moment was offered; ``None`` before
    # the first one.
    last_story_run: int | None = None


@dataclass(frozen=True)
class Relationship:
    """Plain facts about the relationship the librarian may weigh."""

    first_met_at: datetime | None
    days_known: int
    conversations: int
    completed_runs: int


def days_known(first_met_at: datetime | None, now: datetime, tz: tzinfo | None = None) -> int:
    """Return the calendar days between the first meeting and ``now`` in ``tz``.

    Both instants are converted to the person's timezone (UTC when ``tz`` is
    ``None``) and compared by local date, so meeting yesterday evening is one
    day ago this morning rather than zero whole 24-hour periods.
    """
    if first_met_at is None:
        return 0
    zone = tz or UTC
    met = first_met_at if first_met_at.tzinfo else first_met_at.replace(tzinfo=UTC)
    current = now if now.tzinfo else now.replace(tzinfo=UTC)
    return max(0, (current.astimezone(zone).date() - met.astimezone(zone).date()).days)


def relationship(bond: Bond, now: datetime, tz: tzinfo | None = None) -> Relationship:
    """Return the relationship facts for ``bond`` as of ``now`` (local days in ``tz``)."""
    days = days_known(bond.first_met_at, now, tz)
    return Relationship(
        first_met_at=bond.first_met_at,
        days_known=days,
        conversations=bond.conversations,
        completed_runs=bond.completed_runs,
    )


_YEAR_NUMBER = re.compile(r"-?\d+")


def lore_year_start(years: str | None) -> int | None:
    """Return the first Archive year of a ``years`` value, or ``None`` when undated.

    ``years`` is free text from the seed files: ``"41"``, ``"-900-0"`` (a span),
    ``"-1099--53"`` (a span of negative years), ``"about -460"``, or
    ``"before -1099"``. The first signed number is the start; "before" sorts
    one year earlier so it precedes the year it names.
    """
    if not years:
        return None
    match = _YEAR_NUMBER.search(years)
    if match is None:
        return None
    start = int(match.group(0))
    if years.strip().lower().startswith("before"):
        start -= 1
    return start


def chronological(items: Iterable[StoryItem]) -> list[StoryItem]:
    """Return lore in reading order for a linear (timeline) read.

    Dated passages come first by their first Archive year (then by id);
    undated lore follows in arc order (everyday, past, heart; then by id); life
    stories come last in the order they were written.
    """
    rank = {weight: index for index, weight in enumerate(LORE_WEIGHTS)}
    floor = datetime.min.replace(tzinfo=UTC)

    def key(item: StoryItem) -> tuple[int, int, int, datetime, str]:
        if item.origin == "generated":
            written = item.written_at or floor
            written = written if written.tzinfo else written.replace(tzinfo=UTC)
            return (2, 0, 0, written, item.key)
        start = lore_year_start(item.years)
        if start is not None:
            return (0, start, 0, floor, item.key)
        return (1, 0, rank.get(item.weight, len(rank)), floor, item.key)

    return sorted(items, key=key)


def normalize_weight(value: object) -> LoreWeight:
    """Map a weight (or a legacy tier) to a weight; unknown values are everyday."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in LORE_WEIGHTS:
            return cast(LoreWeight, cleaned)
        mapped = LEGACY_TIER_WEIGHTS.get(cleaned)
        if mapped is not None:
            return cast(LoreWeight, mapped)
    return "everyday"


def normalize_kind(value: object) -> LoreKind:
    """Map a stored lore kind to a kind; anything unknown is personal lore."""
    return "world" if value == "world" else "personal"


def normalize_locale(value: str | None) -> StoryLocale:
    """Map a client locale tag to a supported story locale (English fallback)."""
    if not value:
        return "en"
    tag = value.strip().replace("_", "-").lower()
    if tag in {"zh-tw", "zh-hant", "zh-hk", "zh-mo"} or tag.startswith("zh-hant"):
        return "zh-TW"
    if tag in {"zh-cn", "zh-hans", "zh-sg", "zh"} or tag.startswith("zh-hans"):
        return "zh-CN"
    return "en"


def is_fragment_key(value: str) -> bool:
    """Return whether ``value`` is a well-formed fragment key."""
    return bool(_KEY_PATTERN.fullmatch(value))


def normalize_themes(themes: Iterable[str]) -> tuple[str, ...]:
    """Lowercase, trim, deduplicate, and cap a theme list (order preserved)."""
    seen: list[str] = []
    for theme in themes:
        cleaned = theme.strip().lower()[:THEME_MAX_CHARS]
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
        if len(seen) >= MAX_THEMES_PER_FRAGMENT:
            break
    return tuple(seen)


def render_template(template: str, values: dict[str, str]) -> str:
    """Fill ``{placeholder}`` slots; any other braces are left untouched."""
    rendered = template
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered.strip()


def missing_placeholders(template_key: str, body: str) -> tuple[str, ...]:
    """Return the required placeholders ``body`` lost (empty when valid)."""
    required = TEMPLATE_PLACEHOLDERS.get(template_key, ())
    return tuple(name for name in required if "{" + name + "}" not in body)


def custom_persona(config: "CompanionRuntimeConfig", name: str) -> str:
    """Return the persona a custom companion has before its owner writes one."""
    return render_template(config.template(TEMPLATE_CUSTOM_PERSONA_DEFAULT), {"name": name})


def render_persona_section(persona: str, config: CompanionStoryConfig) -> str:
    """Return the persona followed by the rules that outrank it.

    The persona rules, the memory-agency note (her memories are hers to share
    or keep), and the equal-address rule all come from the config
    (root-editable templates seeded from ``lore/seed/templates``).
    """
    rules = config.persona_rules
    agency = ""
    equal_rule = ""
    if isinstance(config, CompanionRuntimeConfig):
        rules = config.template(TEMPLATE_PERSONA_RULES, rules) or rules
        agency = config.template(TEMPLATE_MEMORY_AGENCY, "")
        equal_rule = config.template(TEMPLATE_EQUAL_ADDRESS_RULE, "")
    parts = [persona.strip(), rules.strip(), agency.strip(), equal_rule.strip()]
    return "\n\n".join(part for part in parts if part)


@dataclass(frozen=True)
class ToldRecord:
    """How often one fragment has been told to this account, and when."""

    told_count: int = 0
    last_told_at: datetime | None = None


__all__ = [
    "DEFAULT_LOCALE",
    "ERA_MAX_CHARS",
    "FRAGMENT_KEY_MAX_CHARS",
    "FRAGMENT_MAX_CHARS",
    "LEGACY_TIER_WEIGHTS",
    "LORE_KINDS",
    "LORE_WEIGHTS",
    "MAX_FRAGMENTS_PER_COMPANION",
    "MAX_THEMES_PER_FRAGMENT",
    "PERSONA_MAX_CHARS",
    "STORY_ITEM_ORIGINS",
    "STORY_LOCALES",
    "TEMPLATE_CUSTOM_PERSONA_DEFAULT",
    "TEMPLATE_EQUAL_ADDRESS_RULE",
    "TEMPLATE_KEYS",
    "TEMPLATE_LIFE_STORY_SYSTEM",
    "TEMPLATE_LIFE_STORY_USER",
    "TEMPLATE_LORE_GUIDANCE",
    "TEMPLATE_MEMORY_AGENCY",
    "TEMPLATE_PERSONA_RULES",
    "TEMPLATE_PLACEHOLDERS",
    "TEMPLATE_STORY_MOMENT_GUIDANCE",
    "THEME_MAX_CHARS",
    "YEARS_MAX_CHARS",
    "Bond",
    "CanonEntry",
    "CompanionRuntimeConfig",
    "CompanionStoryConfig",
    "LifeStoryConfig",
    "LoreFragment",
    "LoreKind",
    "LoreWeight",
    "PresetStory",
    "Relationship",
    "StoryItem",
    "StoryItemOrigin",
    "StoryLocale",
    "ToldRecord",
    "WorldDoc",
    "WorldDocKind",
    "chronological",
    "custom_persona",
    "days_known",
    "is_fragment_key",
    "lore_year_start",
    "missing_placeholders",
    "normalize_kind",
    "normalize_locale",
    "normalize_themes",
    "normalize_weight",
    "relationship",
    "render_persona_section",
    "render_template",
]
