"""File index profile: how file text is chunked and how many file chunks a search returns.

The profile is one global, root-managed setting (``file_index_config``). Each
file records the profile key its chunks were built with
(``file.chunk_profile``); a file whose key differs from the current profile is
"out of date" until its owner rebuilds the index. ``file_search_top_k``,
``memory_search_top_k``, and ``summary_search_top_k`` are not part of the key:
they change retrieval only (how many of the top RRF-ranked results of each kind
a search keeps), never stored chunks. The memory and summary limits are not
part of any preset either; switching presets keeps them.

Presets keep the choice simple for a family archive. ``precise`` and
``balanced`` share the chunk shape the owner benchmarked best (256 estimated
tokens, 32 overlap) and differ only in how many file passages a search
returns, so switching between them never needs a rebuild. ``legacy`` is the
original 4,000/500-character profile.
"""

import math
from dataclasses import dataclass
from typing import Final, Literal

from app.module.knowledge.domain.chunking_domain import ChunkUnit
from app.shared.text.token_estimate import ESTIMATOR_VERSION

PresetId = Literal["precise", "balanced", "legacy", "custom"]

PRESET_PRECISE: Final = "precise"
PRESET_BALANCED: Final = "balanced"
PRESET_LEGACY: Final = "legacy"
PRESET_CUSTOM: Final = "custom"
PRESET_IDS: Final[tuple[str, ...]] = (
    PRESET_PRECISE,
    PRESET_BALANCED,
    PRESET_LEGACY,
    PRESET_CUSTOM,
)

# Chunker algorithm version. Bump it when ``chunk_text`` output changes for the
# same input and settings; every profile key changes with it.
CHUNKER_VERSION: Final = "c1"

TOKEN_SIZE_RANGE: Final = (64, 2_048)
CHAR_SIZE_RANGE: Final = (1_000, 20_000)
# A result count is at least 1; its upper bound is the search candidate pool
# (``search_candidate_limit``), checked where the pool size is known.
TOP_K_MIN: Final = 1
# Frozen conversations from before the configurable top-k keep this default.
LEGACY_TOP_K: Final = 8
# Memories and summaries a search keeps by default.
DEFAULT_MEMORY_TOP_K: Final = 16
DEFAULT_SUMMARY_TOP_K: Final = 16
TOP_K_FIELDS: Final = ("file_search_top_k", "memory_search_top_k", "summary_search_top_k")


class InvalidFileIndexProfileError(ValueError):
    """A profile value outside the supported ranges."""


@dataclass(frozen=True)
class FileIndexProfile:
    """One validated file chunking and retrieval profile."""

    preset: str
    chunk_unit: ChunkUnit
    chunk_size: int
    chunk_overlap: int
    file_search_top_k: int
    memory_search_top_k: int = DEFAULT_MEMORY_TOP_K
    summary_search_top_k: int = DEFAULT_SUMMARY_TOP_K

    def __post_init__(self) -> None:
        if self.preset not in PRESET_IDS:
            raise InvalidFileIndexProfileError("preset is not supported.")
        if self.chunk_unit not in ("chars", "tokens"):
            raise InvalidFileIndexProfileError("chunk_unit must be chars or tokens.")
        for name in ("chunk_size", "chunk_overlap", *TOP_K_FIELDS):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise InvalidFileIndexProfileError(f"{name} must be an integer.")
        low, high = size_range(self.chunk_unit)
        if not low <= self.chunk_size <= high:
            raise InvalidFileIndexProfileError(
                f"chunk_size must be between {low} and {high} {self.chunk_unit}."
            )
        if self.chunk_overlap < 0 or self.chunk_overlap * 2 > self.chunk_size:
            raise InvalidFileIndexProfileError(
                "chunk_overlap must be between 0 and half of chunk_size."
            )
        for name in TOP_K_FIELDS:
            if getattr(self, name) < TOP_K_MIN:
                raise InvalidFileIndexProfileError(f"{name} must be at least {TOP_K_MIN}.")
        preset = PRESETS.get(self.preset) if self.preset != PRESET_CUSTOM else None
        if preset is not None and preset.values() != self.values():
            raise InvalidFileIndexProfileError(
                "A named preset must use its own values; choose custom to change them."
            )

    def values(self) -> tuple[str, int, int, int]:
        return (self.chunk_unit, self.chunk_size, self.chunk_overlap, self.file_search_top_k)

    @property
    def profile_key(self) -> str:
        return profile_key(self.chunk_unit, self.chunk_size, self.chunk_overlap)

    @property
    def approx_chars_per_chunk(self) -> int:
        """A rough character length of one chunk's new text (without overlap)."""
        stride = max(1, self.chunk_size - self.chunk_overlap)
        if self.chunk_unit == "chars":
            return stride
        return max(1, int(stride * APPROX_CHARS_PER_TOKEN))


