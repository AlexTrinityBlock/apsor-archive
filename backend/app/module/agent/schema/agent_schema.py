"""Request and response contracts for the persistent archive agent."""

from datetime import datetime
from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    computed_field,
    field_validator,
)

from app.module.agent.domain.chat_file_domain import MAX_CHAT_FILES_PER_MESSAGE
from app.module.agent.domain.companion_persona_domain import (
    entry_speaker,
    strip_speaker_attribution,
)
from app.module.agent.schema.schedule_schema import AgentScheduleGrant
from app.shared.types.list_response import ListResponseSchema

AgentConversationStatus = Literal["active", "archived"]
AgentProvider = Literal[
    "deepseek",
    "openai-compatible",
    "openai-responses",
    "anthropic",
    "openai",
    "gemini",
    "mistral",
    "zai",
]
# The chat provider kinds a conversation may name (``AgentProvider``'s values).
AGENT_PROVIDERS: frozenset[str] = frozenset(get_args(AgentProvider))
AgentEntryKind = Literal[
    "pi.user",
    "pi.assistant",
    "pi.tool-result",
    "pi.page-context",
    "pi.system",
    "pi.reset",
    "pi.compaction",
    "pi.full-summary",
    "pi.compaction-request",
    "ui.notice",
]
AgentRunStatus = Literal["running", "waiting", "completed", "failed", "cancelled"]
AgentRunPurpose = Literal["message", "compaction"]
# ``wakeup``: started by the wake-up dispatcher after background work ended;
# ``schedule``: started by the schedule dispatcher at a schedule's time.
AgentRunOrigin = Literal["user", "wakeup", "schedule"]
# Why an approval expired without a decision, when a schedule caused it.
AgentApprovalExpiredReason = Literal["newer_run", "schedule_deleted"]
AgentApprovalStatus = Literal["pending", "approved", "rejected", "expired"]
# ``compaction``: the model-written summary of a compacted conversation segment.
AgentHistoryRole = Literal["user", "assistant", "compaction"]
AgentSummaryView = Literal["display_summary", "full_summary"]


class AgentConversationCreateSchema(BaseModel):
    """Create a transcript scope with one frozen system entry."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    provider: AgentProvider | None = None
    model: str | None = Field(default=None, min_length=1, max_length=128)
    locale: Literal["en", "zh-TW", "zh-CN"] | None = Field(
        default=None,
        description=(
            "Interface language for the companion persona and lore, frozen with "
            "the conversation. Omitted means English."
        ),
    )
    chat_endpoint_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "The AI endpoint this conversation uses, one of the account's "
            "selectable endpoints. Omitted follows the account's primary."
        ),
    )


class AgentConversationPatchSchema(BaseModel):
    """Rename or archive a conversation, or choose its AI endpoint."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: AgentConversationStatus | None = None
    chat_endpoint_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Choose one of the account's selectable endpoints; null follows the "
            "slot again (the schedule slot for a schedule's conversation, "
            "otherwise the primary). Omitted leaves the choice unchanged."
        ),
    )


class AgentConversationForkSchema(BaseModel):
    """Create an independent copy of a transcript through an inclusive cutoff."""

    model_config = ConfigDict(extra="forbid")

    at_entry_id: int | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)


class AgentPageContextSchema(BaseModel):
    """A plain-text snapshot of the page the user is currently viewing."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=512)
    path: str = Field(min_length=1, max_length=1024)
    title: str | None = Field(default=None, max_length=300)
    text: str = Field(min_length=1, max_length=12_000)


class AgentMessageCreateSchema(BaseModel):
    """Append one user entry and start a run."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(default="", max_length=32_000)
    file_ids: list[int] = Field(
        default_factory=list,
        max_length=MAX_CHAT_FILES_PER_MESSAGE,
        description=(
            "Archive file ids sent with the message (chat uploads); at most "
            f"{MAX_CHAT_FILES_PER_MESSAGE}."
        ),
    )
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    page_context: AgentPageContextSchema | None = None
    client_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_+\-/]+$",
    )
    client_utc_offset_minutes: int | None = Field(default=None, ge=-840, le=840)


