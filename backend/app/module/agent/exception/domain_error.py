"""Domain errors for the persistent agent slice."""


class AgentError(Exception):
    """Base class for every agent-domain failure."""


class AgentCompanionUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("This conversation has no companion, so there are no own memories.")


class AgentSelfScopeUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__(
            "Your own memories are not available in this conversation right now. "
            'Use scope "archive".'
        )


class AgentTextEditUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("Writing files is not available in this conversation right now.")


class AgentUrlDownloadUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("Downloading files is not available in this conversation right now.")


class AgentTrashUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("The paper basket is not available in this conversation right now.")


class TrashPathIsFileError(AgentError):
    """trash delete by path is for folders; one file is deleted by its id."""

    def __init__(self, path: str, file_id: int) -> None:
        super().__init__(
            f"{path} is a file (file:{file_id}), not a folder. trash delete takes path "
            f"only for a folder; to move this file to the paper basket, use "
            f"file_id={file_id}. Nothing was moved."
        )
        self.path = path
        self.file_id = file_id


class AgentApprovalStaleError(AgentError):
    """What an approved library change covers changed after the person saw the card."""

    def __init__(self) -> None:
        super().__init__(
            "The files changed after the person approved this, so nothing was changed: "
            "the approval covered what the card showed then. Look again (read_path or "
            "read_file) and make the call again if it is still wanted; it will ask again "
            "when it needs to."
        )


class AgentFileMoveUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("Moving files is not available in this conversation right now.")


class AgentSelfMemoryNotFoundError(AgentError):
    def __init__(self, memory_id: str) -> None:
        super().__init__(
            f"You have no memory with id {memory_id!r}; use an id exactly as a "
            'scope "self" result shows it.'
        )


class MemoryNotFoundInScopeError(AgentError):
    """``read_memory`` found no memory ``memory_id`` in ``scope`` (``memory_not_found``).

    ``other_scope`` names the scope of the same account where that id is a
    memory, so the message can say which scope to use instead.
    """

    def __init__(self, scope: str, memory_id: int, *, other_scope: str | None = None) -> None:
        message = f'There is no memory {memory_id} in scope "{scope}".'
        if other_scope is not None:
            message += (
                f' Memory {memory_id} is in scope "{other_scope}": call read_memory '
                f'with memory_id {memory_id} and scope "{other_scope}".'
            )
        elif scope == "self":
            message += ' Use a number exactly as a scope "self" result shows it.'
        else:
            message += " Use a number exactly as [memory:id] or a search result shows it."
        super().__init__(message)
        self.scope = scope
        self.memory_id = memory_id
        self.other_scope = other_scope


class AgentNotOwnReplyError(AgentError):
    def __init__(self, entry_id: int) -> None:
        super().__init__(
            f'Message {entry_id} is not one of your own replies; scope "self" reads '
            'only replies you said. Use scope "archive" for other messages.'
        )


class AgentConversationNotFoundError(AgentError):
    def __init__(self, conversation_id: int) -> None:
        super().__init__(f"Agent conversation {conversation_id} was not found.")


class AgentConversationArchivedError(AgentError):
    def __init__(self, conversation_id: int) -> None:
        super().__init__(f"Agent conversation {conversation_id} is archived.")


class AgentConversationBusyError(AgentError):
    def __init__(self, conversation_id: int) -> None:
        super().__init__(f"Agent conversation {conversation_id} already has an active run.")


class AgentForkEntryInvalidError(AgentError):
    def __init__(self, conversation_id: int, entry_id: int) -> None:
        super().__init__(
            f"Entry {entry_id} does not belong to agent conversation {conversation_id}."
        )


class AgentRequestDuplicateError(AgentError):
    def __init__(self, request_id: str) -> None:
        super().__init__(f"Request id {request_id} was already used in this conversation.")


class AgentRunNotFoundError(AgentError):
    def __init__(self, run_id: int | None = None) -> None:
        detail = (
            "No agent run was found." if run_id is None else f"Agent run {run_id} was not found."
        )
        super().__init__(detail)


class AgentRunNotRetryableError(AgentError):
    def __init__(self, status: str) -> None:
        super().__init__(f"The latest agent run is {status} and cannot be retried.")


class AgentRunNotActiveError(AgentError):
    def __init__(self, run_id: int) -> None:
        super().__init__(f"Agent run {run_id} is no longer active.")


class AgentCompactionFailedError(AgentError):
    def __init__(self, run_id: int) -> None:
        super().__init__(f"The compaction run {run_id} failed before writing its boundary.")


class AgentNotConfiguredError(AgentError):
    def __init__(self) -> None:
        super().__init__("No chat provider is configured for agent conversations.")


