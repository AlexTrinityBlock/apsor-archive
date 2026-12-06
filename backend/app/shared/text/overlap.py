"""Small lexical relevance helpers for look-ups over a few hundred short texts.

The librarian's own look-ups (her lore, life stories, and past replies) rank a
small, in-memory pool. They score shared words with inverse document frequency
over that pool and fuse the result with a vector lane by reciprocal rank, so an
exact name and a paraphrase both find their passage. Latin words are reduced to
a light English stem (wear / wears / wearing); CJK runs become bigrams.
"""

import math
import re
from collections.abc import Hashable, Mapping, Sequence

from app.shared.text.ngram import ENGLISH_STOPWORDS

_LATIN_WORD = re.compile(r"[a-z][a-z']{2,}")
_CJK_RUN = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
_SUFFIXES = ("ings", "ing", "ies", "es", "ed", "s")
_EXTRA_STOPWORDS = frozenset(
    {
        "you",
        "your",
        "yours",
        "she",
        "her",
        "him",
        "his",
        "what",
        "when",
        "who",
        "how",
        "about",
        "would",
        "there",
        "only",
        "still",
        "were",
        "have",
        "has",
        "had",
        "did",
        "does",
        "tell",
        "say",
        "said",
    }
)


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            stem = word[: -len(suffix)]
            return stem + "y" if suffix == "ies" else stem
    return word


def overlap_terms(text: str) -> set[str]:
    """Return stemmed Latin words (no stopwords) and CJK bigrams of ``text``."""
    lowered = text.lower()
    found = {
        _stem(word.strip("'"))
        for word in _LATIN_WORD.findall(lowered)
        if word not in ENGLISH_STOPWORDS and word not in _EXTRA_STOPWORDS
    }
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            found.add(run)
        found.update(run[index : index + 2] for index in range(len(run) - 1))
    return found


def overlap_scores[Key: Hashable](query: str, texts: Mapping[Key, str]) -> dict[Key, float]:
    """Score each text by the query terms it shares, rarer terms counting more.

    Each matched query term adds its inverse document frequency over ``texts``;
    the score is the matched share of the query's total weight (0 to 1). A text
    that shares nothing scores 0.
    """
    query_terms = overlap_terms(query)
    if not query_terms or not texts:
        return {key: 0.0 for key in texts}
    terms = {key: overlap_terms(text) for key, text in texts.items()}
    count = len(texts)
    idf = {
        term: math.log(1 + count / (1 + sum(term in found for found in terms.values())))
        for term in query_terms
    }
    total = sum(idf.values()) or 1.0
    return {
        key: sum(idf[term] for term in query_terms if term in found) / total
        for key, found in terms.items()
    }


def rrf_fuse[Key: Hashable](lanes: Sequence[Mapping[Key, float]], *, k: int) -> dict[Key, float]:
    """Fuse ranked lanes (higher score first) by reciprocal rank.

    Only keys present in a lane count for it; callers drop non-matches first.
    """
    fused: dict[Key, float] = {}
    for lane in lanes:
        ordered = sorted(lane, key=lambda key: (-lane[key], str(key)))
        for rank, key in enumerate(ordered, start=1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    return fused


__all__ = ["overlap_scores", "overlap_terms", "rrf_fuse"]
