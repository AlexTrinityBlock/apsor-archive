"""Register agent-domain errors with the global exception registry."""

from app.module.agent.exception.domain_error import (
    AgentApprovalNotFoundError,
    AgentApprovalNotPendingError,
    AgentApprovalOutOfOrderError,
    AgentChatAttachmentInvalidError,
    AgentChatAttachmentLimitError,
    AgentChatAttachmentNotFoundError,
    AgentChatAttachmentStorageError,
    AgentChatAttachmentTooLargeError,
    AgentChatAttachmentUnsupportedError,
    AgentCompactionFailedError,
    AgentConversationArchivedError,
    AgentConversationBusyError,
    AgentConversationNotFoundError,
    AgentError,
    AgentForkEntryInvalidError,
    AgentHistoryMessageNotFoundError,
    AgentInvalidCompactionPromptError,
    AgentInvalidEntryError,
    AgentInvalidSystemPromptError,
    AgentNotConfiguredError,
    AgentProviderError,
    AgentRequestDuplicateError,
    AgentRunNotActiveError,
    AgentRunNotFoundError,
    AgentRunNotRetryableError,
    AgentSystemPromptNotFoundError,
    AgentUsageLimitExceededError,
    ModelNotAssignedError,
    ProviderInactiveError,
    SavedQuestionNotFoundError,
)
from app.shared.exception.registry import ExceptionRegistry


def register_exceptions() -> None:
    """Map each agent error to an HTTP status and a stable error code."""
    ExceptionRegistry.register(
        AgentChatAttachmentNotFoundError,
        404,
        "agent_chat_attachment_not_found",
    )
    ExceptionRegistry.register(
        AgentChatAttachmentInvalidError,
        422,
        "agent_chat_attachment_invalid",
    )
    ExceptionRegistry.register(
        AgentChatAttachmentUnsupportedError,
        422,
        "agent_chat_attachment_unsupported",
    )
    ExceptionRegistry.register(
        AgentChatAttachmentTooLargeError,
        413,
        "agent_chat_attachment_too_large",
    )
    ExceptionRegistry.register(
        AgentChatAttachmentLimitError,
        422,
        "agent_chat_attachment_limit",
    )
    ExceptionRegistry.register(
        AgentChatAttachmentStorageError,
        503,
        "agent_chat_attachment_storage_unavailable",
    )
    ExceptionRegistry.register(AgentConversationNotFoundError, 404, "agent_conversation_not_found")
    ExceptionRegistry.register(AgentConversationArchivedError, 409, "agent_conversation_archived")
    ExceptionRegistry.register(AgentConversationBusyError, 409, "agent_conversation_busy")
    ExceptionRegistry.register(AgentForkEntryInvalidError, 400, "agent_fork_entry_invalid")
    ExceptionRegistry.register(
        AgentHistoryMessageNotFoundError,
        404,
        "agent_history_message_not_found",
    )
    ExceptionRegistry.register(AgentRequestDuplicateError, 409, "agent_request_duplicate")
    ExceptionRegistry.register(AgentRunNotFoundError, 404, "agent_run_not_found")
    ExceptionRegistry.register(AgentRunNotRetryableError, 409, "agent_run_not_retryable")
    ExceptionRegistry.register(AgentRunNotActiveError, 409, "agent_run_not_active")
    ExceptionRegistry.register(AgentCompactionFailedError, 502, "agent_compaction_failed")
    ExceptionRegistry.register(AgentNotConfiguredError, 503, "agent_not_configured")
    ExceptionRegistry.register(ModelNotAssignedError, 409, "model_not_assigned")
    ExceptionRegistry.register(ProviderInactiveError, 409, "provider_inactive")
    ExceptionRegistry.register(
        AgentInvalidCompactionPromptError,
        422,
        "compaction_prompt_invalid",
    )
    ExceptionRegistry.register(
        AgentUsageLimitExceededError,
        429,
        "usage_limit_exceeded",
    )
    ExceptionRegistry.register(AgentProviderError, 502, "agent_provider_error")
    ExceptionRegistry.register(AgentInvalidEntryError, 422, "agent_invalid_entry")
    ExceptionRegistry.register(
        AgentInvalidSystemPromptError,
        422,
        "agent_invalid_system_prompt",
    )
    ExceptionRegistry.register(
        AgentSystemPromptNotFoundError,
        404,
        "agent_system_prompt_not_found",
    )
    ExceptionRegistry.register(AgentApprovalNotFoundError, 404, "agent_approval_not_found")
    ExceptionRegistry.register(AgentApprovalNotPendingError, 409, "agent_approval_not_pending")
    ExceptionRegistry.register(AgentApprovalOutOfOrderError, 409, "agent_approval_out_of_order")
    ExceptionRegistry.register(SavedQuestionNotFoundError, 404, "saved_question_not_found")
    ExceptionRegistry.register(AgentError, 500, "agent_error")