class ModelNotAssignedError(AgentError):
    """The account has no primary endpoint/model assignment.

    This is a configuration error, not a user input error: no path may fall
    back to ``runtime.chat_config`` or the deployment key to rescue it.
    """

    def __init__(self) -> None:
        super().__init__("No chat model is assigned to this account.")


class ProviderInactiveError(AgentError):
    """The assigned primary endpoint is inactive, disabled, or keyless."""

    def __init__(self) -> None:
        super().__init__("The assigned chat endpoint is not active or has no usable API key.")


class AgentProviderError(AgentError):
    def __init__(self) -> None:
        super().__init__("The chat provider failed.")


class AgentOutputLimitError(AgentError):
    """The provider completed with finish_reason=length before a tool call closed."""

    def __init__(self) -> None:
        super().__init__("The model reached its output token limit while generating the response.")


class AgentUsageLimitExceededError(AgentError):
    """The account's chat token allowance is disabled or fully consumed."""

    DETAIL = (
        "The account has reached its chat token allowance. "
        "Ask the administrator to top it up or reset it."
    )

    def __init__(self) -> None:
        super().__init__(self.DETAIL)


class AgentInvalidEntryError(AgentError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class AgentInvalidSystemPromptError(AgentError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class AgentSystemPromptNotFoundError(AgentError):
    def __init__(self, section_id: int | str) -> None:
        super().__init__(f"System prompt section {section_id} was not found.")


class AgentApprovalNotFoundError(AgentError):
    def __init__(self, approval_id: int) -> None:
        super().__init__(f"Agent approval {approval_id} was not found.")


class AgentApprovalNotPendingError(AgentError):
    def __init__(self, status: str) -> None:
        super().__init__(f"The agent approval is {status} and cannot be resolved again.")


class AgentApprovalOutOfOrderError(AgentError):
    def __init__(self) -> None:
        super().__init__("An earlier approval for this run is still pending; resolve it first.")


class AgentChatFileInvalidError(AgentError):
    def __init__(self, file_ids: tuple[int, ...] = ()) -> None:
        named = ", ".join(str(file_id) for file_id in file_ids)
        detail = f" ({named})" if named else ""
        super().__init__(
            f"One or more chat files{detail} are not readable files of this account, "
            "or are listed twice."
        )


class AgentChatFileLimitError(AgentError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"A message can include at most {limit} files.")


class AgentHistoryMessageNotFoundError(AgentError):
    def __init__(self, entry_id: int) -> None:
        super().__init__(f"Conversation message {entry_id} was not found in the active transcript.")


class SavedQuestionNotFoundError(AgentError):
    def __init__(self, question_id: int) -> None:
        super().__init__(f"Saved question {question_id} was not found.")


class AgentScheduleNotFoundError(AgentError):
    def __init__(self, schedule_id: int) -> None:
        super().__init__(f"Schedule {schedule_id} was not found.")


class AgentScheduleLimitError(AgentError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"An account can keep at most {limit} schedules.")
        self.limit = limit


class AgentScheduleInvalidError(AgentError):
    """A schedule whose fields do not fit its recurrence (``400 invalid_request``)."""


class AgentScheduleInstructionTooLongError(AgentScheduleInvalidError):
    """An instruction longer than the stored limit (``400 invalid_request``)."""

    def __init__(self, length: int, limit: int) -> None:
        self.length = length
        self.limit = limit
        super().__init__(
            f"instruction: {length:,} characters is over the limit of {limit:,} characters "
            "a schedule's instruction may have; shorten it."
        )


class AgentScheduleToolUnavailableError(AgentError):
    def __init__(self) -> None:
        super().__init__("Schedules are not available in this conversation right now.")


class AgentScheduleRunWriteError(AgentError):
    """A run a schedule started may list and read schedules but never change them."""

    def __init__(self) -> None:
        super().__init__(
            "This run was started by a schedule, so it may only list and read schedules. "
            "Creating, changing, or deleting one needs the person: say in your reply "
            "what you would change, and they can ask you in a conversation or edit it "
            "on the Schedules page."
        )


class AgentScheduleApprovalRequiredError(AgentError):
    def __init__(self) -> None:
        super().__init__(
            "Asking for mail and calendar permissions needs the person's approval in "
            "the interface; nothing was saved."
        )


class AgentApprovalGrantsInvalidError(AgentError):
    """Grants sent with an approval that is not a schedule request (``400``)."""

    def __init__(self) -> None:
        super().__init__("Permissions can only be chosen when approving a schedule request.")


class AgentEndpointNotSelectableError(AgentError):
    """The endpoint is not one this account may choose, or it is not usable."""

    def __init__(self, endpoint_id: int) -> None:
        super().__init__(
            f"Endpoint {endpoint_id} is not available to this account. "
            "Choose one of the endpoints listed for the account."
        )
