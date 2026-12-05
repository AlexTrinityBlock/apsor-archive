"""Flat, fixed-window indexing rules for past conversation messages.

Conversation memory is deliberately simple: raw text windows, no extraction,
hierarchy, or graph. Each window is at most 256 characters and overlaps the
next by 32 characters (stride 224), so a phrase that straddles a window
boundary remains retrievable from both sides. The only structure is the stable
``agent_entry`` id attached to every window at retrieval time.

Besides user and assistant messages, the ``<summary>`` of a model-written
``pi.compaction`` entry is indexed and readable the same way: it is the only
place intermediate results and their sources survive a compaction. A hit is
labelled as a compaction summary with the entry ids it covers, so the original
messages can be opened. The request log and the verbatim latest request of a
compaction are copies of user messages that are already indexed, and a
deterministic (fallback) summary is a mechanical restatement of indexed
messages and of tool results, which are never indexed; neither is searchable.

When a model summary was longer than the display-summary target, the
compaction holds the shortened display summary and the whole text is stored
as ``pi.full-summary`` parts written in the same transaction. Each part is its
own history record (indexed, grep-able, readable by id) whose text starts with
a header naming the compaction and the other parts, so a part found alone
still leads to the rest.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_FULL_SUMMARY,
    KIND_USER,
)
from app.module.agent.domain.compaction_summary_domain import (
    SEARCHABLE_SUMMARY_SOURCES,
    compaction_summary_text,
)
from app.module.agent.domain.companion_persona_domain import strip_speaker_attribution
from app.module.agent.domain.summary_parts_domain import (
    DISPLAY_SUMMARY_VIEW,
    FULL_SUMMARY_VIEW,
    full_summary_part_text,
)
from app.shared.retrieval import (
    HISTORY_RESULT_LIMIT,
    HISTORY_RRF_K,
    HISTORY_VECTOR_RECALL_LIMIT,
    HISTORY_WINDOW_CHARS,
    HISTORY_WINDOW_OVERLAP_CHARS,
    HISTORY_WINDOW_STRIDE_CHARS,
)
from app.shared.text.ngram import count_terms

# A user message is capped at 32,000 characters by the API; the tool returns
# the full immutable message unless the run's own tool-result budget clips it.
HISTORY_MESSAGE_MAX_CHARS = 32_000
HISTORY_MESSAGE_NEIGHBOR_LIMIT = 5
HISTORY_INDEX_BATCH_SIZE = 100
HISTORY_INDEX_INTERVAL_SECONDS = 30

# The messages a person and an assistant said; neighbours are read from these.
HISTORY_MESSAGE_KINDS = (KIND_USER, KIND_ASSISTANT)
# Every entry kind history search, grep, and ``history_message`` can return.
HISTORY_INDEXED_KINDS = (KIND_USER, KIND_ASSISTANT, KIND_COMPACTION, KIND_FULL_SUMMARY)
# The role a compaction summary is reported with.
COMPACTION_ROLE = "compaction"


@dataclass(frozen=True)
class HistoryWindow:
    """One deterministic, 1-based searchable window of a message."""

    index: int
    content: str
    char_count: int
    token_count: int


@dataclass(frozen=True)
class HistoryMessage:
    """One user or assistant message as the history tool sees it."""

    entry_id: int
    conversation_id: int
    conversation_title: str
    role: str
    created_at: datetime
    content: str
    # Which librarian said an assistant message (``None``: the archive assistant
    # or a user message).
    speaker_ref: str | None = None
    speaker_name: str | None = None
    # For a compaction summary (``role == "compaction"``): the first and last
    # entry ids of the conversation it summarizes.
    covers_first_entry_id: int | None = None
    covers_last_entry_id: int | None = None
    # ``display_summary`` (a compaction) or ``full_summary`` (one stored part
    # of a full summary); ``None`` for a message or an older compaction.
    summary_view: str | None = None
    # A display summary: whether it is the whole summary, and the ids of the
    # full-summary parts when it was shortened.
    complete: bool | None = None
    full_summary_part_ids: tuple[int, ...] = ()
    # A full-summary part: its compaction, position, and neighbouring parts.
    compaction_entry_id: int | None = None
    part: int | None = None
    parts: int | None = None
    previous_part_id: int | None = None
    next_part_id: int | None = None

    @property
    def is_compaction(self) -> bool:
        """Return whether this is a compaction summary rather than a message."""
        return self.role == COMPACTION_ROLE

    @property
    def speaker_label(self) -> str:
        """Return who said it: ``you`` for the person, a librarian's name, or ``assistant``."""
        if self.role == "user":
            return "you"
        if self.is_compaction:
            return "compaction summary"
        return self.speaker_name or "assistant"


