"""The main agent's own compaction turn: request, handoff rules, fallback.

When the estimated context passes the trigger (``compaction_trigger_percent``
of the compaction threshold), the system appends one ``pi.compaction-request``
entry shaped like a user message: a plain, second-person ask in the same
element-wrapped shape as the other system-authored messages, so the turn reads
as part of the conversation. Stored requests replay exactly as stored; only
new requests use the current wording (``SELF_COMPACTION_PROMPT_VERSION``).
The main agent answers it with its own model and may use its tools for a
bounded number of steps (save its own memory, write a notes file, search the
conversation history). Its final text reply, an ordinary assistant reply, is the
handoff note, stored exactly like a model-written summary: a display summary
in the ``pi.compaction`` boundary and, when longer than the display target, the
full summary in linked ``pi.full-summary`` parts (``summary_parts_domain``).

If no usable handoff arrives the request is repeated once. If that fails too,
the boundary carries the previous summary and the most recent turns, built by
code without any model call, and records ``fallback`` with a reason. Every
entry of the turn carries one ``data.compaction_run_id`` so the UI can show the
whole turn as one card. Everything here is pure.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.module.agent.domain.agent_domain import (
    ERROR_FINISH_REASONS,
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_COMPACTION_REQUEST,
    KIND_NOTICE,
    KIND_TOOL_RESULT,
    KIND_USER,
    MIN_COMPACTION_DISPLAY_SUMMARY_CHARS,
    EntryDraft,
    TranscriptEntry,
    full_summary_max_chars,
)
from app.module.agent.domain.compaction_domain import (
    CJK_CHARS_PER_ESTIMATED_TOKEN,
    recent_turn_lines,
)
from app.module.agent.domain.compaction_summary_domain import (
    FALLBACK_CONTENT_FILTER,
    FALLBACK_EMPTY,
    FALLBACK_OUTPUT_LIMIT,
    FALLBACK_PROVIDER_ERROR,
    FALLBACK_QUOTA,
    FALLBACK_REFUSAL,
    FALLBACK_STOPPED,
    FALLBACK_TIMEOUT,
    FALLBACK_TOO_LONG,
    previous_summary_text,
)
from app.module.agent.domain.xml_domain import attributes, clip, xml_text

# Recorded in ``data.prompt_version`` of a compaction request and
# ``data.summary_prompt_version`` of an agent-written compaction. v2 phrases
# the request as an ordinary conversational turn with the same instructions;
# stored v1 requests replay exactly as stored.
SELF_COMPACTION_PROMPT_VERSION = "self-compaction-v2"
# Every entry of one compaction turn carries this key with the same value.
COMPACTION_RUN_KEY = "compaction_run_id"
# ``data.compaction_status`` of the boundary that ends a compaction turn.
COMPACTION_STATUS_AGENT = "agent_summary"
COMPACTION_STATUS_FALLBACK = "fallback"
# ``compaction_end.status`` of a turn the person stopped: no boundary, nothing
# changed.
COMPACTION_STATUS_STOPPED = "stopped"
# ``compaction_end.status`` of a turn an unexpected error ended before its
# boundary.
COMPACTION_STATUS_ENDED = "ended"
# ``data`` key of a copy a compaction carried past its boundary (the person's
# waiting message, the page they are viewing), naming the original entry.
CARRIED_FROM_KEY = "carried_from_entry_id"
# The reasons a compaction turn can end without a handoff note.
SELF_COMPACTION_FALLBACK_REASONS = (
    FALLBACK_TIMEOUT,
    FALLBACK_PROVIDER_ERROR,
    FALLBACK_EMPTY,
    FALLBACK_STOPPED,
    FALLBACK_QUOTA,
    FALLBACK_TOO_LONG,
    FALLBACK_OUTPUT_LIMIT,
    FALLBACK_CONTENT_FILTER,
    FALLBACK_REFUSAL,
)
# Output tokens a compaction step keeps for reasoning beyond the note itself.
COMPACTION_REASONING_HEADROOM_TOKENS = 8_192
# The share of the trigger a display summary may take on a small context.
DISPLAY_SHARE_OF_TRIGGER = 0.25
# The share of the trigger that must be new since the newest boundary before
# another compaction starts.
MIN_NEW_CONTEXT_SHARE = 0.25
# Tool steps one attempt may take before it is offered no tools and must write
# the note. Each step can add up to one tool result per call, so the cap bounds
# how far the turn can grow past the trigger.
SELF_COMPACTION_MAX_TOOL_STEPS = 4
# Attempts before the no-model fallback: the request, then one retry.
SELF_COMPACTION_MAX_ATTEMPTS = 2
# The whole turn (both attempts) must finish by then, checked between steps.
SELF_COMPACTION_TIMEOUT_SECONDS = 300.0
# A shorter limit for a manual compaction answered as one JSON response (a
# client without the event stream), which must finish inside a reverse
# proxy's limit (Cloudflare: 100 s). The streamed run keeps the full limit.
MANUAL_COMPACTION_TIMEOUT_SECONDS = 80.0
# A reply shorter than this (after stripping) is not a usable handoff note.
MIN_HANDOFF_CHARS = 20
# The tools whose successful results the card counts.
MEMORY_TOOL = "save_memory"
NOTE_TOOL = "text_edit"

_REQUEST_TEXT = (
    "Before we go on: {opening}, so please pause here and write yourself a "
    "handoff note. (This message comes from the system, not from the person.) "
    "Once the note is written, everything before this point leaves your "
    "context, and you carry on with only your note, a log of the person's "
    "requests, and their latest request verbatim (the system copies both). "
    "Anything you leave out is forgotten: a forgotten result has to be redone, "
    "and a forgotten source can no longer be cited or reopened.\n"
    "\n"
    "{pending}"
    "You may first use your tools for at most {tool_steps} steps to keep what "
    "matters beyond the note. Two uses are best: save a durable "
    'fact or result to your own memory (save_memory with subject "agent"), and '
    "look up exact entry ids in the conversation history (history_message) so "
    "the note can point to them. Update a file (text_edit) only when the work "
    "already lives in the person's files, such as a document you are writing "
    "for them; never create a new file in the archive just for this handoff. "
    "Don't start new work on the person's task, and don't save to the person's "
    "own memories. Then reply with the handoff note as plain text, without tool "
    "calls: that reply is the note.\n"
    "\n"
    "In the note you can point to where details live instead of copying them: "
    "one of your own memories by its id, a message of this conversation as "
    "[history:<entry_id>] (history_message reopens any earlier message by its "
    "entry number, including the parts of an earlier full summary), or a file "
    "of the person's that you have been updating, by its path.\n"
    "\n"
    "Please write exactly these six sections, in this order, each starting with "
    "its heading line written exactly as shown (in English, whatever language "
    'the rest is in). Under a heading with nothing to record, write "- none".\n'
    "\n"
    "## Goal and completion criteria\n"
    "Each task the person is still pursuing, one bullet per task, newest last: "
    "what is wanted, the definition of done (every explicit criterion: required "
    "items, scope, format, length, language, deadline, who it is for), criteria "
    "the person added or changed in later turns, and the status (done, in "
    "progress, blocked, not started). Mark a finished task done; do not drop it "
    "while the person may still refer to it.\n"
    "\n"
    "## Decisions and constraints\n"
    "Choices made and why, the person's preferences and corrections, and limits "
    "that must keep holding (what to avoid, what was approved or refused).\n"
    "\n"
    "## Progress and results\n"
    "Every intermediate result the remaining work can use, in the densest "
    "complete form: findings and answers with exact numbers, dates, names, units, "
    "and short quotes whose wording matters. End every result with its data "
    "sources in the exact citation labels the tools gave: [file:12#3] for a file "
    "chunk, [memory:7], [summary:4], [history:88] for a conversation message, "
    "[web:w3] for a web page. A result read from a message of this conversation "
    "cites that message as [history:<entry_id>]. A result from a tool that gave "
    "no label names the tool, its key argument, and the entry, for example "
    "(read_timeline year=2019, entry 412), so the call can be repeated. Never "
    "invent, merge, or renumber an id; copy each label character for character, "
    "and keep a source even when the result itself is short.\n"
    "\n"
    "## Dead ends\n"
    "What was tried and failed, returned nothing, or was ruled out, with the "
    "query or argument used and why, so it is not tried again.\n"
    "\n"
    "## Open questions\n"
    "Unresolved conflicts between sources, missing information, and questions "
    "waiting for the person.\n"
    "\n"
    "## Next steps\n"
    "The concrete remaining actions toward the completion criteria, in order, "
    "each naming the tool, query, or source to use next. If every task is done, "
    "say what the person was last offered or asked.\n"
    "\n"
    "As you write: carry over everything in the earlier compaction summary at "
    "the start of this context, if there is one, into the matching section "
    "unless a newer result supersedes it; then keep the newer one, and keep the "
    "sources of what you carry over. Don't copy the person's requests word for "
    "word (they are carried separately), but do state the goal and completion "
    "criteria they set. Don't add advice, greetings, or anything the "
    "conversation does not support. Prefer terse notes over prose. Write in the "
    "language the person mostly writes in; keep ids, names, numbers, and quotes "
    "exactly as they appear. Output only the handoff note.\n"
    "\n"
    "On length: you will see a display version of about {display_chars} "
    "characters. Do your best to fit everything within {display_chars} "
    "characters, with Goal and completion criteria, Decisions and constraints, "
    "Open questions, and Next steps complete. Use as much of that target as the "
    "material allows: more recorded results with sources are better. If the "
    "results do not fit, keep writing them: nothing is cut, but anything beyond "
    "the target is kept only in the full summary, which you must open on "
    "purpose. The display version keeps the four sections above whole and only "
    "the first bullets of Progress and results and of Dead ends that fit, so put "
    "the most important results first within the target. Never write more than "
    "{max_chars} characters: the whole note must fit in one reply of "
    "{max_tokens} tokens, and a note cut off at that limit is lost."
)
# Why the note is asked for now: the first clause of the request. A reason
# without its own wording (the threshold) says the context is nearly full.
_OPENINGS = {
    "manual": "the person asked to compact the conversation now",
    "output_limit": (
        "your last step ran out of output room, so the conversation has to be "
        "compacted now (details below)"
    ),
    "provider_context_overflow": (
        "your last step did not fit the model's context, so the conversation "
        "has to be compacted now (details below)"
    ),
}
_DEFAULT_OPENING = "this conversation has nearly filled your context"
_PENDING_TURN = (
    "Please don't answer the person's latest message yet. After the handoff it "
    "follows your note again, whole and unchanged with everything attached to "
    "it, and you will answer it then.\n"
    "\n"
)
_THINKING_TEXT = (
    "Your previous step was cut off: it spent its whole output budget on "
    "reasoning and wrote no answer and no tool call. Its unfinished thinking is "
    "below{trimmed}. It is your own work, not the person's words. Distill it "
    "into the note: conclusions reached, facts found with their sources, the "
    "plan, and the next concrete step, so the step can continue without "
    "thinking it all through again."
)
_RETRY_TEXT = (
    "Your previous reply was not a usable handoff note ({reason}). Please reply "
    "now with the handoff note itself, as plain text without tool calls, in "
    "the six sections described above."
)
_RETRY_REASONS = {
    FALLBACK_EMPTY: "it was empty or too short",
    FALLBACK_OUTPUT_LIMIT: "it was cut off at the output limit; write it shorter",
    FALLBACK_CONTENT_FILTER: "a content filter withheld it",
    FALLBACK_REFUSAL: "it was a refusal",
    FALLBACK_PROVIDER_ERROR: "the model call failed",
    FALLBACK_TIMEOUT: "it took too long",
    FALLBACK_TOO_LONG: "the request was too long",
    FALLBACK_QUOTA: "the allowance was used up",
    FALLBACK_STOPPED: "it was stopped",
}
_FALLBACK_HEAD = (
    "[Handoff note unavailable ({reason}). The system kept the previous summary "
    "and the most recent turns without a model. Earlier messages can be reopened "
    "with history_message by their entry number.]"
)


def render_compaction_request(
    *,
    display_chars: int,
    max_chars: int,
    max_tokens: int,
    tool_steps: int = SELF_COMPACTION_MAX_TOOL_STEPS,
    pending_user_turn: bool,
    reason: str = "auto_context_threshold",
    attempt: int = 1,
    unfinished_reasoning: str | None = None,
    provider_notice: str | None = None,
) -> str:
    """Return the provider text of one compaction request (strict XML).

    The request reads as one ordinary turn of the conversation in the same
    shape as every other system-authored user message (one element with a
    plain second-person body), and its first sentence says why the note is
    asked for now (``reason``: the threshold, a manual compaction, or a step
    that did not fit).
    ``pending_user_turn`` says that the person's latest message has not been
    answered yet; the agent is told to leave it for after the handoff.
    ``max_tokens`` is the output budget of the reply that holds the note.
    ``unfinished_reasoning`` (already trimmed to its latest part) is the
    agent's cut-off thinking from the last step, appended as a labelled
    ``<unfinished_thinking>`` block for the note to distill.
    ``provider_notice`` (a ``<provider_error>`` element) is the provider
    error that made the context not fit; the agent reads it as it is.
    """
    body = (
        _REQUEST_TEXT.replace("{opening}", _OPENINGS.get(reason, _DEFAULT_OPENING))
        .replace("{pending}", _PENDING_TURN if pending_user_turn else "")
        .replace("{tool_steps}", str(tool_steps))
        .replace("{display_chars}", str(display_chars))
        .replace("{max_chars}", str(max_chars))
        .replace("{max_tokens}", str(max_tokens))
    )
    values = {
        "attempt": attempt,
        "display_summary_target_chars": display_chars,
        "full_summary_max_chars": max_chars,
        "output_tokens_max": max_tokens,
        "tool_steps_max": tool_steps,
    }
    thinking = ""
    if unfinished_reasoning:
        trimmed = unfinished_reasoning.startswith(_TRIMMED_PREFIX)
        intro = _THINKING_TEXT.replace(
            "{trimmed}", " (only its latest part; the start was trimmed)" if trimmed else ""
        )
        thinking = (
            f"\n\n{xml_text(intro)}\n<unfinished_thinking"
            f"{attributes({'chars': len(unfinished_reasoning), 'trimmed': trimmed})}>"
            f"{xml_text(unfinished_reasoning)}</unfinished_thinking>"
        )
    error = f"\n\n{provider_notice}" if provider_notice else ""
    return (
        f"<compaction_request{attributes(values)}>{xml_text(body)}{error}{thinking}"
        "</compaction_request>"
    )


_TRIMMED_PREFIX = "[… "


def latest_part(text: str, max_chars: int) -> str:
    """Return the latest ``max_chars`` of ``text``, marking what was trimmed."""
    if len(text) <= max_chars:
        return text
    kept = text[-max(1, max_chars) :]
    return f"{_TRIMMED_PREFIX}{len(text) - len(kept)} earlier characters trimmed …]\n{kept}"


def render_compaction_retry(reason: str) -> str:
    """Return the provider text of the one repeated request."""
    label = _RETRY_REASONS.get(reason, _RETRY_REASONS[FALLBACK_EMPTY])
    body = _RETRY_TEXT.replace("{reason}", label)
    return f"<compaction_request{attributes({'attempt': 2})}>{xml_text(body)}</compaction_request>"


def is_usable_handoff(text: str) -> bool:
    """Return whether a final reply can serve as the handoff note."""
    return len("".join(text.split())) >= MIN_HANDOFF_CHARS


def handoff_failure(finish_reason: str | None, text: str) -> str | None:
    """Return why a final reply is not a usable note, or ``None`` if it is.

    Text is not enough: a reply cut off at the output cap, withheld by a
    content filter, refused, or ended by an error finish is incomplete even
    when it carries text.
    """
    finish = (finish_reason or "").lower()
    if finish == "length":
        return FALLBACK_OUTPUT_LIMIT
    if finish == "content_filter":
        return FALLBACK_CONTENT_FILTER
    if finish == "refusal":
        return FALLBACK_REFUSAL
    if finish in ERROR_FINISH_REASONS:
        return FALLBACK_PROVIDER_ERROR
    if not is_usable_handoff(text):
        return FALLBACK_EMPTY
    return None


@dataclass(frozen=True)
class CompactionNoteBudget:
    """How long the handoff note may be, and the output budget it must fit.

    ``max_tokens`` is the output budget stated in the request; the call
    itself always keeps the endpoint's own cap.
    """

    display_chars: int
    max_chars: int
    max_tokens: int


def compaction_note_budget(
    display_chars: int,
    *,
    chars_per_token: float,
    endpoint_cap: int,
    catalog_cap: int | None,
) -> CompactionNoteBudget:
    """Fit the note to the output the endpoint really allows.

    The output budget is the endpoint's configured cap, or, for an endpoint
    without one (``0``), the model catalog's limit when the model is known.
    The call's cap is never raised past either, because a provider rejects a
    cap above its limit (and an OpenAI-compatible client would then drop the
    cap for the rest of the run). Instead the note shrinks: after room for
    reasoning (a quarter of the budget, at most
    ``COMPACTION_REASONING_HEADROOM_TOKENS``), the full summary may take what
    is left at the denser of the model's ratio and the CJK ratio, and the
    display target never exceeds it.
    """
    ratio = max(0.5, min(chars_per_token, CJK_CHARS_PER_ESTIMATED_TOKEN))
    max_chars = full_summary_max_chars(display_chars)
    available = endpoint_cap if endpoint_cap > 0 else (catalog_cap or 0)
    if available <= 0:
        needed = math.ceil(max_chars / ratio) + COMPACTION_REASONING_HEADROOM_TOKENS
        return CompactionNoteBudget(display_chars, max_chars, needed)
    headroom = min(COMPACTION_REASONING_HEADROOM_TOKENS, available // 4)
    fits = int((available - headroom) * ratio)
    max_chars = max(MIN_HANDOFF_CHARS * 10, min(max_chars, fits))
    return CompactionNoteBudget(
        display_chars=min(display_chars, max_chars),
        max_chars=max_chars,
        max_tokens=available,
    )


def effective_display_chars(
    configured: int,
    *,
    trigger_tokens: int,
    chars_per_token: float,
) -> int:
    """Return the display-summary target, scaled down to a small trigger.

    The display summary is replayed after every boundary. On a context whose
    trigger is small it may take at most ``DISPLAY_SHARE_OF_TRIGGER`` of the
    trigger, so the compacted context lands well below the next trigger.
    """
    fitted = int(trigger_tokens * DISPLAY_SHARE_OF_TRIGGER * max(chars_per_token, 1.0))
    return max(MIN_COMPACTION_DISPLAY_SUMMARY_CHARS, min(configured, fitted))


def min_new_context_tokens(trigger_tokens: int) -> int:
    """Return how much new context must follow a boundary before the next one.

    A compaction must fold at least this much, so a boundary whose own size
    is already near the trigger cannot start one compaction after another.
    """
    return max(1, int(trigger_tokens * MIN_NEW_CONTEXT_SHARE))


def without_stale_compaction_turns(
    entries: Sequence[TranscriptEntry],
    active_run_key: str | None,
) -> list[TranscriptEntry]:
    """Drop the entries of every compaction turn but the one now running.

    A finished turn lies before its boundary and is out of the context anyway;
    a stopped or failed turn wrote no boundary, so its request and replies
    would otherwise be replayed to the next run. Stored rows never change.
    """
    return [
        entry
        for entry in entries
        if not is_compaction_turn_entry(entry) or _run_key(entry) == active_run_key
    ]


def _run_key(entry: TranscriptEntry) -> str | None:
    data = entry.data if isinstance(entry.data, Mapping) else {}
    value = data.get(COMPACTION_RUN_KEY)
    return value if isinstance(value, str) and value else None


def is_carried_copy(entry: TranscriptEntry) -> bool:
    """Return whether an entry is a copy a compaction carried past its boundary."""
    data = entry.data if isinstance(entry.data, Mapping) else {}
    return isinstance(data.get(CARRIED_FROM_KEY), int)


def carried_user_draft(entry: TranscriptEntry) -> EntryDraft:
    """Copy the person's waiting message past a boundary, whole and unchanged.

    The copy keeps every message and every data key (time context, companion
    handoff and context, story moment, chat images), so the provider sees the
    same message, and names its original in ``carried_from_entry_id``. A copy
    of a copy names the first original.
    """
    data = dict(entry.data) if isinstance(entry.data, Mapping) else {}
    original = data.get(CARRIED_FROM_KEY)
    data[CARRIED_FROM_KEY] = original if isinstance(original, int) else entry.id
    return EntryDraft(
        kind=KIND_USER,
        messages=[dict(message) for message in entry.messages],
        data=data,
    )


def carried_turn_drafts(
    entries: Sequence[TranscriptEntry],
    pending_entry_id: int,
) -> list[EntryDraft]:
    """Copy the running turn's steps and tool results past a boundary.

    Used by the safety-net compaction after a provider rejected the context as
    too long: every assistant step and tool result after the person's waiting
    message (``pending_entry_id``) follows the boundary in order, so nothing
    the turn already did is lost, and so does the permanent record of each
    provider failure. Compaction-turn entries, failed replies, and other
    notices are not copied. A copy keeps its messages (and so its
    tool-call ids) and its data without the usage, which the original already
    counted, and names its original in ``carried_from_entry_id``.
    """
    drafts: list[EntryDraft] = []
    for entry in sorted(entries, key=lambda item: item.id):
        if entry.id <= pending_entry_id or is_compaction_turn_entry(entry):
            continue
        if entry.kind == KIND_NOTICE:
            # The permanent record of a provider failure stays in context.
            notice = entry.data if isinstance(entry.data, Mapping) else {}
            if notice.get("reason") != "provider_failure" or not entry.messages:
                continue
        elif entry.kind not in {KIND_ASSISTANT, KIND_TOOL_RESULT}:
            continue
        data = dict(entry.data) if isinstance(entry.data, Mapping) else {}
        finish = str(data.get("finish_reason") or "").lower()
        if entry.kind == KIND_ASSISTANT and (finish in ERROR_FINISH_REASONS or data.get("error")):
            continue
        data.pop("usage", None)
        original = data.get(CARRIED_FROM_KEY)
        data[CARRIED_FROM_KEY] = original if isinstance(original, int) else entry.id
        drafts.append(
            EntryDraft(
                kind=entry.kind,
                messages=[dict(message) for message in entry.messages],
                data=data,
            )
        )
    return drafts


def is_compaction_turn_entry(entry: TranscriptEntry) -> bool:
    """Return whether an entry belongs to a compaction turn (not the boundary)."""
    if entry.kind == KIND_COMPACTION_REQUEST:
        return True
    if entry.kind == KIND_COMPACTION:
        return False
    data = entry.data if isinstance(entry.data, Mapping) else {}
    return bool(data.get(COMPACTION_RUN_KEY))


def fallback_summary(
    entries: Sequence[TranscriptEntry],
    *,
    reason: str,
    previous_chars: int,
    recent_chars: int,
    unfinished_reasoning: str | None = None,
) -> str:
    """Return the no-model summary: the previous summary and the recent turns.

    ``entries`` is the active context being compacted; the newest earlier
    compaction contributes its summary (clipped to ``previous_chars``), and the
    entries after it, without the compaction turn itself, contribute bounded
    lines (``recent_chars``).
    """
    previous: TranscriptEntry | None = None
    for entry in entries:
        if entry.kind == KIND_COMPACTION and (previous is None or entry.id > previous.id):
            previous = entry
    start = previous.id if previous is not None else 0
    recent = [
        entry for entry in entries if entry.id > start and not is_compaction_turn_entry(entry)
    ]
    previous_text = (
        clip(previous_summary_text(previous).strip(), previous_chars) if previous else ""
    )
    lines = recent_turn_lines(recent, recent_chars)
    parts = [
        _FALLBACK_HEAD.replace("{reason}", reason),
        "## Previous summary",
        previous_text or "- none",
        "## Most recent turns",
        lines or "- none",
    ]
    if unfinished_reasoning:
        # The cut-off thinking of the last step, quoted (latest part).
        parts.extend(
            [
                "## Unfinished thinking of the last step (cut off at the output limit)",
                latest_part(unfinished_reasoning, previous_chars),
            ]
        )
    return "\n".join(parts)


def compaction_turn_counts(entries: Sequence[TranscriptEntry], run_key: str) -> dict[str, int]:
    """Count the steps, tool calls, saved memories, and notes of one turn."""
    steps = 0
    calls = 0
    memories = 0
    notes = 0
    for entry in entries:
        data: Mapping[str, Any] = entry.data if isinstance(entry.data, Mapping) else {}
        if data.get(COMPACTION_RUN_KEY) != run_key:
            continue
        if entry.kind == KIND_ASSISTANT:
            steps += 1
        elif entry.kind == KIND_TOOL_RESULT:
            calls += 1
            if data.get("status") != "ok":
                continue
            if data.get("tool") == MEMORY_TOOL:
                memories += 1
            elif data.get("tool") == NOTE_TOOL:
                notes += 1
    return {
        "compaction_steps": steps,
        "compaction_tool_calls": calls,
        "compaction_memories_saved": memories,
        "compaction_notes_written": notes,
    }


__all__ = [
    "CARRIED_FROM_KEY",
    "COMPACTION_REASONING_HEADROOM_TOKENS",
    "COMPACTION_RUN_KEY",
    "COMPACTION_STATUS_AGENT",
    "COMPACTION_STATUS_ENDED",
    "COMPACTION_STATUS_FALLBACK",
    "COMPACTION_STATUS_STOPPED",
    "MANUAL_COMPACTION_TIMEOUT_SECONDS",
    "SELF_COMPACTION_FALLBACK_REASONS",
    "SELF_COMPACTION_MAX_ATTEMPTS",
    "SELF_COMPACTION_MAX_TOOL_STEPS",
    "SELF_COMPACTION_PROMPT_VERSION",
    "SELF_COMPACTION_TIMEOUT_SECONDS",
    "CompactionNoteBudget",
    "carried_turn_drafts",
    "carried_user_draft",
    "compaction_note_budget",
    "compaction_turn_counts",
    "effective_display_chars",
    "fallback_summary",
    "handoff_failure",
    "is_carried_copy",
    "is_compaction_turn_entry",
    "is_usable_handoff",
    "latest_part",
    "min_new_context_tokens",
    "render_compaction_request",
    "render_compaction_retry",
    "without_stale_compaction_turns",
]
