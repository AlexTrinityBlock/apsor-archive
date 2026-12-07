"""Schemas for memories, summaries, and their traceability graph."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.shared.memory_limits import MEMORY_CONTENT_MAX_CHARS

MemoryStatus = Literal["active", "deprecated"]
MemorySource = Literal["manual", "ai", "import"]
# ``user``: the person's archive. ``agent``: the account's own agent memories.
# ``story``: a global, read-only story memory of the librarians.
MemorySubject = Literal["user", "agent", "story", "life_story"]
# The pools the memory API reads and writes; ``agent`` lists the agent's own
# memories together with the story memories of the account's story language.
MemoryPool = Literal["user", "agent"]
SummaryGenerator = Literal["deepseek", "extractive"]


class MemorySchema(BaseModel):
    """A memory as returned by the API."""

    model_config = ConfigDict(frozen=True)

    memory_id: int
    title: str
    content: str
    status: MemoryStatus
    update_time: datetime
    supersedes_ids: list[int]
    superseded_by_id: int | None
    deprecated_at: datetime | None
    deprecated_reason: str | None
    source: MemorySource
    created_at: datetime
    deleted_at: datetime | None
    subject: MemorySubject = "user"
    # A story memory is read-only for everyone but root's central story editor;
    # the UI hides edit and retire controls for it.
    is_story: bool = False
    # A life story a librarian wrote for this account: read-only for the
    # account and its agent.
    is_life_story: bool = False
    story_locale: str | None = None


class MemoryCreateSchema(BaseModel):
    """The save_memory tool payload."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MEMORY_CONTENT_MAX_CHARS)
    supersedes: list[int] = Field(default_factory=list, max_length=50)
    occurred_at: datetime | None = None
    source: MemorySource = "manual"


class MemoryUpdateSchema(BaseModel):
    """Replace the content of one existing memory."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=MEMORY_CONTENT_MAX_CHARS)


class MemoryDeprecateSchema(BaseModel):
    """Retire one memory without recording a replacement."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class SummarySchema(BaseModel):
    """A periodic summary over a memory window."""

    model_config = ConfigDict(frozen=True)

    memory_summary_id: int
    content: str
    period_start: datetime
    period_end: datetime
    memory_count: int
    source_memory_ids: list[int]
    themes: list[str]
    generator: SummaryGenerator
    model: str | None
    created_at: datetime


class MemorySaveSchema(BaseModel):
    """The result of save_memory, including superseded rows and any new summary."""

    model_config = ConfigDict(frozen=True)

    memory: MemorySchema
    deprecated: list[MemorySchema]
    summary: SummarySchema | None


class MemoryReadSchema(BaseModel):
    """The read_memory tool result."""

    model_config = ConfigDict(frozen=True)

    target: MemorySchema
    neighbors_before: list[MemorySchema]
    neighbors_after: list[MemorySchema]
    supersedes: list[MemorySchema]
    superseded_by: MemorySchema | None
    chain: list[MemorySchema]


class SummaryCreateSchema(BaseModel):
    """Create a summary for an explicit set of memories or a period."""

    model_config = ConfigDict(extra="forbid")

    period_start: datetime | None = None
    period_end: datetime | None = None
    memory_ids: list[int] = Field(default_factory=list, max_length=500)
    force: bool = False


RelatedReason = Literal["similar", "keyword", "summary", "nearby"]


class RelatedMemorySchema(BaseModel):
    """One memory related to a source memory or file."""

    model_config = ConfigDict(frozen=True)

    memory: MemorySchema
    score: float
    reasons: list[RelatedReason]
    shared_summary_ids: list[int]


class RelatedMemoriesSchema(BaseModel):
    """Memories ranked by similarity, shared keywords, and shared summaries."""

    model_config = ConfigDict(frozen=True)

    source_kind: Literal["memory", "file"]
    source_id: int
    similarity_available: bool
    resources: list[RelatedMemorySchema]
