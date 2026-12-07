"""Move the retired temporary chat images into their owners' archives, once.

The migration that retired ``agent_chat_attachment`` copied every image that
was still stored into the ``chat_upload_backfill`` ledger. The worker runs
this backfill at start until no row is left to move. For each row, inside
its owner's own session:

1. the old object is read (a missing object marks the row ``missing``: the
   transcript keeps its "no longer available" note);
2. the bytes are saved as an ordinary chat upload in the owner's chat-upload
   folder (the normal upload path: storage, a durable ingest job, a reserved
   file id) and the image rendition the model will see is computed;
3. every transcript entry that named the image is rewritten to name the file,
   and the row becomes ``moved`` with its file id, in the same transaction.

Only after that commit is the old object deleted and the row marked ``done``.
Every step is idempotent: a crash before the commit leaves the row
``pending`` (at worst an unreferenced copy of the bytes in storage), and a
crash after it leaves ``moved``, which only repeats the deletion. A move that
keeps failing ends ``failed`` after ``BACKFILL_MAX_ATTEMPTS``, and so does an
old object that cannot be deleted (a ``failed`` row with a ``file_id`` was
moved; only its old object stays in storage).
"""

import asyncio
import hashlib
import logging
from collections import Counter

from app.infrastructure.database.session import Database
from app.infrastructure.files.storage_errors import StorageObjectMissingError
from app.module.agent.domain.chat_file_domain import ChatFile, legacy_image_file_name
from app.module.agent.domain.tool_image_domain import RENDITIONS, ToolImageRef
from app.module.agent.model.chat_upload_backfill_model import (
    BACKFILL_DONE,
    BACKFILL_FAILED,
    BACKFILL_MAX_ATTEMPTS,
    BACKFILL_MISSING,
    BACKFILL_MOVED,
    BACKFILL_PENDING,
)
from app.module.agent.protocol.chat_upload_backfill_protocol import (
    BackfillDiscovery,
    BackfillLedgerFactory,
    BackfillStorageProtocol,
    ChatUploadImporterFactory,
)
from app.module.agent.service.tool_image_service import (
    ToolImageRenderError,
    render_tool_image,
)
from app.shared.time import utcnow

logger = logging.getLogger(__name__)

_ROLE_USER = "user"
_RETRY_SECONDS = 300.0