# Mixed Chinese and English archive text measures roughly this many
# characters per estimated token; used for estimates only, never for cutting.
APPROX_CHARS_PER_TOKEN: Final = 2.3


@dataclass(frozen=True)
class _PresetValues:
    chunk_unit: ChunkUnit
    chunk_size: int
    chunk_overlap: int
    file_search_top_k: int

    def values(self) -> tuple[str, int, int, int]:
        return (self.chunk_unit, self.chunk_size, self.chunk_overlap, self.file_search_top_k)


PRESETS: Final[dict[str, _PresetValues]] = {
    PRESET_PRECISE: _PresetValues("tokens", 256, 32, 16),
    PRESET_BALANCED: _PresetValues("tokens", 256, 32, 8),
    PRESET_LEGACY: _PresetValues("chars", 4_000, 500, LEGACY_TOP_K),
}


def size_range(unit: str) -> tuple[int, int]:
    return TOKEN_SIZE_RANGE if unit == "tokens" else CHAR_SIZE_RANGE


def profile_key(unit: str, size: int, overlap: int) -> str:
    """Return the stored key that identifies a chunk shape.

    ``chars:4000:500:c1`` or ``tokens:256:32:c1+e1``; the token form carries
    the estimator version because the estimator decides the boundaries.
    """
    if unit == "tokens":
        return f"tokens:{size}:{overlap}:{CHUNKER_VERSION}+{ESTIMATOR_VERSION}"
    return f"chars:{size}:{overlap}:{CHUNKER_VERSION}"


@dataclass(frozen=True)
class ParsedProfileKey:
    unit: ChunkUnit
    size: int
    overlap: int


def parse_profile_key(key: str | None) -> ParsedProfileKey | None:
    """Parse a stored key; ``None`` for a missing or unrecognized key."""
    if not key:
        return None
    parts = key.split(":")
    if len(parts) != 4 or parts[0] not in ("chars", "tokens"):
        return None
    try:
        size = int(parts[1])
        overlap = int(parts[2])
    except ValueError:
        return None
    unit: ChunkUnit = "chars" if parts[0] == "chars" else "tokens"
    return ParsedProfileKey(unit, size, overlap)


def preset_profile(preset: str) -> FileIndexProfile:
    values = PRESETS[preset]
    return FileIndexProfile(
        preset=preset,
        chunk_unit=values.chunk_unit,
        chunk_size=values.chunk_size,
        chunk_overlap=values.chunk_overlap,
        file_search_top_k=values.file_search_top_k,
    )


DEFAULT_PROFILE: Final = preset_profile(PRESET_PRECISE)
LEGACY_PROFILE: Final = preset_profile(PRESET_LEGACY)


@dataclass(frozen=True)
class RebuildEstimateInputs:
    """Counts only; the service fills them from aggregate queries."""

    files: int
    source_chars: int
    sample_chars: int
    sample_tokens: int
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
    profile: FileIndexProfile,
    *,
    context_enabled: bool,
    embedding_batch_size: int,
    context_concurrency: int,
) -> RebuildEstimate:
    """Estimate the work of rebuilding ``inputs.files`` with ``profile``."""
    if inputs.files <= 0:
        return RebuildEstimate(0, 0, 0, 0, 0, 0, 0)
    stride = max(1, profile.chunk_size - profile.chunk_overlap)
    if profile.chunk_unit == "chars":
        chars_per_unit = 1.0
    elif inputs.sample_tokens > 0:
        chars_per_unit = max(0.5, inputs.sample_chars / inputs.sample_tokens)
    else:
        chars_per_unit = APPROX_CHARS_PER_TOKEN
    units = inputs.source_chars / chars_per_unit
    est_chunks = max(inputs.files, math.ceil(units / stride))
    large_units = inputs.large_file_chars / chars_per_unit
    large_chunks = min(est_chunks, math.ceil(large_units / stride)) if inputs.large_files else 0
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
    "APPROX_CHARS_PER_TOKEN",
    "CHUNKER_VERSION",
    "DEFAULT_PROFILE",
    "LEGACY_PROFILE",
    "LEGACY_TOP_K",
    "PRESETS",
    "PRESET_BALANCED",
    "PRESET_CUSTOM",
    "PRESET_IDS",
    "PRESET_LEGACY",
    "PRESET_PRECISE",
    "TOP_K_MIN",
    "FileIndexProfile",
    "InvalidFileIndexProfileError",
    "ParsedProfileKey",
    "RebuildEstimate",
    "RebuildEstimateInputs",
    "estimate_rebuild",
    "parse_profile_key",
    "preset_profile",
    "profile_key",
    "size_range",
]
