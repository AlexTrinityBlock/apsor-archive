"""The main agent's own compaction turn: request, handoff rules, fallback.

When the estimated context passes the trigger (``compaction_trigger_percent``
of the compaction threshold), the system appends one ``pi.compaction-request``
entry shaped like a user message. The main agent answers it with its own model
and may use its tools for a bounded number of steps (save its own memory, write
a notes file, search the conversation history). Its final text reply is the
handoff note, stored exactly like a model-written summary: a display summary
in the ``pi.compaction`` boundary and, when longer than the display target, the
full summary in linked ``pi.full-summary`` parts (``summary_parts_domain``).

If no usable handoff arrives the request is repeated once. If that fails too,
the boundary carries the previous summary and the most recent turns, built by
code without any model call, and records ``fallback`` with a reason. Every
entry of the turn carries one ``data.compaction_run_id`` so the UI can show the
whole turn as one card. Everything here is pure.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_COMPACTION_REQUEST,
    KIND_TOOL_RESULT,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import recent_turn_lines
from app.module.agent.domain.compaction_summary_domain import (
    FALLBACK_EMPTY,
    FALLBACK_PROVIDER_ERROR,
    FALLBACK_QUOTA,
    FALLBACK_STOPPED,
    FALLBACK_TIMEOUT,
    FALLBACK_TOO_LONG,
    previous_summary_text,
)
from app.module.agent.domain.xml_domain import attributes, clip, xml_text

# Recorded in ``data.summary_prompt_version`` of an agent-written compaction.
SELF_COMPACTION_PROMPT_VERSION = "self-compaction-v1"
# Every entry of one compaction turn carries this key with the same value.
COMPACTION_RUN_KEY = "compaction_run_id"
# ``data.compaction_status`` of the boundary that ends a compaction turn.
COMPACTION_STATUS_AGENT = "agent_summary"
COMPACTION_STATUS_FALLBACK = "fallback"
# The reasons a compaction turn can end without a handoff note.
SELF_COMPACTION_FALLBACK_REASONS = (
    FALLBACK_TIMEOUT,
    FALLBACK_PROVIDER_ERROR,
    FALLBACK_EMPTY,
    FALLBACK_STOPPED,
    FALLBACK_QUOTA,
    FALLBACK_TOO_LONG,
)
# Tool steps one attempt may take before it is offered no tools and must write
# the note. Each step can add up to one tool result per call, so the cap bounds
# how far the turn can grow past the trigger.
SELF_COMPACTION_MAX_TOOL_STEPS = 4
# Attempts before the no-model fallback: the request, then one retry.
SELF_COMPACTION_MAX_ATTEMPTS = 2
# The whole turn (both attempts) must finish by then, checked between steps.
SELF_COMPACTION_TIMEOUT_SECONDS = 300.0
# A shorter limit for the manual compaction request, which answers one JSON
# request and must finish inside a reverse proxy's limit (Cloudflare: 100 s).
MANUAL_COMPACTION_TIMEOUT_SECONDS = 80.0
# A reply shorter than this (after stripping) is not a usable handoff note.
MIN_HANDOFF_CHARS = 20
# The tools whose successful results the card counts.
MEMORY_TOOL = "save_memory"
NOTE_TOOL = "text_edit"

_REQUEST_TEXT = (
    "The conversation context is nearly full. This message is from the system, "
    "not from the person. Before the conversation continues, write yourself a "
    "handoff note. After it, everything before this point leaves your context: "
    "you will see only your handoff note, a log of the person's requests, and "
    "their latest request verbatim (both copied by the system). Anything you "
    "leave out is forgotten; a forgotten result is redone and a forgotten "
    "source can no longer be cited or reopened.\n"
    "\n"
    "{pending}"
    "Before writing, you may use your tools for at most {tool_steps} steps to "
    "keep what matters beyond the note: save a durable fact to your own memory "
    '(save_memory with subject "agent"), write longer working notes to a text '
    "file (text_edit), or look up exact ids in the conversation history "
    "(history_message). Do not start new work on the person's task, and do not "
    "save to the person's archive. Then reply with the handoff note as plain "
    "text, without tool calls. That reply is the note.\n"
    "\n"
    "The note may point to where details live instead of copying them: a notes "
    "file by its path, one of your own memories by its id, or a message of this "
    "conversation as [history:<entry_id>] (any earlier message can be reopened "
    "with history_message by its entry number, including the parts of an "
    "earlier full summary).\n"
    "\n"
    "Write exactly these six sections, in this order, each starting with its "
    "heading line written exactly as shown (in English, whatever language the "
    'rest is in). Under a heading with nothing to record, write "- none".\n'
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
    "Rules: carry over everything in the earlier compaction summary at the start "
    "of this context into the matching section unless a newer result supersedes "
    "it; then keep the newer one, and keep the sources of what you carry over. "
    "Do not copy the person's requests word for word (they are carried "
    "separately), but do state the goal and completion criteria they set. Do "
    "not add advice, greetings, or anything the conversation does not support. "
    "Prefer terse notes over prose. Write in the language the person mostly "
    "writes in; keep ids, names, numbers, and quotes exactly as they appear. "
    "Output only the handoff note.\n"
    "\n"
    "Length: you will see a display version of about {display_chars} "
    "characters. Do your best to fit everything within {display_chars} "
    "characters, with Goal and completion criteria, Decisions and constraints, "
    "Open questions, and Next steps complete. Use as much of that target as the "
    "material allows: more recorded results with sources are better. If the "
    "results do not fit, keep writing them: nothing is cut, but anything beyond "
    "the target is kept only in the full summary, which you must open on "
    "purpose. The display version keeps the four sections above whole and only "
    "the first bullets of Progress and results and of Dead ends that fit, so put "
    "the most important results first within the target. Never write more than "
    "{max_chars} characters."
)
_PENDING_TURN = (
    "Do not answer the person's latest message now. It is carried over verbatim, "
    "and you will continue with it right after this handoff.\n"
    "\n"
)
_RETRY_TEXT = (
    "Your previous reply was not a usable handoff note ({reason}). Reply now with "
    "the handoff note itself, as plain text without tool calls, in the six "
    "sections described above."
)
_RETRY_REASONS = {
    FALLBACK_EMPTY: "it was empty or too short",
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
    tool_steps: int = SELF_COMPACTION_MAX_TOOL_STEPS,
    pending_user_turn: bool,
    attempt: int = 1,
) -> str:
    """Return the provider text of one compaction request (strict XML).

    ``pending_user_turn`` says that the person's latest message has not been
    answered yet; the agent is told to leave it for after the handoff.
    """
    body = (
        _REQUEST_TEXT.replace("{pending}", _PENDING_TURN if pending_user_turn else "")
        .replace("{tool_steps}", str(tool_steps))
        .replace("{display_chars}", str(display_chars))
        .replace("{max_chars}", str(max_chars))
    )
    values = {
        "attempt": attempt,
        "display_summary_target_chars": display_chars,
        "full_summary_max_chars": max_chars,
        "tool_steps_max": tool_steps,
    }
    return f"<compaction_request{attributes(values)}>{xml_text(body)}</compaction_request>"


def render_compaction_retry(reason: str) -> str:
    """Return the provider text of the one repeated request."""
    label = _RETRY_REASONS.get(reason, _RETRY_REASONS[FALLBACK_EMPTY])
    body = _RETRY_TEXT.replace("{reason}", label)
    return f"<compaction_request{attributes({'attempt': 2})}>{xml_text(body)}</compaction_request>"


def is_usable_handoff(text: str) -> bool:
    """Return whether a final reply can serve as the handoff note."""
    return len("".join(text.split())) >= MIN_HANDOFF_CHARS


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
    return "\n".join(
        [
            _FALLBACK_HEAD.replace("{reason}", reason),
            "## Previous summary",
            previous_text or "- none",
            "## Most recent turns",
            lines or "- none",
        ]
    )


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
    "COMPACTION_RUN_KEY",
    "COMPACTION_STATUS_AGENT",
    "COMPACTION_STATUS_FALLBACK",
    "MANUAL_COMPACTION_TIMEOUT_SECONDS",
    "SELF_COMPACTION_FALLBACK_REASONS",
    "SELF_COMPACTION_MAX_ATTEMPTS",
    "SELF_COMPACTION_MAX_TOOL_STEPS",
    "SELF_COMPACTION_PROMPT_VERSION",
    "SELF_COMPACTION_TIMEOUT_SECONDS",
    "compaction_turn_counts",
    "fallback_summary",
    "is_compaction_turn_entry",
    "is_usable_handoff",
    "render_compaction_request",
    "render_compaction_retry",
]
