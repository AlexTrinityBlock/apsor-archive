"""BM25 over a small candidate set, computed in memory.

Retrieval is vector-first: cosine recall picks at most a few hundred
candidates, and this module scores only those candidates lexically. The corpus
statistics (document count, average length, document frequency) come from the
candidate set itself, so no inverted index is stored anywhere. Reciprocal rank
fusion then combines the vector order with the lexical order.

The judged evaluation behind this design (vector top-128, in-memory BM25, RRF)
is summarized in ``docs/chunks-and-retrieval.md``.
"""

import math
from collections import Counter
from collections.abc import Mapping, Sequence

from app.shared.text.ngram import fallback_unigrams, iter_index_terms

BM25_K1 = 1.2
BM25_B = 0.75
RRF_K = 60.0


def candidate_bm25(
    texts: Mapping[int, str],
    terms: Sequence[str],
) -> dict[int, float]:
    """Score every candidate text against ``terms``; zero means no query term.

    Statistics are taken from ``texts`` only. A candidate set of one still
    scores: its single document gets the smallest positive IDF.
    """
    unique_terms = list(dict.fromkeys(terms))
    if not texts or not unique_terms:
        return dict.fromkeys(texts, 0.0)
    wanted = set(unique_terms)
    frequencies: dict[int, Counter[str]] = {}
    lengths: dict[int, int] = {}
    document_frequency: Counter[str] = Counter()
    for key, text in texts.items():
        counts = Counter(iter_index_terms(text))
        lengths[key] = sum(counts.values())
        hits = Counter({term: counts[term] for term in wanted if counts[term]})
        frequencies[key] = hits
        document_frequency.update(hits.keys())
    total = len(texts)
    average_length = (sum(lengths.values()) / total) or 1.0
    idf = {
        term: math.log(1.0 + (total - df + 0.5) / (df + 0.5))
        for term, df in document_frequency.items()
    }
    scores: dict[int, float] = {}
    for key, hits in frequencies.items():
        norm = BM25_K1 * (1.0 - BM25_B + BM25_B * lengths[key] / average_length)
        score = 0.0
        for term in unique_terms:
            tf = hits.get(term, 0)
            if tf:
                score += idf[term] * tf * (BM25_K1 + 1.0) / (tf + norm)
        scores[key] = score
    return scores


def candidate_bm25_with_fallback(
    texts: Mapping[int, str],
    terms: Sequence[str],
) -> tuple[dict[int, float], list[str]]:
    """Score with ``terms``; when nothing matches, retry with CJK unigrams.

    Returns the scores and the terms that produced them.
    """
    scores = candidate_bm25(texts, terms)
    if any(score > 0 for score in scores.values()):
        return scores, list(terms)
    unigrams = fallback_unigrams(terms)
    if unigrams and unigrams != list(terms):
        return candidate_bm25(texts, unigrams), unigrams
    return scores, list(terms)


def fuse_vector_and_text(
    vector_order: Sequence[int],
    text_scores: Mapping[int, float],
    *,
    k: float = RRF_K,
) -> dict[int, float]:
    """Reciprocal rank fusion of the vector order and the positive BM25 order.

    Every candidate keeps its vector rank; only candidates with a positive
    lexical score get a text rank (ties keep the vector order).
    """
    vector_rank = {key: rank for rank, key in enumerate(vector_order, start=1)}
    fused = {key: 1.0 / (k + rank) for key, rank in vector_rank.items()}
    text_order = sorted(
        (key for key in vector_order if text_scores.get(key, 0.0) > 0),
        key=lambda key: (-text_scores[key], vector_rank[key]),
    )
    for rank, key in enumerate(text_order, start=1):
        fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    return fused


def rerank_candidates(
    vector_order: Sequence[int],
    texts: Mapping[int, str],
    terms: Sequence[str],
    *,
    k: float = RRF_K,
) -> tuple[dict[int, float], list[str], dict[int, float]]:
    """BM25 over ``texts`` with the CJK fallback, then RRF with ``vector_order``.

    Returns the lexical scores, the terms that produced them, and the fused
    scores. A pure function of plain values: the search runs it on its CPU
    pool, off the event loop.
    """
    text_scores, used_terms = candidate_bm25_with_fallback(texts, terms)
    return text_scores, used_terms, fuse_vector_and_text(vector_order, text_scores, k=k)


__all__ = [
    "BM25_B",
    "BM25_K1",
    "RRF_K",
    "candidate_bm25",
    "candidate_bm25_with_fallback",
    "fuse_vector_and_text",
    "rerank_candidates",
]