class ChatUploadBackfill:
    """Drain the ``chat_upload_backfill`` ledger in bounded batches."""

    def __init__(
        self,
        *,
        database: Database,
        storage: BackfillStorageProtocol,
        importer_factory: ChatUploadImporterFactory,
        ledger_factory: BackfillLedgerFactory,
        discover: BackfillDiscovery,
        batch_size: int = 100,
    ) -> None:
        self.database = database
        self.ledger_factory = ledger_factory
        self.discover = discover
        self.storage = storage
        self.importer_factory = importer_factory
        self.batch_size = max(1, batch_size)

    async def run_once(self) -> Counter[str]:
        """Handle every open row once; return how many ended in each status."""
        outcomes: Counter[str] = Counter()
        after_id = 0
        while True:
            refs = await self.discover(after_id, self.batch_size)
            if not refs:
                break
            for row_id, user_id in refs:
                after_id = row_id
                outcomes[await self._handle(row_id, user_id)] += 1
        if outcomes:
            logger.info("chat upload backfill %s", dict(sorted(outcomes.items())))
        return outcomes

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Run at start, and again later only while a row still waits for a retry."""
        while stop_event is None or not stop_event.is_set():
            try:
                outcomes = await self.run_once()
            except Exception:
                logger.exception("chat upload backfill failed")
                outcomes = Counter({BACKFILL_PENDING: 1})
            if not (outcomes[BACKFILL_PENDING] or outcomes[BACKFILL_MOVED]):
                return
            if stop_event is None:
                await asyncio.sleep(_RETRY_SECONDS)
                continue
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=_RETRY_SECONDS)
            except TimeoutError:
                pass

    async def _handle(self, row_id: int, user_id: int) -> str:
        try:
            status, old_object = await self._move(row_id, user_id)
        except Exception as exc:
            logger.warning(
                "chat upload backfill could not move row_id=%s reason=%s",
                row_id,
                type(exc).__name__,
            )
            return await self._record_failure(
                row_id, user_id, type(exc).__name__, expected=BACKFILL_PENDING
            )
        if old_object is None:
            return status
        key, backend = old_object
        try:
            await self.storage.delete(key, backend=backend)
        except (StorageObjectMissingError, FileNotFoundError):
            pass
        except Exception as exc:
            logger.warning(
                "chat upload backfill could not delete the old object row_id=%s reason=%s",
                row_id,
                type(exc).__name__,
            )
            return await self._record_failure(
                row_id, user_id, type(exc).__name__, expected=BACKFILL_MOVED
            )
        async with self.database.user_session(user_id, _ROLE_USER) as session:
            row = await self.ledger_factory(session, user_id).lock(row_id)
            if row is not None and row.status == BACKFILL_MOVED:
                row.status = BACKFILL_DONE
                row.updated_at = utcnow()
        return BACKFILL_DONE

    async def _move(self, row_id: int, user_id: int) -> tuple[str, tuple[str, str] | None]:
        """Move one row in its owner's session; return its status and the old object."""
        async with self.database.user_session(user_id, _ROLE_USER) as session:
            repository = self.ledger_factory(session, user_id)
            row = await repository.lock(row_id)
            if row is None:
                return BACKFILL_PENDING, None
            if row.status == BACKFILL_MOVED:
                return BACKFILL_MOVED, (row.storage_key, row.storage_backend)
            if row.status != BACKFILL_PENDING:
                return row.status, None
            try:
                data = await self.storage.read(row.storage_key, backend=row.storage_backend)
            except (StorageObjectMissingError, FileNotFoundError):
                row.status = BACKFILL_MISSING
                row.updated_at = utcnow()
                return BACKFILL_MISSING, None
            file_name = legacy_image_file_name(row.file_name, row.mime_type)
            importer = await self.importer_factory(session, user_id)
            file_id = await importer.upload_bytes(
                file_name=file_name,
                data=data,
                mime_type=row.mime_type,
            )
            ref = await _image_ref(file_id, data)
            item = ChatFile(
                file_id=file_id,
                file_name=file_name,
                mime_type=row.mime_type,
                size_bytes=len(data),
                image_ref=ref,
            ).to_entry_data()
            await repository.rewrite_entries(row.id, item)
            row.file_id = file_id
            row.status = BACKFILL_MOVED
            # Deleting the old object gets its own budget of attempts.
            row.attempts = 0
            row.error_code = None
            row.updated_at = utcnow()
            return BACKFILL_MOVED, (row.storage_key, row.storage_backend)

    async def _record_failure(
        self,
        row_id: int,
        user_id: int,
        code: str,
        *,
        expected: str,
    ) -> str:
        """Count one failed move (``pending``) or old-object delete (``moved``).

        After ``BACKFILL_MAX_ATTEMPTS`` the row is ``failed``. A ``failed`` row
        with a ``file_id`` was moved, but its old object could not be deleted.
        """
        async with self.database.user_session(user_id, _ROLE_USER) as session:
            row = await self.ledger_factory(session, user_id).lock(row_id)
            if row is None or row.status != expected:
                return BACKFILL_PENDING
            row.attempts += 1
            row.error_code = code[:64]
            row.updated_at = utcnow()
            if row.attempts >= BACKFILL_MAX_ATTEMPTS:
                row.status = BACKFILL_FAILED
            return str(row.status)


async def _image_ref(file_id: int, data: bytes) -> ToolImageRef | None:
    """The rendition the model sees, as a chat upload sent to a vision model gets.

    The retired images were always shown to the model, so a moved one keeps
    its image; one that no longer decodes keeps only its text line.
    """
    try:
        rendered = await asyncio.to_thread(render_tool_image, data, RENDITIONS["upload"])
    except ToolImageRenderError:
        return None
    return ToolImageRef(
        file_id=file_id,
        variant="upload",
        source="original",
        source_sha256=hashlib.sha256(data).hexdigest(),
        mime_type=rendered.mime_type,
        width=rendered.width,
        height=rendered.height,
        size_bytes=len(rendered.data),
        sha256=rendered.sha256,
    )


__all__ = ["ChatUploadBackfill"]
