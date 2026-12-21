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
the withheld-tool report: the frozen prompt may describe tools this account
cannot use right now (web tools without a provider or switched off for the
account, the librarian's own recall without a librarian), and the block says
they were withheld. Conversations created from ``archive-agent-v32`` on get the
compact ``<tool_status>`` child (:func:`render_tool_status`), one element per
capability group with a reason code, which their frozen guide explains;
conversations frozen earlier keep the legacy ``unavailable_tool_names``
attribute their guide (or the self-explanatory name) describes.

The block is strict XML: one ``<agent_status>`` root, escaped attribute values
and text, and only element children.

A conversation whose current speaker is a librarian also carries one
``<relationship>`` child: who she is (``of``), the local date they first met,
the calendar days since then in the person's own timezone, and how many
conversations they have had. These numbers change every day, so they are never
frozen into an appended block; they are recomputed for every request here.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo

from app.module.agent.domain.xml_domain import attributes, xml_text

TOOL_RESULT_TEXT_MAX_CHARS = "tool_result_text_max_chars"
PARALLEL_TOOL_RESULTS_TEXT_MAX_CHARS_TOTAL = "parallel_tool_results_text_max_chars_total"
USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS = "user_viewed_app_page_text_max_chars"
REPLY_OUTPUT_MAX_TOKENS = "reply_output_max_tokens"
CONTEXT_WINDOW_USED_ESTIMATED_TOKENS = "context_window_used_estimated_tokens"
CONTEXT_WINDOW_LIMIT_TOKENS = "context_window_limit_tokens"
CONTEXT_WINDOW_REMAINING_TOKENS = "context_window_remaining_tokens"
AUTO_COMPACTION_THRESHOLD_TOKENS = "auto_compaction_threshold_tokens"
TOKENS_UNTIL_AUTO_COMPACTION = "tokens_until_auto_compaction"
UNAVAILABLE_TOOL_NAMES = "unavailable_tool_names"
TOOL_STATUS = "tool_status"

# Why a catalog tool was withheld from one request. Stable machine codes: the
# frozen guide lists them and the UI maps each to a plain-language line.
REASON_NO_PROVIDER = "no_provider"
REASON_DISABLED_FOR_ACCOUNT = "disabled_for_account"
REASON_ALLOWANCE_EXHAUSTED = "allowance_exhausted"
REASON_NOT_ALLOWED = "not_allowed"
REASON_NO_LIBRARIAN = "no_librarian"
# The account has no enabled MCP server with a usable tool (archive-tools-v33).
# mcp_tools and mcp_call are reported under other_tools; the code is
# self-explanatory, so the frozen guide text is unchanged.
REASON_NO_MCP_SERVER = "no_mcp_server"
# Why the Gmail and Calendar tools are withheld (archive-tools-v44): root has
# not set up Google, the account has not connected its Google account, the
# connection must be reconnected (revoked or refused token), or the person did
# not grant the scope a tool needs. The codes explain themselves, so the
# frozen guide text is unchanged.
REASON_GOOGLE_NOT_CONFIGURED = "google_not_configured"
REASON_NO_GOOGLE_CONNECTION = "no_google_connection"
REASON_GOOGLE_RECONNECT_NEEDED = "google_reconnect_needed"
REASON_GOOGLE_SCOPE_MISSING = "google_scope_missing"
TOOL_STATUS_REASONS: tuple[str, ...] = (
    REASON_NO_PROVIDER,
    REASON_DISABLED_FOR_ACCOUNT,
    REASON_ALLOWANCE_EXHAUSTED,
    REASON_NOT_ALLOWED,
    REASON_NO_LIBRARIAN,
    REASON_NO_MCP_SERVER,
    REASON_GOOGLE_NOT_CONFIGURED,
    REASON_NO_GOOGLE_CONNECTION,
    REASON_GOOGLE_RECONNECT_NEEDED,
    REASON_GOOGLE_SCOPE_MISSING,
)
# One element per capability group; a tool outside every named group is
# reported under ``other_tools`` so nothing withheld is ever silent.
WEB_ACCESS = "web_access"
LIBRARIAN_MEMORY = "librarian_memory"
GOOGLE_WORKSPACE = "google_workspace"
OTHER_TOOLS = "other_tools"
GMAIL_TOOLS: tuple[str, ...] = (
    "gmail_draft",
    "gmail_modify",
    "gmail_read",
    "gmail_search",
    "gmail_send",
    "gmail_trash",
)
CALENDAR_TOOLS: tuple[str, ...] = (
    "calendar_create_event",
    "calendar_delete_event",
    "calendar_list_events",
    "calendar_update_event",
)
# The contacts tools (archive-tools-v47) need the contacts scope, which a
# connection made before v47 lacks; they are withheld on their own.
CONTACTS_TOOLS: tuple[str, ...] = (
    "contacts_create",
    "contacts_delete",
    "contacts_list",
    "contacts_read",
    "contacts_search",
    "contacts_update",
)
TOOL_CAPABILITY_GROUPS: dict[str, str] = {
    "web_search": WEB_ACCESS,
    "web_fetch": WEB_ACCESS,
    "recall_my_memories": LIBRARIAN_MEMORY,
    **dict.fromkeys(GMAIL_TOOLS, GOOGLE_WORKSPACE),
    **dict.fromkeys(CALENDAR_TOOLS, GOOGLE_WORKSPACE),
    **dict.fromkeys(CONTACTS_TOOLS, GOOGLE_WORKSPACE),
}


def google_tool_reasons(
    state: str, *, gmail: bool, calendar: bool, contacts: bool
) -> dict[str, str]:
    """The Gmail, Calendar, and Contacts tools withheld for a connection state.

    ``state`` is ``active``, ``not_configured``, ``not_connected``, or
    ``reconnect``; an active connection withholds only the tools whose scope
    the person did not grant.
    """
    reason = {
        "not_configured": REASON_GOOGLE_NOT_CONFIGURED,
        "reconnect": REASON_GOOGLE_RECONNECT_NEEDED,
    }.get(state, REASON_NO_GOOGLE_CONNECTION)
    if state != "active":
        return dict.fromkeys((*GMAIL_TOOLS, *CALENDAR_TOOLS, *CONTACTS_TOOLS), reason)
    withheld: dict[str, str] = {}
    if not gmail:
        withheld.update(dict.fromkeys(GMAIL_TOOLS, REASON_GOOGLE_SCOPE_MISSING))
    if not calendar:
        withheld.update(dict.fromkeys(CALENDAR_TOOLS, REASON_GOOGLE_SCOPE_MISSING))
    if not contacts:
        withheld.update(dict.fromkeys(CONTACTS_TOOLS, REASON_GOOGLE_SCOPE_MISSING))
    return withheld


# One plain explanation per attribute, in reading order: what it measures, its
# unit, and what to do when near or over it. Rendered once into the frozen
# system prompt of new conversations, never into the per-request block.
ATTRIBUTE_DESCRIPTIONS: tuple[tuple[str, str], ...] = (
    (
        TOOL_RESULT_TEXT_MAX_CHARS,
        "Max characters per tool result; a longer one is cut, ending with "
        "<truncated />: ask for a smaller window (fewer chunks, narrower dates, "
        "the next page) for the rest.",
    ),
    (
        USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS,
        "Max characters kept of a <page_context> snapshot (plain text of the Apsor "
        "Archive page the user views: a library file, memory, the timeline, "
        'settings, ...); if truncated="true", read the rest with read_file or '
        "read_memory.",
    ),
    (
        REPLY_OUTPUT_MAX_TOKENS,
        "Max tokens for your next reply, text and tool-call arguments together; "
        "keep long outputs (chart data) well below it.",
    ),
    (
        CONTEXT_WINDOW_USED_ESTIMATED_TOKENS,
        "Conservative token estimate of this whole request (system prompt, tools, "
        "conversation so far, this block).",
    ),
    (
        CONTEXT_WINDOW_LIMIT_TOKENS,
        "Max input tokens per request.",
    ),
    (
        CONTEXT_WINDOW_REMAINING_TOKENS,
        "Limit minus used; when small, prefer short tool results and a concise answer.",
    ),
    (
        AUTO_COMPACTION_THRESHOLD_TOKENS,
        "At this many tokens the system asks you to write yourself a handoff note "
        "before the next step; the conversation continues from it and earlier "
        "turns leave the context.",
    ),
    (
        TOKENS_UNTIL_AUTO_COMPACTION,
        "Tokens left until then; near zero, finish the current step and keep "
        "exact ids and sources at hand for the note.",
    ),
)
# The legacy attribute, explained in guides frozen from archive-agent-v24 to
# v31 (their frozen text is never re-rendered). Conversations created from
# archive-agent-v32 on get the <tool_status> child instead.
UNAVAILABLE_TOOL_NAMES_DESCRIPTION = (
    "Comma-separated tools that are switched off for this request even if the "
    "tool list describes them. Do not call them; say so if the user needs one."
)
# The <tool_status> child, explained once in the frozen guide from v32 on.
TOOL_STATUS_DESCRIPTION = (
    "A <tool_status> child appears only when tools the tool list describes are "
    "off for this request: one element per capability (web_access, "
    "librarian_memory, other_tools) with state off (all its tools) or partial, "
    "tools (those off), and reason, one code (no_provider, disabled_for_account, "
    "allowance_exhausted, not_allowed, no_librarian) or tool:code pairs when they "
    "differ. Never call those tools or claim to have used them; with web_access "
    "off, do not claim to have browsed: answer from the archive and say web "
    "lookup is unavailable."
)
# The <relationship> child, explained once in the frozen guide.
RELATIONSHIP_DESCRIPTION = (
    "A <relationship> child appears while a librarian speaks: of (her name), "
    "first_met_date (the person's local date of your first conversation; absent "
    "until you have finished one), days_known (calendar days since then in the "
    "person's timezone; 0 on the day you met), and conversation_count "
    "(conversations you have had together). They are recomputed every request: "
    "trust them over any count in an older message, and let them shape how much "
    "you share, never how you address the person."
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
    # The rendered ``<tool_status>`` child (:func:`render_tool_status`) for
    # conversations whose frozen guide explains it; ``None`` when nothing is
    # withheld or the conversation predates it (then the legacy attribute).
    tool_status: str | None = None
    # The rule that the ``<reply speaker=...>`` wrapper on past replies is
    # metadata. Present on every request whose context replays such a wrapper,
    # so it never fades the way a one-time handoff note does.
    speaker_rule: str | None = None
    # The current librarian's relationship with the person, recomputed per
    # request (``None`` for the plain archive assistant).
    relationship: RelationshipStatus | None = None
    # The characters the calls of one parallel batch share: each call gets
    # an even share (at least a small floor). ``None`` when calls run one at
    # a time, each with ``tool_result_text_max_chars``.
    parallel_tool_results_text_max_chars_total: int | None = None


def render_agent_status(status: AgentStatus) -> str:
    """Render the one trailing system message with the current runtime limits.

    Sorted, escaped attributes sit on the root; the optional children are the
    ``<retry_notice>``, ``<tool_status>``, ``<speaker_rule>``, and
    ``<relationship>``. Without
    children the root is self-closing.
    """
    values: dict[str, int | str] = {
        TOOL_RESULT_TEXT_MAX_CHARS: status.tool_result_text_max_chars,
        USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS: status.user_viewed_app_page_text_max_chars,
    }
    if status.reply_output_max_tokens:
        values[REPLY_OUTPUT_MAX_TOKENS] = status.reply_output_max_tokens
    if status.parallel_tool_results_text_max_chars_total is not None:
        values[PARALLEL_TOOL_RESULTS_TEXT_MAX_CHARS_TOTAL] = (
            status.parallel_tool_results_text_max_chars_total
        )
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
    if status.tool_status:
        children.append(status.tool_status)
    if status.speaker_rule:
        children.append(f"<speaker_rule>{xml_text(status.speaker_rule)}</speaker_rule>")
    if status.relationship is not None:
        children.append(render_relationship(status.relationship))
    if not children:
        return f"{opening} />"
    return "\n".join([f"{opening}>", *(f"  {child}" for child in children), "</agent_status>"])


@dataclass(frozen=True)
class WithheldTool:
    """One catalog tool removed from a request, and the reason code why."""

    name: str
    reason: str

    @property
    def group(self) -> str:
        """The capability group this tool is reported under."""
        return TOOL_CAPABILITY_GROUPS.get(self.name, OTHER_TOOLS)


def render_tool_status(
    withheld: Sequence[WithheldTool],
    catalog_tool_names: Iterable[str],
) -> str | None:
    """Render the compact ``<tool_status>`` child, or ``None`` when nothing is off.

    One self-closing element per capability group, in sorted group order, all on
    one line. ``state`` is ``off`` when every catalog tool of the group is
    withheld and ``partial`` when some of them still work (``other_tools`` is
    always ``off``: it lists exactly the tools that are). ``tools`` is the
    sorted, comma-separated withheld names. ``reason`` is one code when they
    share it, else ``tool:code`` pairs in the same order. Attributes are sorted
    and escaped, so identical inputs produce byte-identical output.
    """
    by_name = {tool.name: tool for tool in withheld}
    if not by_name:
        return None
    catalog = set(catalog_tool_names)
    groups: dict[str, list[WithheldTool]] = {}
    for name in sorted(by_name):
        tool = by_name[name]
        groups.setdefault(tool.group, []).append(tool)
    elements: list[str] = []
    for group in sorted(groups):
        tools = groups[group]
        names = [tool.name for tool in tools]
        members = {name for name in catalog if TOOL_CAPABILITY_GROUPS.get(name) == group}
        partial = group != OTHER_TOOLS and bool(members - set(names))
        reasons = {tool.reason for tool in tools}
        reason = (
            tools[0].reason
            if len(reasons) == 1
            else ",".join(f"{tool.name}:{tool.reason}" for tool in tools)
        )
        values = {
            "reason": reason,
            "state": "partial" if partial else "off",
            "tools": ",".join(names),
        }
        elements.append(f"<{group}{attributes(values, sort_keys=True)} />")
    return f"<{TOOL_STATUS}>{''.join(elements)}</{TOOL_STATUS}>"


def unavailable_tool_names_attribute(names: Sequence[str]) -> str | None:
    """Return the exact legacy ``unavailable_tool_names="..."`` attribute text."""
    if not names:
        return None
    return attributes({UNAVAILABLE_TOOL_NAMES: ",".join(sorted(names))}).lstrip()


def agent_status_guide() -> dict[str, str]:
    """Return the frozen system section that explains every status attribute once."""
    lines = [
        "The last system message of every request is an <agent_status> element, "
        "written by the system (not the user) about this request only. Attributes:",
    ]
    lines.extend(f"- {name}: {description}" for name, description in ATTRIBUTE_DESCRIPTIONS)
    lines.append(
        "- A <retry_notice> child says why the previous attempt was retried and what "
        "to do differently; a <speaker_rule> child explains the reply wrapper on "
        "past replies."
    )
    lines.append(f"- {RELATIONSHIP_DESCRIPTION}")
    lines.append(f"- {TOOL_STATUS_DESCRIPTION}")
    return {
        "name": AGENT_STATUS_SECTION_NAME,
        "title": AGENT_STATUS_SECTION_TITLE,
        "content": "\n".join(lines),
    }


_RECOVERY_CAUSES = {
    "output_limit": (
        "used the whole output budget (reply_output_max_tokens) before it wrote "
        "an answer or a complete tool call"
    ),
    "context_too_long": "was rejected by the provider as longer than its context window",
}


def render_recovery_notice(category: str) -> str:
    """Notice for a step retried after the one recovery compaction."""
    cause = _RECOVERY_CAUSES.get(category, _RECOVERY_CAUSES["context_too_long"])
    return (
        f'<retry_notice reason="{category}">Your previous attempt at this step '
        f"{cause}. The conversation was compacted: the handoff note above "
        "distills it, including any unfinished thinking, and this turn's own "
        "steps and tool results follow it, long tool results possibly shortened "
        "to fit (a note marks each cut; the stored result is whole). Continue "
        "the step from there: answer or act directly, do not repeat work that "
        "was already completed, and read a shortened result again only if you "
        "need its missing part.</retry_notice>"
    )


def render_truncated_call_notice(tool: str, argument_chars: int) -> str:
    """Notice for a tool call cut off at the output limit inside its arguments.

    Nothing ran and nothing was salvaged; the step is tried once more. The
    advice depends on the tool: ``text_edit`` writes a large file in parts,
    a chart is drawn smaller, and any other call is made smaller.
    """
    values = {"reason": "output_limit", "tool": tool, "argument_chars": argument_chars}
    head = (
        f"<retry_notice{attributes(values)}>Your previous {xml_text(tool)} call "
        "was longer than one response: it was cut off at the output limit after "
        f"about {argument_chars} characters of arguments, so it was not run and "
        "nothing was written. "
    )
    if tool == "text_edit":
        advice = (
            "Write a large file in parts. Create the file with the first part "
            "(empty old_str). Then add each next part with text_edit, replacing a "
            "short unique tail of the file: old_str is its last lines and new_str "
            "is those same lines followed by the next part. If old_str is not "
            "unique you get an error and must include more context; use "
            "read_file to see the current tail."
        )
    elif tool == "render_plot":
        advice = (
            "Produce a smaller result now: for chart data use 50-100 points and "
            "keep the figure compact."
        )
    else:
        advice = "Make the call again with much smaller arguments, in parts if needed."
    return f"{head}{advice}</retry_notice>"


def render_continuation_notice() -> str:
    """Notice after an answer that was cut off at the output limit.

    The cut-off text is stored as it is (marked truncated); the next step
    continues it once, without repeating what was already written.
    """
    return (
        '<retry_notice reason="output_limit" action="continue">Your answer was '
        "cut off at the output limit. Continue exactly where it stopped: do not "
        "repeat what you already wrote, do not start over, and finish the "
        "answer.</retry_notice>"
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
    "LIBRARIAN_MEMORY",
    "OTHER_TOOLS",
    "REASON_ALLOWANCE_EXHAUSTED",
    "REASON_DISABLED_FOR_ACCOUNT",
    "REASON_NOT_ALLOWED",
    "REASON_NO_LIBRARIAN",
    "REASON_NO_MCP_SERVER",
    "REASON_NO_PROVIDER",
    "RELATIONSHIP_DESCRIPTION",
    "REPLY_OUTPUT_MAX_TOKENS",
    "TOKENS_UNTIL_AUTO_COMPACTION",
    "TOOL_CAPABILITY_GROUPS",
    "TOOL_RESULT_TEXT_MAX_CHARS",
    "TOOL_STATUS",
    "TOOL_STATUS_DESCRIPTION",
    "TOOL_STATUS_REASONS",
    "UNAVAILABLE_TOOL_NAMES",
    "UNAVAILABLE_TOOL_NAMES_DESCRIPTION",
    "USER_VIEWED_APP_PAGE_TEXT_MAX_CHARS",
    "WEB_ACCESS",
    "AgentStatus",
    "RelationshipStatus",
    "WithheldTool",
    "agent_status_guide",
    "google_tool_reasons",
    "relationship_status",
    "render_agent_status",
    "render_continuation_notice",
    "render_invalid_arguments_notice",
    "render_recovery_notice",
    "render_relationship",
    "render_tool_status",
    "render_truncated_call_notice",
    "unavailable_tool_names_attribute",
]
