"""Consumer-owned persistence contract for the agent service."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.module.agent.domain.agent_domain import ApprovalDraft, EntryDraft, StoredEntryText
from app.module.agent.domain.web_source_domain import WebSource
from app.module.agent.model.agent_model import (
    AgentApprovalModel,
    AgentConversationModel,
    AgentEntryModel,
    AgentRunModel,
)
from app.module.agent.protocol.endpoint_choice_protocol import EndpointChoiceUpdate


class AgentRepositoryProtocol(Protocol):
    """One owner-bound writer per conversation, one commit sequence per transaction.

    Implementations are constructed for exactly one account and must apply the
    owner filter to every conversation, entry, run, and approval query.
    """

    async def create_conversation(
        self,
        *,
        title: str,
        provider: str,
        model: str,
        provider_session_id: UUID,
        system_model: list[dict[str, Any]],
        system_data: dict[str, Any],
        now: datetime,
        chat_endpoint_id: int | None = None,
    ) -> tuple[AgentConversationModel, AgentEntryModel]: ...

    async def fork_conversation(
        self,
        source_id: int,
        *,
        at_entry_id: int | None,
        title: str,
        provider_session_id: UUID,
        now: datetime,
    ) -> AgentConversationModel: ...

    def read_scope(self) -> AbstractAsyncContextManager[None]:
        """Share one owner-scoped read transaction across the reads inside it."""
        ...

    async def get_conversation(
        self,
        conversation_id: int,
        *,
        include_deleted: bool = False,
    ) -> AgentConversationModel | None: ...

    async def list_web_sources(self, conversation_id: int) -> list[WebSource]: ...

    async def list_conversations(
        self,
        *,
        status: str | None,
        limit: int,
        offset: int,
    ) -> list[AgentConversationModel]: ...

    async def count_conversations(self, *, status: str | None) -> int: ...

    async def update_conversation(
        self,
        conversation_id: int,
        *,
        title: str | None,
        status: str | None,
        now: datetime,
        endpoint: EndpointChoiceUpdate | None = None,
    ) -> AgentConversationModel | None: ...

    async def record_conversation_model(
        self, conversation_id: int, *, provider: str, model: str
    ) -> None: ...

    async def soft_delete_conversation(
        self,
        conversation_id: int,
        *,
        now: datetime,
    ) -> bool: ...

    async def append_user_and_run(
        self,
        *,
        conversation_id: int,
        draft: EntryDraft,
        compaction_draft: EntryDraft | None,
        page_context_draft: EntryDraft | None,
        page_context_key: str | None,
        request_id: str | None,
        now: datetime,
    ) -> tuple[
        AgentConversationModel,
        AgentEntryModel,
        AgentRunModel,
        AgentEntryModel | None,
        AgentEntryModel | None,
    ]: ...

    async def append_boundary_entry(
        self,
        *,
        conversation_id: int,
        draft: EntryDraft,
        now: datetime,
    ) -> AgentEntryModel: ...

    async def append_run_compaction(
        self,
        *,
        conversation_id: int,
        run_id: int,
        draft: EntryDraft,
        now: datetime,
    ) -> AgentEntryModel: ...

    async def create_run(
        self,
        *,
        conversation_id: int,
        user_entry_id: int,
        last_entry_id: int,
        request_id: str | None,
        now: datetime,
        purpose: str = ...,
    ) -> AgentRunModel: ...

    async def append_assistant(
        self,
        *,
        conversation_id: int,
        run_id: int,
        draft: EntryDraft,
        now: datetime,
        usage: dict[str, int] | None = None,
    ) -> AgentEntryModel: ...

    async def append_tool_results(
        self,
        *,
        conversation_id: int,
        run_id: int,
        drafts: list[EntryDraft],
        now: datetime,
    ) -> list[AgentEntryModel]: ...

    async def pause_run_with_approvals(
        self,
        *,
        conversation_id: int,
        run_id: int,
        result_drafts: list[EntryDraft],
        approval_drafts: list[ApprovalDraft],
        last_entry_id: int | None,
        now: datetime,
    ) -> tuple[list[AgentEntryModel], list[AgentApprovalModel]]: ...

    async def list_approvals(
        self,
        conversation_id: int,
        *,
        status: str | None,
    ) -> list[AgentApprovalModel]: ...

    async def get_approval(self, approval_id: int) -> AgentApprovalModel | None: ...

    async def list_pending_approvals(self, run_id: int) -> list[AgentApprovalModel]: ...

    async def claim_approval(
        self,
        *,
        approval_id: int,
        approved: bool,
        now: datetime,
    ) -> tuple[AgentApprovalModel, AgentRunModel, AgentConversationModel]: ...

    async def record_approval_result(
        self,
        *,
        approval_id: int,
        draft: EntryDraft,
        now: datetime,
    ) -> tuple[
        AgentEntryModel,
        AgentRunModel,
        AgentConversationModel,
        list[AgentApprovalModel],
    ]: ...

    async def record_approval_results(
        self,
        *,
        approval_id: int,
        drafts: list[EntryDraft],
        follow_up: ApprovalDraft | None,
        now: datetime,
    ) -> tuple[
        list[AgentEntryModel],
        AgentRunModel,
        AgentConversationModel,
        list[AgentApprovalModel],
    ]: ...

    async def complete_run(
        self,
        *,
        conversation_id: int,
        run_id: int,
        last_entry_id: int | None,
        now: datetime,
    ) -> None: ...

    async def fail_run(
        self,
        *,
        conversation_id: int,
        run_id: int,
        error_code: str,
        error_detail: str,
        last_entry_id: int | None,
        now: datetime,
    ) -> None: ...

    async def cancel_run(
        self,
        *,
        conversation_id: int,
        run_id: int,
        last_entry_id: int | None,
        now: datetime,
    ) -> None: ...

    async def get_run(self, run_id: int) -> AgentRunModel | None: ...

    async def run_statuses(self, run_ids: Sequence[int]) -> dict[int, str]: ...

    async def get_latest_run(
        self,
        conversation_id: int,
        *,
        purpose: str | None = ...,
    ) -> AgentRunModel | None: ...

    async def get_entry(self, entry_id: int) -> AgentEntryModel | None: ...

    async def latest_entry_id(self, conversation_id: int) -> int | None: ...

    async def list_run_entries(self, run_id: int) -> list[AgentEntryModel]: ...

    async def load_context_entries(
        self,
        conversation_id: int,
        *,
        cutoff_entry_id: int | None,
    ) -> list[StoredEntryText]: ...

    async def list_entries(
        self,
        conversation_id: int,
        *,
        after_id: int | None,
        limit: int,
    ) -> tuple[list[AgentEntryModel], bool]: ...

    async def list_entries_before(
        self,
        conversation_id: int,
        *,
        before_id: int,
        limit: int,
    ) -> tuple[list[AgentEntryModel], bool]: ...

    async def list_latest_entries(
        self,
        conversation_id: int,
        *,
        limit: int,
    ) -> tuple[list[AgentEntryModel], bool]: ...

    async def count_entries(self, conversation_id: int) -> int: ...

    async def last_page_context_key(self, conversation_id: int) -> str | None: ...

    async def ensure_run_can_begin(
        self,
        conversation_id: int,
        *,
        request_id: str | None,
    ) -> None: ...

    async def is_abort_requested(self, conversation_id: int, run_id: int) -> bool: ...

    async def get_active_run(self, conversation_id: int) -> AgentRunModel | None: ...

    async def schedule_auto_approves(self, run_id: int, tool_name: str) -> bool:
        """Whether ``run_id`` was started by a schedule that granted ``tool_name``."""
        ...

    async def request_cancel(
        self,
        conversation_id: int,
        run_id: int,
        *,
        now: datetime,
    ) -> AgentRunModel: ...

    async def mark_seen(self, conversation_id: int, *, now: datetime) -> AgentConversationModel: ...

    async def renew_headless_lease(
        self,
        run_id: int,
        token: str,
        *,
        until: datetime,
    ) -> tuple[bool, bool]: ...

    async def release_headless_run(
        self,
        conversation_id: int,
        run_id: int,
        token: str,
        *,
        now: datetime,
    ) -> None: ...
