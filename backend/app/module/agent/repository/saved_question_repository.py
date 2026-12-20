"""SQLAlchemy persistence for the saved-question library.

The repository is bound to one account. CRUD uses the request-scoped
``AsyncSession`` injected by the composition root. Asking runs the agent for
minutes while the agent opens its own short-lived sessions, so the ask path uses
``ShortSessionSavedQuestionRepository``: each call opens and commits one short
owner session, and no connection is held across the agent run (holding one
would take two pool connections per request and can exhaust the pool).

Every query carries an explicit ``user_id`` predicate even though the request
transaction also runs with the owner's row-level security context; RLS is
defense in depth, not a substitute for ownership filters.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.database.session import Database
from app.module.agent.exception.domain_error import AgentConversationNotFoundError
from app.module.agent.model.agent_model import AgentConversationModel
from app.module.agent.model.saved_question_model import SavedQuestionModel


class SavedQuestionRepository:
    """Owner-scoped request-transaction CRUD for saved questions."""

    def __init__(self, session: AsyncSession, *, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def add(
        self,
        *,
        question: str,
        now: datetime,
    ) -> SavedQuestionModel:
        saved_question = SavedQuestionModel(
            user_id=self.user_id,
            question=question,
            answer=None,
            citations=[],
            conversation_id=None,
            run_status=None,
            error_code=None,
            error_detail=None,
            created_at=now,
            updated_at=now,
            last_asked_at=None,
        )
        self.session.add(saved_question)
        await self.session.flush()
        return saved_question

    async def list_questions(
        self,
        *,
        limit: int,
        offset: int,
    ) -> list[SavedQuestionModel]:
        statement = (
            select(SavedQuestionModel)
            .where(SavedQuestionModel.user_id == self.user_id)
            .order_by(SavedQuestionModel.created_at.desc(), SavedQuestionModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list((await self.session.execute(statement)).scalars().all())

    async def count_questions(self) -> int:
        statement = (
            select(func.count())
            .select_from(SavedQuestionModel)
            .where(SavedQuestionModel.user_id == self.user_id)
        )
        return int((await self.session.execute(statement)).scalar_one())

    async def get(self, question_id: int) -> SavedQuestionModel | None:
        statement = select(SavedQuestionModel).where(
            SavedQuestionModel.id == question_id,
            SavedQuestionModel.user_id == self.user_id,
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def update_question(
        self,
        question_id: int,
        *,
        question: str,
        reset_answer: bool,
        now: datetime,
    ) -> SavedQuestionModel | None:
        saved_question = await self.get(question_id)
        if saved_question is None:
            return None
        saved_question.question = question
        if reset_answer:
            saved_question.answer = None
            saved_question.citations = []
            saved_question.conversation_id = None
            saved_question.run_status = None
            saved_question.error_code = None
            saved_question.error_detail = None
            saved_question.last_asked_at = None
        saved_question.updated_at = now
        await self.session.flush()
        return saved_question

    async def delete(self, question_id: int) -> bool:
        saved_question = await self.get(question_id)
        if saved_question is None:
            return False
        await self.session.delete(saved_question)
        await self.session.flush()
        return True

    async def record_ask(
        self,
        question_id: int,
        *,
        answer: str | None,
        citations: list[str],
        conversation_id: int | None,
        run_status: str,
        error_code: str | None,
        error_detail: str | None,
        now: datetime,
    ) -> SavedQuestionModel | None:
        """Persist one ask outcome, rejecting a conversation owned by someone else."""
        saved_question = await self.get(question_id)
        if saved_question is None:
            return None
        if conversation_id is not None:
            conversation_statement = select(AgentConversationModel.id).where(
                AgentConversationModel.id == conversation_id,
                AgentConversationModel.user_id == self.user_id,
            )
            owned = (await self.session.execute(conversation_statement)).scalar_one_or_none()
            if owned is None:
                raise AgentConversationNotFoundError(conversation_id)
        saved_question.answer = answer
        saved_question.citations = citations
        saved_question.conversation_id = conversation_id
        saved_question.run_status = run_status
        saved_question.error_code = error_code
        saved_question.error_detail = error_detail
        saved_question.last_asked_at = now
        saved_question.updated_at = now
        await self.session.flush()
        return saved_question


class ShortSessionSavedQuestionRepository:
    """The same owner-scoped operations, each in its own short owner session."""

    def __init__(self, database: Database, *, user_id: int, role: str) -> None:
        self.database = database
        self.user_id = user_id
        self.role = role

    async def add(self, *, question: str, now: datetime) -> SavedQuestionModel:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).add(
                question=question, now=now
            )

    async def list_questions(self, *, limit: int, offset: int) -> list[SavedQuestionModel]:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).list_questions(
                limit=limit, offset=offset
            )

    async def count_questions(self) -> int:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).count_questions()

    async def get(self, question_id: int) -> SavedQuestionModel | None:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).get(question_id)

    async def update_question(
        self,
        question_id: int,
        *,
        question: str,
        reset_answer: bool,
        now: datetime,
    ) -> SavedQuestionModel | None:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).update_question(
                question_id, question=question, reset_answer=reset_answer, now=now
            )

    async def delete(self, question_id: int) -> bool:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).delete(question_id)

    async def record_ask(
        self,
        question_id: int,
        *,
        answer: str | None,
        citations: list[str],
        conversation_id: int | None,
        run_status: str,
        error_code: str | None,
        error_detail: str | None,
        now: datetime,
    ) -> SavedQuestionModel | None:
        async with self.database.user_session(self.user_id, self.role) as session:
            return await SavedQuestionRepository(session, user_id=self.user_id).record_ask(
                question_id,
                answer=answer,
                citations=citations,
                conversation_id=conversation_id,
                run_status=run_status,
                error_code=error_code,
                error_detail=error_detail,
                now=now,
            )
