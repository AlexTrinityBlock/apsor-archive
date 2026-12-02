"""Pure rules for when the librarian's own memories surface.

Self-query detection and story-moment cadence. Ranking itself happens in SQL
over the agent memory pool (the knowledge slice). Every function takes the
live :class:`CompanionStoryConfig` from the config provider instead of reading
module constants, so root administration can tune them.
"""

import re
from collections.abc import Iterable

from app.module.companion.domain.story_domain import (
    Bond,
    CompanionStoryConfig,
)

_LATIN_WORD = re.compile(r"[a-z][a-z']{2,}")
_CJK_RUN = re.compile(r"[㐀-鿿豈-﫿]+")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "was",
        "were",
        "are",
        "you",
        "your",
        "his",
        "her",
        "they",
        "them",
        "but",
        "not",
        "have",
        "has",
        "had",
        "one",
        "all",
        "what",
        "when",
        "who",
        "how",
        "she",
        "him",
        "its",
        "into",
        "out",
        "our",
        "about",
        "would",
        "there",
        "been",
        "only",
        "still",
    }
)


def tokens(text: str) -> set[str]:
    """Return lexical tokens: Latin words (no stopwords) and CJK bigrams."""
    lowered = text.lower()
    found = {word for word in _LATIN_WORD.findall(lowered) if word not in _STOPWORDS}
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            found.add(run)
        found.update(run[index : index + 2] for index in range(len(run) - 1))
    return found


def is_self_query(
    query: str,
    names: Iterable[str],
    config: CompanionStoryConfig,
) -> bool:
    """Return whether ``query`` explicitly asks about the librarian or its kin."""
    settings = config
    lowered = query.lower()
    if any(phrase and phrase in lowered for phrase in settings.self_query_phrases):
        return True
    for term in settings.self_canon_terms:
        if not term:
            continue
        if f"your {term}" in lowered or f"你的{term}" in lowered:
            return True
    for name in names:
        if not name:
            continue
        needle = name.lower()
        if re.search(rf"(?<![a-z]){re.escape(needle)}(?![a-z])", lowered):
            return True
    return False


# Reciprocal-rank-fusion constant for the lexical and vector lanes of her own
# look-ups (the same small-k fusion the archive's history lane uses).
OWN_RRF_K = 10
# A vector-only match needs at least this cosine similarity to count.
OWN_MIN_VECTOR_SIMILARITY = 0.2


def story_moment_due(bond: Bond, config: CompanionStoryConfig) -> bool:
    """Return whether a run starting now may offer a story moment."""
    every = config.story_moment_every_runs
    if every <= 0:
        return False
    if bond.last_story_run is None:
        return bond.completed_runs >= 1
    return bond.completed_runs - bond.last_story_run >= every


__all__ = ["is_self_query", "story_moment_due", "tokens"]
