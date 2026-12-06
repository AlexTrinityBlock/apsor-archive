"""Search result counts and the file index rebuild estimate.

Every indexed text is cut into the archive's one window shape
(``app.shared.text.windows``); nothing about chunking is configurable. The
global, root-managed ``file_index_config`` row holds only how many of the top
RRF-ranked results of each kind a search keeps (``SearchLimits``). Changing a
limit changes retrieval only, never stored chunks.

A file version records the shape its chunks were cut with
(``file.chunk_profile``); a version whose key is not ``WINDOW_SHAPE`` was cut
before the windows existed and is "out of date" until the index rebuild
re-cuts it.
"""

import math
from dataclasses import dataclass
from typing import Final

from app.shared.text.windows import WINDOW_STRIDE_CHARS

# A result count is at least 1; its upper bound is the search candidate pool
# (``search_candidate_limit``), checked where the pool size is known.
TOP_K_MIN: Final = 1
DEFAULT_FILE_TOP_K: Final = 16
DEFAULT_MEMORY_TOP_K: Final = 16
DEFAULT_SUMMARY_TOP_K: Final = 16
TOP_K_FIELDS: Final = ("file_search_top_k", "memory_search_top_k", "summary_search_top_k")


class InvalidSearchLimitsError(ValueError):
    """A result count outside the supported range."""


@dataclass(frozen=True)
class SearchLimits:
    """How many results of each kind a search keeps from the top of the RRF order."""

    file_search_top_k: int = DEFAULT_FILE_TOP_K
    memory_search_top_k: int = DEFAULT_MEMORY_TOP_K
    summary_search_top_k: int = DEFAULT_SUMMARY_TOP_K

    def __post_init__(self) -> None:
        for name in TOP_K_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise InvalidSearchLimitsError(f"{name} must be an integer.")
            if value < TOP_K_MIN:
                raise InvalidSearchLimitsError(f"{name} must be at least {TOP_K_MIN}.")


DEFAULT_SEARCH_LIMITS: Final = SearchLimits()


@dataclass(frozen=True)
class RebuildEstimateInputs:
    """Counts only; the service fills them from aggregate queries."""

    files: int
    source_chars: int
    large_files: int
    large_file_chars: int


@dataclass(frozen=True)
class RebuildEstimate:
    files: int
    est_chunks: int
    context_calls: int
    files_without_context: int
    embedding_batches: int
    minutes_low: int
    minutes_high: int


def estimate_rebuild(
    inputs: RebuildEstimateInputs,
    *,
    context_enabled: bool,
    embedding_batch_size: int,
    context_concurrency: int,
) -> RebuildEstimate:
    """Estimate the work of re-cutting ``inputs.files`` into windows."""
    if inputs.files <= 0:
        return RebuildEstimate(0, 0, 0, 0, 0, 0, 0)
    est_chunks = max(inputs.files, math.ceil(inputs.source_chars / WINDOW_STRIDE_CHARS))
    large_chunks = (
        min(est_chunks, math.ceil(inputs.large_file_chars / WINDOW_STRIDE_CHARS))
        if inputs.large_files
        else 0
    )
    context_calls = max(0, est_chunks - large_chunks) if context_enabled else 0
    batches = math.ceil(est_chunks / max(1, embedding_batch_size))
    concurrency = max(1, context_concurrency)
    seconds_low = context_calls / concurrency * 0.8 + batches * 0.3
    seconds_high = context_calls / concurrency * 2.5 + batches * 1.0
    return RebuildEstimate(
        files=inputs.files,
        est_chunks=est_chunks,
        context_calls=context_calls,
        files_without_context=inputs.large_files if context_enabled else inputs.files,
        embedding_batches=batches,
        minutes_low=max(1, math.ceil(seconds_low / 60)),
        minutes_high=max(1, math.ceil(seconds_high / 60)),
    )


__all__ = [
    "DEFAULT_FILE_TOP_K",
    "DEFAULT_MEMORY_TOP_K",
    "DEFAULT_SEARCH_LIMITS",
    "DEFAULT_SUMMARY_TOP_K",
    "TOP_K_FIELDS",
    "TOP_K_MIN",
    "InvalidSearchLimitsError",
    "RebuildEstimate",
    "RebuildEstimateInputs",
    "SearchLimits",
    "estimate_rebuild",
]
