"""Provider-only agent status feedback for every agent model step.

The frozen ``pi.system`` entry carries the conversation prompt and tool snapshot.
Only a few runtime limits change per step, and a recoverable retry may add a
notice. Both are rendered into one trailing system message instead of rewriting
the frozen prefix. The block is always the final provider message, is never
persisted, and never returned to the UI, so the frozen prefix and its
prompt-cache lineage stay byte-identical.

Only limits the model can act on belong here. Every attribute name is long and
fully explicit: the subject, what it measures, and its unit (``_chars`` or
``_tokens``), so a conversation frozen before the names were explained can still
read them. Conversations created from ``archive-agent-v24`` on also carry one
frozen "The <agent_status> block" section (:func:`agent_status_guide`) that
explains each attribute once, so the per-request block itself stays short.
Tool-argument limits (for example the calculate expression cap) live in each
tool's own description and JSON schema, not here. Attributes render in sorted
key order, so identical inputs produce byte-identical output.

The five optional context-budget values are the only mutable telemetry allowed:
they tell the model how much of the effective input budget this exact request
uses, how much remains, and how far away auto-compaction is. Identifiers,
content, paths, and usage counters stay out. The one tool-name exception is
``unavailable_tool_names``: the frozen prompt may describe web tools this
account cannot use right now, and the attribute tells the model they were
withheld.

The block is strict XML: one ``<agent_status>`` root, escaped attribute values
and text, and only element children.

A conversation whose current speaker is a librarian also carries one
``<relationship>`` child: who she is (``of``), the local date they first met,
the calendar days since then in the person's own timezone, and how many
conversations they have had. These numbers change every day, so they are never
frozen into an appended block; they are recomputed for every request here.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo

from app.module.agent.domain.xml_domain import attributes, xml_text

TOOL_RESULT_TEXT_MAX_CHARS = "tool_result_text_max_chars"
USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS = "user_viewed_app_page_text_max_chars"
REPLY_OUTPUT_MAX_TOKENS = "reply_output_max_tokens"
CONTEXT_WINDOW_USED_ESTIMATED_TOKENS = "context_window_used_estimated_tokens"
CONTEXT_WINDOW_LIMIT_TOKENS = "context_window_limit_tokens"
CONTEXT_WINDOW_REMAINING_TOKENS = "context_window_remaining_tokens"
AUTO_COMPACTION_THRESHOLD_TOKENS = "auto_compaction_threshold_tokens"
TOKENS_UNTIL_AUTO_COMPACTION = "tokens_until_auto_compaction"
UNAVAILABLE_TOOL_NAMES = "unavailable_tool_names"

# One plain explanation per attribute, in reading order: what it measures, its
# unit, and what to do when near or over it. Rendered once into the frozen
# system prompt of new conversations, never into the per-request block.
ATTRIBUTE_DESCRIPTIONS: tuple[tuple[str, str], ...] = (
    (
        TOOL_RESULT_TEXT_MAX_CHARS,
        "The most characters any one tool result can contain. A longer result is "
        "cut and ends with a <truncated /> element; ask for a smaller window "
        "(fewer chunks, a narrower date range, the next page) to read the rest.",
    ),
    (
        USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS,
        "The most characters kept from a <page_context> snapshot, the plain text of "
        "the Apsor Archive page the user is looking at (a library file, a memory, "
        "the timeline, settings, and so on). When the snapshot says "
        'truncated="true", read the underlying file or memory with read_file or '
        "read_memory for the rest.",
    ),
    (
        REPLY_OUTPUT_MAX_TOKENS,
        "The most tokens your next reply can use, visible text and tool-call "
        "arguments together. Keep long outputs, such as chart data, well below it.",
    ),
    (
        CONTEXT_WINDOW_USED_ESTIMATED_TOKENS,
        "A conservative estimate, in tokens, of this whole request: system prompt, "
        "tools, the conversation so far, and this block.",
    ),
    (
        CONTEXT_WINDOW_LIMIT_TOKENS,
        "The most input tokens one request may use.",
    ),
    (
        CONTEXT_WINDOW_REMAINING_TOKENS,
        "context_window_limit_tokens minus context_window_used_estimated_tokens. "
        "When it is small, prefer short tool results and a concise answer.",
    ),
    (
        AUTO_COMPACTION_THRESHOLD_TOKENS,
        "When the request reaches this many tokens, older turns are replaced by a "
        "short summary automatically before the next step.",
    ),
    (
        TOKENS_UNTIL_AUTO_COMPACTION,
        "How many tokens are left before that summary happens. Near zero, finish "
        "the current step; details from early turns may soon be summarized.",
    ),
    (
        UNAVAILABLE_TOOL_NAMES,
        "Comma-separated tools that are switched off for this request even if the "
        "tool list describes them. Do not call them; say so if the user needs one.",
    ),
)
# The <relationship> child, explained once in the frozen guide.
RELATIONSHIP_DESCRIPTION = (
    "A <relationship> child appears when a librarian is speaking. of is her name; "
    "first_met_date is the person's local date of your first conversation "
    "(absent before you have finished one); days_known is how many calendar days "
    "have passed since then in the person's own timezone (0 on the day you met); "
    "conversation_count is how many conversations you have had together. They "
    "are recomputed for every request, so trust them over any count in an older "
    "message, and let them inform how much you share, never how you address the "
    "person."
)
AGENT_STATUS_SECTION_NAME = "agent_status_guide"
AGENT_STATUS_SECTION_TITLE = "The <agent_status> block"


@dataclass(frozen=True)
class RelationshipStatus:
    """The current librarian and the person, as of this request."""

    of: str
    conversation_count: int
    first_met_date: date | None = None
    days_known: int | None = None


def relationship_status(
    *,
    of: str,
    first_met_at: datetime | None,
    conversation_count: int,
    now: datetime,
    tz: tzinfo,
) -> RelationshipStatus:
    """Return the relationship as of ``now``, counting calendar days in ``tz``.

    Both instants become the person's local dates, so meeting yesterday evening
    is one day ago this morning (not zero whole 24-hour periods).
    """
    if first_met_at is None:
        return RelationshipStatus(of=of, conversation_count=max(0, conversation_count))
    met = first_met_at if first_met_at.tzinfo else first_met_at.replace(tzinfo=UTC)
    current = now if now.tzinfo else now.replace(tzinfo=UTC)
    met_date = met.astimezone(tz).date()
    days = max(0, (current.astimezone(tz).date() - met_date).days)
    return RelationshipStatus(
        of=of,
        conversation_count=max(0, conversation_count),
        first_met_date=met_date,
        days_known=days,
    )


def render_relationship(status: RelationshipStatus) -> str:
    """Render the self-closing ``<relationship>`` child (sorted attributes)."""
    values: dict[str, int | str] = {
        "of": status.of,
        "conversation_count": status.conversation_count,
    }
    if status.first_met_date is not None:
        values["first_met_date"] = status.first_met_date.isoformat()
    if status.days_known is not None:
        values["days_known"] = status.days_known
    return f"<relationship{attributes(values, sort_keys=True)} />"


@dataclass(frozen=True)
class AgentStatus:
    """The model-actionable limits and optional retry notice for one provider call."""

    tool_result_text_max_chars: int
    user_viewed_app_page_text_max_chars: int
    reply_output_max_tokens: int
    retry_notice: str | None = None
    # Estimated tokens of the complete ordered request including this block, the
    # effective input budget for the call, the tokens left before that budget,
    # the effective auto-compaction threshold, and the tokens left before it.
    context_window_used_estimated_tokens: int | None = None
    context_window_limit_tokens: int | None = None
    context_window_remaining_tokens: int | None = None
    auto_compaction_threshold_tokens: int | None = None
    tokens_until_auto_compaction: int | None = None
    # Catalog tools withheld from this request (sorted), e.g. web tools the
    # account has disabled or that have no configured provider.
    unavailable_tool_names: tuple[str, ...] = ()
    # The rule that the ``<reply speaker=...>`` wrapper on past replies is
    # metadata. Present on every request whose context replays such a wrapper,
    # so it never fades the way a one-time handoff note does.
    speaker_rule: str | None = None
    # The current librarian's relationship with the person, recomputed per
    # request (``None`` for the plain archive assistant).
    relationship: RelationshipStatus | None = None


def render_agent_status(status: AgentStatus) -> str:
    """Render the one trailing system message with the current runtime limits.

    Sorted, escaped attributes sit on the root; the optional children are the
    ``<retry_notice>``, ``<speaker_rule>``, and ``<relationship>``. Without
    children the root is self-closing.
    """
    values: dict[str, int | str] = {
        TOOL_RESULT_TEXT_MAX_CHARS: status.tool_result_text_max_chars,
        USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS: status.user_viewed_app_page_text_max_chars,
    }
    if status.reply_output_max_tokens:
        values[REPLY_OUTPUT_MAX_TOKENS] = status.reply_output_max_tokens
    for key, value in (
        (CONTEXT_WINDOW_USED_ESTIMATED_TOKENS, status.context_window_used_estimated_tokens),
        (CONTEXT_WINDOW_LIMIT_TOKENS, status.context_window_limit_tokens),
        (CONTEXT_WINDOW_REMAINING_TOKENS, status.context_window_remaining_tokens),
        (AUTO_COMPACTION_THRESHOLD_TOKENS, status.auto_compaction_threshold_tokens),
        (TOKENS_UNTIL_AUTO_COMPACTION, status.tokens_until_auto_compaction),
    ):
        if value is not None:
            values[key] = value
    if status.unavailable_tool_names:
        values[UNAVAILABLE_TOOL_NAMES] = ",".join(sorted(status.unavailable_tool_names))
    opening = f"<agent_status{attributes(values, sort_keys=True)}"
    children: list[str] = []
    if status.retry_notice:
        children.append(status.retry_notice)
    if status.speaker_rule:
        children.append(f"<speaker_rule>{xml_text(status.speaker_rule)}</speaker_rule>")
    if status.relationship is not None:
        children.append(render_relationship(status.relationship))
    if not children:
        return f"{opening} />"
    return "\n".join([f"{opening}>", *(f"  {child}" for child in children), "</agent_status>"])


def agent_status_guide() -> dict[str, str]:
    """Return the frozen system section that explains every status attribute once."""
    lines = [
        "The last system message of every request is an <agent_status> element. It is "
        "written by the system, not by the user, and describes only this request. "
        "Its attributes are:",
    ]
    lines.extend(f"- {name}: {description}" for name, description in ATTRIBUTE_DESCRIPTIONS)
    lines.append(
        "- A <retry_notice> child explains why the previous attempt was retried and "
        "what to do differently. A <speaker_rule> child explains the reply wrapper "
        "on past replies."
    )
    lines.append(f"- {RELATIONSHIP_DESCRIPTION}")
    return {
        "name": AGENT_STATUS_SECTION_NAME,
        "title": AGENT_STATUS_SECTION_TITLE,
        "content": "\n".join(lines),
    }


def render_output_limit_notice() -> str:
    """Notice for a completion truncated at the output-token cap."""
    return (
        '<retry_notice reason="output_limit">The previous reply reached '
        "reply_output_max_tokens and was cut off before any tool ran. Produce a "
        "smaller result now: for chart data use 50-100 points and keep the figure "
        "compact.</retry_notice>"
    )


def render_context_overflow_notice() -> str:
    """Notice for a request that exceeded the context window."""
    return (
        '<retry_notice reason="context_window">The previous request was larger than '
        "the provider's context window, so older turns were replaced by a summary. "
        "Continue from that summary; do not repeat work that was already completed."
        "</retry_notice>"
    )


def render_invalid_arguments_notice() -> str:
    """Notice for two consecutive rejected tool-argument calls."""
    return (
        '<retry_notice reason="tool_arguments">The previous tool calls had invalid '
        "arguments and were not executed; each tool result's error says which "
        "argument was wrong. Do not resend the same arguments. If a chart is still "
        "needed, call render_plot once with a complete figure object; otherwise "
        "answer the user in text without a chart."
        "</retry_notice>"
    )


__all__ = [
    "AGENT_STATUS_SECTION_NAME",
    "AGENT_STATUS_SECTION_TITLE",
    "ATTRIBUTE_DESCRIPTIONS",
    "AUTO_COMPACTION_THRESHOLD_TOKENS",
    "CONTEXT_WINDOW_LIMIT_TOKENS",
    "CONTEXT_WINDOW_REMAINING_TOKENS",
    "CONTEXT_WINDOW_USED_ESTIMATED_TOKENS",
    "RELATIONSHIP_DESCRIPTION",
    "REPLY_OUTPUT_MAX_TOKENS",
    "TOKENS_UNTIL_AUTO_COMPACTION",
    "TOOL_RESULT_TEXT_MAX_CHARS",
    "UNAVAILABLE_TOOL_NAMES",
    "USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS",
    "AgentStatus",
    "RelationshipStatus",
    "agent_status_guide",
    "relationship_status",
    "render_agent_status",
    "render_context_overflow_notice",
    "render_invalid_arguments_notice",
    "render_output_limit_notice",
    "render_relationship",
]