class AgentRetrySchema(BaseModel):
    """Retry the latest failed or cancelled run."""

    model_config = ConfigDict(extra="forbid")

    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class AgentConversationSchema(BaseModel):
    """Conversation metadata, never its prompt or tools."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    parent_conversation_id: int | None
    fork_at_entry_id: int | None
    title: str
    provider: str
    model: str
    # The chosen AI endpoint; NULL follows the slot.
    chat_endpoint_id: int | None = None
    provider_session_id: UUID
    status: AgentConversationStatus
    created_at: datetime
    updated_at: datetime
    last_entry_at: datetime | None
    archived_at: datetime | None
    deleted_at: datetime | None
    # The unread marker: something happened without the person (a headless
    # run settled, a wake-up notice was appended) after they last looked.
    seen_at: datetime | None = None
    background_activity_at: datetime | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unread(self) -> bool:
        """Whether background activity happened after the person last looked."""
        if self.background_activity_at is None:
            return False
        return self.seen_at is None or self.seen_at < self.background_activity_at


class AgentSpeakerSchema(BaseModel):
    """The companion who said an assistant entry."""

    model_config = ConfigDict(frozen=True)

    ref: str
    name: str


class AgentWithheldToolSchema(BaseModel):
    """One catalog tool withheld from a model step, and why."""

    model_config = ConfigDict(frozen=True)

    tool: str
    group: str = Field(description="Capability group: web_access, librarian_memory, ...")
    reason: str = Field(
        description=(
            "Reason code: no_provider, disabled_for_account, allowance_exhausted, "
            "not_allowed, or no_librarian."
        )
    )


class AgentToolStatusSchema(BaseModel):
    """What one model step was told about withheld tools, verbatim.

    ``injected`` is the exact ``<tool_status>`` element (or, for conversations
    created before ``archive-agent-v32``, the ``unavailable_tool_names``
    attribute) inside ``agent_status``, the whole trailing status message that
    step sent to the provider. Display only; never sent back to the provider.
    """

    model_config = ConfigDict(frozen=True)

    format: Literal["tool_status", "unavailable_tool_names"]
    injected: str
    agent_status: str
    withheld: list[AgentWithheldToolSchema]


class AgentEntrySchema(BaseModel):
    """One immutable transcript entry as returned by the API.

    ``speaker`` names the companion who said an assistant entry (``null`` for
    the person's entries and for replies from a conversation without one).
    """

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    conversation_id: int
    commit_seq: int
    kind: AgentEntryKind
    model: list[dict[str, Any]] | None
    data: dict[str, Any] | list[Any] | None
    head_entry_id: int | None
    edits: list[dict[str, Any]] | None
    by_run_id: int | None
    created_at: datetime

    @field_validator("model")
    @classmethod
    def _strip_speaker_attribution(
        cls,
        value: list[dict[str, Any]] | None,
        info: ValidationInfo,
    ) -> list[dict[str, Any]] | None:
        """Show an assistant reply without a speaker label stored in its text.

        Older replies may carry ``[said by X]`` lines the model copied; the
        stored row stays immutable and is cleaned on the way out.
        """
        if info.data.get("kind") != "pi.assistant" or not value:
            return value
        cleaned: list[dict[str, Any]] = []
        for message in value:
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str) and message.get("role") == "assistant":
                stripped = strip_speaker_attribution(content)
                if stripped != content:
                    message = {**message, "content": stripped}
            cleaned.append(message)
        return cleaned

    @computed_field  # type: ignore[prop-decorator]
    @property
    def speaker(self) -> AgentSpeakerSchema | None:
        """Return the companion stamped on an assistant entry, if any."""
        if self.kind != "pi.assistant":
            return None
        stamped = entry_speaker(self.data)
        if stamped is None:
            return None
        return AgentSpeakerSchema(ref=stamped["ref"], name=stamped["name"])

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tool_status(self) -> AgentToolStatusSchema | None:
        """Return the withheld-tool report an assistant step was sent, if any."""
        if self.kind != "pi.assistant" or not isinstance(self.data, dict):
            return None
        record = self.data.get("tool_status")
        if not isinstance(record, dict):
            return None
        try:
            return AgentToolStatusSchema.model_validate(record)
        except ValidationError:
            return None


class AgentEntryPageSchema(BaseModel):
    """Bidirectional pagination over the entry log.

    Entries are always returned in ascending id order. ``next_after_id`` walks
    forward, while ``previous_before_id`` walks backward into older entries.
    """

    model_config = ConfigDict(frozen=True)

    conversation_id: int
    total_results: int
    entries: list[AgentEntrySchema]
    next_after_id: int | None = None
    has_more: bool = False
    # Status of every run that wrote a compaction-turn entry on this page, so
    # a turn without a boundary reads as running, stopped, or ended early.
    compaction_run_statuses: dict[int, AgentRunStatus] = Field(default_factory=dict)
    previous_before_id: int | None = None
    has_previous: bool = False


class AgentConversationDetailSchema(AgentConversationSchema):
    """Conversation metadata plus the latest entry page."""

    entries: list[AgentEntrySchema]
    entries_total: int
    entries_next_after_id: int | None = None
    entries_has_more: bool = False
    entries_previous_before_id: int | None = None
    entries_has_previous: bool = False
    last_page_context_key: str | None = None
    # See ``AgentEntryPageSchema.compaction_run_statuses``.
    compaction_run_statuses: dict[int, AgentRunStatus] = Field(default_factory=dict)
    # The conversation's running or waiting run, whatever started it.
    active_run: "AgentRunSchema | None" = None


class AgentActiveRunSchema(BaseModel):
    """The conversation's running or waiting run, or ``null``."""

    model_config = ConfigDict(frozen=True)

    run: "AgentRunSchema | None" = None


class AgentRunSnapshotSchema(BaseModel):
    """The ``snapshot`` event of the attach stream.

    ``entries`` are the run's opening entry and every entry the run wrote, in
    ascending id order. ``live`` is false when no live events follow.
    """

    model_config = ConfigDict(frozen=True)

    run: "AgentRunSchema"
    entries: list["AgentEntrySchema"]
    pending_approvals: list["AgentApprovalSchema"]
    live: bool = True


class AgentHistoryMessageSchema(BaseModel):
    """One cited past message, deliberately without its neighbours.

    The browser needs only enough context to label a ``[history:id]`` citation
    and link to the source conversation. It never receives a transcript window
    from this endpoint.
    """

    model_config = ConfigDict(frozen=True)

    entry_id: int
    conversation_id: int
    conversation_title: str
    role: AgentHistoryRole
    created_at: datetime
    content: str
    # A compaction summary only: ``display_summary`` (what the assistant saw)
    # or ``full_summary`` (one stored part of a shortened summary's full text).
    summary_view: AgentSummaryView | None = None
    # A display summary: whether it is the whole summary, else its parts.
    complete: bool | None = None
    full_summary_part_ids: list[int] = Field(default_factory=list)
    # A full-summary part: its compaction, position, and neighbouring parts.
    compaction_entry_id: int | None = None
    part: int | None = None
    parts: int | None = None
    previous_part_id: int | None = None
    next_part_id: int | None = None


class AgentRunSchema(BaseModel):
    """Operational state for one user submission."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    conversation_id: int
    request_id: str | None
    user_entry_id: int
    purpose: AgentRunPurpose = "message"
    origin: AgentRunOrigin = "user"
    # The schedule that started a ``schedule`` run (null once it is deleted).
    schedule_id: int | None = None
    # Executes in the worker with no browser request; attach to watch it live.
    headless: bool = False
    status: AgentRunStatus
    abort_requested: bool
    last_entry_id: int | None
    error_code: str | None
    error_detail: str | None
    started_at: datetime
    finished_at: datetime | None
    created_at: datetime
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int
    api_calls: int


class AgentApprovalDecisionSchema(BaseModel):
    """Optional body of an approval: what the person chose on the card."""

    model_config = ConfigDict(extra="forbid")

    grants: list[AgentScheduleGrant] | None = Field(
        default=None,
        max_length=5,
        description=(
            "A schedule request only: the Google actions the schedule's runs may take "
            "without asking, as ticked on the card (empty grants none). Omitted grants "
            "everything the request asked for. Refused for any other approval."
        ),
    )


class AgentApprovalSchema(BaseModel):
    """A durable human decision awaiting resolution.

    ``arguments`` and ``preview`` are intentionally bounded, validated copies of
    the proposed write. ``resume_state`` never leaves the repository.
    """

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    conversation_id: int
    run_id: int
    tool_call_id: str
    tool_name: str
    status: AgentApprovalStatus
    arguments: dict[str, Any]
    preview: dict[str, Any]
    resolved_by_entry_id: int | None
    expired_reason: AgentApprovalExpiredReason | None = Field(
        default=None,
        description=(
            "Why an expired approval expired, when a schedule caused it: newer_run "
            "(the schedule ran again) or schedule_deleted."
        ),
    )
    requested_at: datetime
    resolved_at: datetime | None
    created_at: datetime


class AgentWebSourceSchema(BaseModel):
    """One web page a conversation's tools saw, with its ``[web:wN]`` short id."""

    ref: str = Field(description="Short id cited inline as [web:<ref>], for example w3.")
    url: str
    title: str | None = None


def approval_list_response(
    resources: list[AgentApprovalSchema],
) -> ListResponseSchema[AgentApprovalSchema]:
    """The approvals list envelope ``listAgentApprovals`` returns."""
    return ListResponseSchema[AgentApprovalSchema](
        total_results=len(resources),
        start_index=1 if resources else 0,
        items_per_page=len(resources),
        resources=resources,
    )


class AgentConversationViewSchema(BaseModel):
    """Everything the chat page reads to open a conversation, in one response.

    Each field is exactly what its own endpoint returns (``getAgentConversation``,
    ``getAgentActiveRun``, ``listAgentApprovals`` with ``status=pending`` and
    ``status=expired``, ``listAgentWebSources``), so a client can seed those
    caches from it and keep refreshing them one by one.
    """

    model_config = ConfigDict(frozen=True)

    conversation: AgentConversationDetailSchema
    active_run: AgentActiveRunSchema
    pending_approvals: ListResponseSchema[AgentApprovalSchema]
    expired_approvals: ListResponseSchema[AgentApprovalSchema]
    web_sources: list[AgentWebSourceSchema]


class AgentTurnResultSchema(BaseModel):
    """The completed turn returned by the JSON fallback."""

    model_config = ConfigDict(frozen=True)

    run: AgentRunSchema
    user_entry: AgentEntrySchema
    entries: list[AgentEntrySchema]
    assistant_entry: AgentEntrySchema | None
    tool_results: list[AgentEntrySchema]
    answer: str | None
    usage: dict[str, int]
    error_code: str | None
    error_detail: str | None
    pending_approvals: list[AgentApprovalSchema] = Field(default_factory=list)


class AgentToolSchema(BaseModel):
    """One tool in the public catalog."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    parameters: dict[str, Any]
    requires_confirmation: bool


class AgentToolCatalogSchema(BaseModel):
    """The frozen catalog version and its tools."""

    model_config = ConfigDict(frozen=True)

    prompt_version: str
    tools_version: str
    tools: list[AgentToolSchema]


# The detail and live-run schemas name run, entry, and approval schemas
# defined further down this module.
AgentConversationDetailSchema.model_rebuild()
AgentActiveRunSchema.model_rebuild()
AgentRunSnapshotSchema.model_rebuild()
