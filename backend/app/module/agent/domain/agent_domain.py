"""Pure value objects for the immutable agent transcript.

The provider-facing ``model`` messages and the UI/diagnostic ``data`` payloads are
separate projections of the same append-only entry log. This module owns the
shared vocabulary and the validation of context edits; it performs no I/O.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

KIND_USER = "pi.user"
KIND_ASSISTANT = "pi.assistant"
KIND_TOOL_RESULT = "pi.tool-result"
KIND_PAGE_CONTEXT = "pi.page-context"
KIND_SYSTEM = "pi.system"
KIND_RESET = "pi.reset"
KIND_COMPACTION = "pi.compaction"
# One part of the full summary behind a model-written compaction whose display
# summary was shortened. It is history text only: ``model`` is empty, the text
# lives in ``data``, and it is written just before its compaction boundary so
# it never joins an active context.
KIND_FULL_SUMMARY = "pi.full-summary"
# The system's request that the main agent write its own handoff note before a
# compaction. It replays as a normal user message, so the compaction turn is
# answered by the agent's own model with its own tools; it is never a user
# request, never indexed as history, and the boundary that follows hides it.
KIND_COMPACTION_REQUEST = "pi.compaction-request"
KIND_NOTICE = "ui.notice"

ENTRY_KINDS = (
    KIND_USER,
    KIND_ASSISTANT,
    KIND_TOOL_RESULT,
    KIND_PAGE_CONTEXT,
    KIND_SYSTEM,
    KIND_RESET,
    KIND_COMPACTION,
    KIND_FULL_SUMMARY,
    KIND_COMPACTION_REQUEST,
    KIND_NOTICE,
)

MODEL_REQUIRED_KINDS = (
    KIND_USER,
    KIND_ASSISTANT,
    KIND_TOOL_RESULT,
    KIND_PAGE_CONTEXT,
    KIND_SYSTEM,
)

MAX_PAGE_CONTEXT_CHARS = 6000

EDIT_ACTION_OMIT = "omit"
EDIT_ACTION_REPLACE = "replace"
EDIT_ACTIONS = (EDIT_ACTION_OMIT, EDIT_ACTION_REPLACE)

RUN_RUNNING = "running"
RUN_WAITING = "waiting"
RUN_COMPLETED = "completed"
RUN_FAILED = "failed"
RUN_CANCELLED = "cancelled"

# ``agent_run.purpose``: a run answers a message, or is a manual compaction
# (which Retry never re-runs).
RUN_PURPOSE_MESSAGE = "message"
RUN_PURPOSE_COMPACTION = "compaction"

RUN_STATUSES = (
    RUN_RUNNING,
    RUN_WAITING,
    RUN_COMPLETED,
    RUN_FAILED,
    RUN_CANCELLED,
)
ACTIVE_RUN_STATUSES = (RUN_RUNNING, RUN_WAITING)
TERMINAL_RUN_STATUSES = (RUN_COMPLETED, RUN_FAILED, RUN_CANCELLED)

CONVERSATION_ACTIVE = "active"
CONVERSATION_ARCHIVED = "archived"
CONVERSATION_STATUSES = (CONVERSATION_ACTIVE, CONVERSATION_ARCHIVED)

ERROR_FINISH_REASONS = frozenset({"error", "aborted", "cancelled", "canceled"})

MAX_PARALLEL_TOOLS = 6
# The one total-context limit: fold older turns into a summary once the
# estimated active context passes this many tokens (see the trigger share
# below). There is no other per-request or per-turn context budget.
COMPACTION_THRESHOLD_TOKENS = 75_000
# The agent is asked to write its own handoff note once the estimated context
# passes this share of the compaction threshold, so the compaction turn still
# has room for its tool results and the note itself (80% of the default 75,000
# tokens is 60,000, leaving 15,000). The threshold itself stays the hard line:
# past it, the compaction turn is offered no more tools. Root edits the share on
# the agent runtime settings; the bounds match the ``agent_config`` CHECK.
COMPACTION_TRIGGER_PERCENT = 80
MIN_COMPACTION_TRIGGER_PERCENT = 50
MAX_COMPACTION_TRIGGER_PERCENT = 95
# One tool result may use at most this share of the compaction threshold,
# converted to characters with the model's ratio (a quarter of the default
# 75,000 tokens is 18,750 tokens, about 56,000 characters at 3 per token). It is
# derived, not a setting; the floor keeps a tiny threshold usable.
TOOL_RESULT_SHARE_OF_THRESHOLD = 0.25
MIN_TOOL_RESULT_CHARS = 4_000
# The mechanical parts of one compaction entry are sized by one character
# budget. A share of it is reserved for the latest user request, copied
# verbatim; of the remainder one third goes to the log of earlier requests and
# two thirds bound the deterministic (fallback) summary.
# The defaults give the latest request 10,000 characters (40% of 25,000), the
# request log 5,000, and the deterministic summary 10,000. A model-written
# summary is not sized by this budget: it has its own soft display-summary
# target below. Root edits both on the agent runtime settings; the bounds
# below match the ``agent_config`` CHECKs.
COMPACTION_BUDGET_CHARS = 25_000
MIN_COMPACTION_BUDGET_CHARS = 8_000
MAX_COMPACTION_BUDGET_CHARS = 40_000
COMPACTION_LAST_USER_PERCENT = 40
MIN_COMPACTION_LAST_USER_PERCENT = 10
MAX_COMPACTION_LAST_USER_PERCENT = 70
# The display summary is the part of a model-written compaction summary the
# model sees in context. The target is soft: the agent is asked to fit its
# handoff note within it, and a longer answer is kept whole as the full summary (stored in
# parts in the conversation history) while the display summary keeps the
# protected sections whole and shortens only the results and dead ends.
COMPACTION_DISPLAY_SUMMARY_CHARS = 15_000
MIN_COMPACTION_DISPLAY_SUMMARY_CHARS = 2_000
MAX_COMPACTION_DISPLAY_SUMMARY_CHARS = 40_000
# The hard ceiling of a full summary only stops runaway output: four times the
# display target, never more than 60,000 characters.
FULL_SUMMARY_TARGET_MULTIPLIER = 4
FULL_SUMMARY_MAX_CHARS = 60_000
# A full summary is stored in parts of at most this many characters (or the
# display target, when smaller), so every part reads whole through
# ``history_message``.
FULL_SUMMARY_PART_MAX_CHARS = 16_000


def full_summary_max_chars(display_summary_chars: int) -> int:
    """Return the hard character ceiling of a full summary."""
    return min(
        FULL_SUMMARY_MAX_CHARS,
        display_summary_chars * FULL_SUMMARY_TARGET_MULTIPLIER,
    )


def full_summary_part_chars(display_summary_chars: int) -> int:
    """Return the size of one stored full-summary part."""
    return min(FULL_SUMMARY_PART_MAX_CHARS, display_summary_chars)


def split_compaction_budget(budget_chars: int, last_user_percent: int) -> tuple[int, int, int]:
    """Return ``(latest request, request log, summary)`` character caps.

    The latest request gets ``last_user_percent`` of the budget (rounded down);
    the request log gets a third of the remainder (rounded down) and the summary
    the rest, so the three caps always add up to the budget exactly.
    """
    last_user = budget_chars * last_user_percent // 100
    remainder = budget_chars - last_user
    requests = remainder // 3
    return last_user, requests, remainder - requests


(
    MAX_COMPACTION_LAST_USER_CHARS,
    MAX_COMPACTION_REQUESTS_CHARS,
    MAX_COMPACTION_SUMMARY_CHARS,
) = split_compaction_budget(COMPACTION_BUDGET_CHARS, COMPACTION_LAST_USER_PERCENT)
# Provider reasoning is display-only telemetry. It is bounded once on the path
# into the transcript so a long or repeated thinking stream cannot inflate an
# entry; the provider-facing message never contains it.
MAX_ASSISTANT_REASONING_CHARS = 20_000
AUTO_COMPACTION_ENABLED = True
PARALLEL_TOOLS_ENABLED = True
# Memory writes wait for an explicit user decision by default. The waiting and
# approval flow lives in the approval feature; this flag only stores whether the
# owner wants that gate enabled.
SAVE_MEMORY_REQUIRES_APPROVAL = True
# render_plot budgets. The trace and nesting caps stay code constants because
# they protect the renderer itself; point, byte, and node budgets are runtime
# data so a deployment can trade chart detail for its own storage and bandwidth.
MAX_PLOT_POINTS = 10_000
MAX_PLOT_BYTES = 600_000
MAX_PLOT_NODES = 100_000

EditAction = Literal["omit", "replace"]


@dataclass(frozen=True)
class ContextEdit:
    """One immutable context-only override attached to an entry."""

    target_entry_id: int
    action: EditAction
    messages: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class TranscriptEntry:
    """An entry in the form the context builder needs."""

    id: int
    kind: str
    messages: tuple[dict[str, Any], ...] = ()
    data: dict[str, Any] | list[Any] | None = None
    head_entry_id: int | None = None
    edits: tuple[ContextEdit, ...] = ()
    by_run_id: int | None = None


@dataclass(frozen=True)
class StoredEntryText:
    """One stored entry as read for a context replay, its JSONB columns as JSON text.

    The query reads ``model``, ``data``, and ``edits`` as text so the decoding
    (``transcript_from_stored_text``) can run off the event loop on plain strings.
    """

    id: int
    kind: str
    model: str | None
    data: str | None
    head_entry_id: int | None
    edits: str | None
    by_run_id: int | None


def _json_or_none(value: str | None) -> Any:
    return None if value is None else json.loads(value)


def transcript_from_stored_text(rows: Sequence[StoredEntryText]) -> list[TranscriptEntry]:
    """Decode stored entries into transcript entries; pure and thread-safe.

    ``json.loads`` is the decoder the database driver applies to JSONB, so the
    entries equal the ones decoded on the loop. Invalid stored edits raise
    ``ValueError`` (``parse_edits``).
    """
    transcript: list[TranscriptEntry] = []
    for row in rows:
        model = _json_or_none(row.model)
        transcript.append(
            TranscriptEntry(
                id=row.id,
                kind=row.kind,
                messages=tuple(model or []),
                data=_json_or_none(row.data),
                head_entry_id=row.head_entry_id,
                edits=parse_edits(_json_or_none(row.edits)),
                by_run_id=row.by_run_id,
            )
        )
    return transcript


@dataclass(frozen=True)
class ProviderContext:
    """The exact provider request derived from the entry log."""

    system_message: dict[str, Any]
    tools: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    source_entry_ids: list[int]
    cache_prefix_hash: str
    # The versions frozen into this conversation's ``pi.system`` entry. Empty
    # when the transcript has no system snapshot (for example an empty context).
    prompt_version: str = ""
    tools_version: str = ""
    # Whether any replayed reply was wrapped in ``<reply speaker=...>`` with
    # who said it; the per-request status block then carries the rule that the
    # wrapper is metadata.
    labeled_speakers: bool = False


@dataclass(frozen=True)
class EntryDraft:
    """A new immutable entry before the repository assigns an id.

    A draft whose text must name its own id (or the ids of entries written
    with it) sets ``reserve_ids`` and ``finalize``: the repository reserves
    that many entry ids, in ascending order, inside the inserting transaction
    and calls ``finalize`` with them; it returns the drafts to insert with
    those ids, in the same order, the last one being the entry itself. No
    stored entry is ever rewritten to add an id afterwards.
    """

    kind: str
    messages: list[dict[str, Any]]
    data: dict[str, Any] | list[Any] | None = None
    reserve_ids: int = 0
    finalize: Callable[[Sequence[int]], list["EntryDraft"]] | None = field(
        default=None, compare=False, repr=False
    )


@dataclass(frozen=True)
class ApprovalDraft:
    """A pending confirmation write and the snapshot needed to resume its run."""

    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    preview: dict[str, Any]
    resume_state: dict[str, Any]
    # A paused run_code program's interpreter dump (owner-only row).
    sandbox_snapshot: bytes | None = None


@dataclass(frozen=True)
class AgentStreamEvent:
    """One transport event in an agent turn stream."""

    event: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolOutcome:
    """The normalized result of one tool execution."""

    content: str
    data: dict[str, Any]
    status: str = "ok"
    error_code: str | None = None
    resource: dict[str, Any] | None = None


def parse_edits(raw: object) -> tuple[ContextEdit, ...]:
    """Validate and normalize the JSONB ``edits`` array.

    Invalid stored edits are a consistency error; the caller translates the
    ``ValueError`` into an application error with a stable code.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("edits must be an array.")
    parsed: list[ContextEdit] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"edits[{index}] must be an object.")
        unknown = set(item) - {"target_entry_id", "action", "messages"}
        if unknown:
            raise ValueError(f"edits[{index}] has unknown keys: {', '.join(sorted(unknown))}.")
        target = item.get("target_entry_id")
        action = item.get("action")
        if not isinstance(target, int) or isinstance(target, bool) or target < 1:
            raise ValueError(f"edits[{index}].target_entry_id must be a positive integer.")
        if action not in EDIT_ACTIONS:
            raise ValueError(f"edits[{index}].action must be 'omit' or 'replace'.")
        raw_messages = item.get("messages", [])
        if action == EDIT_ACTION_OMIT:
            if raw_messages:
                raise ValueError(f"edits[{index}] cannot carry messages for omit.")
            parsed.append(ContextEdit(target_entry_id=target, action="omit"))
            continue
        if not isinstance(raw_messages, list):
            raise ValueError(f"edits[{index}].messages must be an array.")
        messages: list[dict[str, Any]] = []
        for message in raw_messages:
            if not isinstance(message, dict) or not isinstance(message.get("role"), str):
                raise ValueError(f"edits[{index}].messages must contain role-bearing objects.")
            messages.append(dict(message))
        parsed.append(
            ContextEdit(
                target_entry_id=target,
                action="replace",
                messages=tuple(messages),
            )
        )
    return tuple(parsed)