@dataclass(frozen=True)
class HistoryMessageRead:
    """A focused message with bounded chronological neighbours."""

    target: HistoryMessage
    before: list[HistoryMessage]
    after: list[HistoryMessage]


@dataclass(frozen=True)
class HistoryGrepMatch:
    """One past message that contains at least one grep term."""

    message: HistoryMessage
    terms: list[str]
    match_count: int
    snippet: str


@dataclass(frozen=True)
class HistoryGrepResult:
    """The newest past messages that contain any term of a grep query."""

    query: str
    terms: list[str]
    matches: list[HistoryGrepMatch]
    has_more: bool


def normalize_history_text(value: str) -> str:
    """Normalize line endings and remove characters that cannot be indexed."""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return normalized.strip()


def history_windows(value: str) -> list[HistoryWindow]:
    """Split text into 256-character windows with a 32-character overlap.

    Text at or below one window becomes one window. Longer text walks the
    string in 224-character strides. The final window is only emitted when the
    previous one did not already reach the end, so a 256-character text does
    not grow a redundant tail window.
    """
    normalized = normalize_history_text(value)
    if not normalized:
        return []

    windows: list[str] = []
    if len(normalized) <= HISTORY_WINDOW_CHARS:
        windows.append(normalized)
    else:
        start = 0
        while start < len(normalized):
            windows.append(normalized[start : start + HISTORY_WINDOW_CHARS])
            if start + HISTORY_WINDOW_CHARS >= len(normalized):
                break
            start += HISTORY_WINDOW_STRIDE_CHARS

    return [
        HistoryWindow(
            index=index,
            content=window,
            char_count=len(window),
            token_count=count_terms(window),
        )
        for index, window in enumerate(
            (window for window in windows if window.strip()),
            start=1,
        )
    ]


def entry_message_text(
    kind: str,
    messages: Sequence[Mapping[str, Any]] | None,
    data: object = None,
) -> str:
    """Extract indexable text from one immutable transcript entry.

    Only the provider-facing text of a user or assistant message is indexed;
    a full-summary part has no provider text and reads its header and body
    from ``data``.
    Chat-image parts, tool calls, and UI-only data are not conversation text.
    A speaker label an older assistant reply carries in its text is metadata,
    not words, so it is stripped (history search, ``history_message``, and
    ``recall_my_memories`` all read through here).
    """
    if kind == KIND_FULL_SUMMARY:
        return normalize_history_text(full_summary_part_text(data))
    text = _entry_text(kind, messages)
    if kind == KIND_ASSISTANT and text:
        return normalize_history_text(strip_speaker_attribution(text))
    return text


def entry_index_text(
    kind: str,
    messages: Sequence[Mapping[str, Any]] | None,
    data: object,
) -> str:
    """Return the text the history indexer windows for one entry.

    A compaction contributes its summary only when a model wrote it (the
    agent's own handoff note, or an older auxiliary-model summary;
    ``is_searchable_compaction``). The replies of a compaction turn are the
    agent writing to itself; the boundary already indexes the note, so they
    are not windowed again. A copy of the person's message that a compaction
    carried past its boundary (``carried_from_entry_id``) is found through its
    original. Everything else is ``entry_message_text``.
    """
    if kind == KIND_COMPACTION and not is_searchable_compaction(data):
        return ""
    if kind == KIND_ASSISTANT and is_compaction_turn_data(data):
        return ""
    if isinstance(data, Mapping) and isinstance(data.get("carried_from_entry_id"), int):
        return ""
    return entry_message_text(kind, messages, data)


def is_searchable_compaction(data: object) -> bool:
    """Return whether a compaction's summary was written by a model."""
    return isinstance(data, Mapping) and data.get("summary_source") in SEARCHABLE_SUMMARY_SOURCES


def is_compaction_turn_data(data: object) -> bool:
    """Return whether an entry's ``data`` marks it as part of a compaction turn."""
    return isinstance(data, Mapping) and bool(data.get("compaction_run_id"))


def compaction_coverage(data: object) -> tuple[int | None, int | None]:
    """Return the first and last entry id a compaction summary was written from.

    The ids come from ``data.source_entry_ids`` (the entries the summariser
    read, including a previous compaction). Missing or malformed data gives
    ``(None, None)``.
    """
    raw = data.get("source_entry_ids") if isinstance(data, Mapping) else None
    if not isinstance(raw, list):
        return None, None
    ids = [value for value in raw if isinstance(value, int) and not isinstance(value, bool)]
    if not ids:
        return None, None
    return min(ids), max(ids)


def summary_labels(kind: str, data: object) -> dict[str, Any]:
    """Return the ``HistoryMessage`` summary fields of a compaction or a part."""
    values = data if isinstance(data, Mapping) else {}
    if kind == KIND_FULL_SUMMARY:
        part_ids = _int_list(values.get("part_ids"))
        part = _int(values.get("part"))
        parts = _int(values.get("parts"))
        previous = part_ids[part - 2] if part is not None and 1 < part <= len(part_ids) else None
        following = part_ids[part] if part is not None and 0 < part < len(part_ids) else None
        return {
            "summary_view": FULL_SUMMARY_VIEW,
            "compaction_entry_id": _int(values.get("compaction_entry_id")),
            "part": part,
            "parts": parts,
            "previous_part_id": previous,
            "next_part_id": following,
            "full_summary_part_ids": tuple(part_ids),
        }
    if kind == KIND_COMPACTION and values.get("summary_view") == DISPLAY_SUMMARY_VIEW:
        part_ids = _int_list(values.get("full_summary_part_ids"))
        return {
            "summary_view": DISPLAY_SUMMARY_VIEW,
            "complete": not part_ids,
            "full_summary_part_ids": tuple(part_ids),
        }
    return {}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _int_list(value: object) -> list[int]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, int) and not isinstance(item, bool)]


def _entry_text(
    kind: str,
    messages: Sequence[Mapping[str, Any]] | None,
) -> str:
    if kind not in HISTORY_INDEXED_KINDS or not messages:
        return ""
    if kind == KIND_COMPACTION:
        return _compaction_text(messages)
    for message in messages:
        role = message.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = message.get("content")
        if isinstance(content, str):
            return normalize_history_text(content)
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                part_type = part.get("type")
                text = part.get("text")
                if part_type in {None, "text"} and isinstance(text, str):
                    parts.append(text)
            return normalize_history_text("\n".join(parts))
        if isinstance(content, Mapping):
            text = content.get("text")
            if isinstance(text, str):
                return normalize_history_text(text)
    return ""


def _compaction_text(messages: Sequence[Mapping[str, Any]]) -> str:
    """Return the unescaped ``<summary>`` of a stored compaction message.

    A forced compaction prefixes the rendered template; only the summary
    element is ever history text.
    """
    for message in messages:
        content = message.get("content")
        if isinstance(content, str) and "</summary>" in content:
            return normalize_history_text(compaction_summary_text(content))
    return ""


__all__ = [
    "COMPACTION_ROLE",
    "HISTORY_INDEXED_KINDS",
    "HISTORY_INDEX_BATCH_SIZE",
    "HISTORY_INDEX_INTERVAL_SECONDS",
    "HISTORY_MESSAGE_KINDS",
    "HISTORY_MESSAGE_MAX_CHARS",
    "HISTORY_MESSAGE_NEIGHBOR_LIMIT",
    "HISTORY_RESULT_LIMIT",
    "HISTORY_RRF_K",
    "HISTORY_VECTOR_RECALL_LIMIT",
    "HISTORY_WINDOW_CHARS",
    "HISTORY_WINDOW_OVERLAP_CHARS",
    "HISTORY_WINDOW_STRIDE_CHARS",
    "HistoryGrepMatch",
    "HistoryGrepResult",
    "HistoryMessage",
    "HistoryMessageRead",
    "HistoryWindow",
    "compaction_coverage",
    "entry_index_text",
    "entry_message_text",
    "history_windows",
    "is_compaction_turn_data",
    "is_searchable_compaction",
    "normalize_history_text",
    "summary_labels",
]
