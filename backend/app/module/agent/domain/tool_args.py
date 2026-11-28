"""Validated argument models for every agent tool."""

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.module.agent.domain.calculation_domain import MAX_EXPRESSION_CHARS
from app.shared.companion_action import CompanionAction


class _ToolArgs(BaseModel):
    """Base class: reject unknown model arguments instead of ignoring them."""

    model_config = ConfigDict(extra="forbid")


class _SupersededArgs(_ToolArgs):
    """Accept the legacy ``include_history`` name for ``include_superseded``.

    Conversations frozen before archive-tools-v23 still advertise
    ``include_history``. It meant non-current archive content, not conversation
    history, so new schemas expose the explicit name and the old one is renamed
    here before validation. Sending both is rejected.
    """

    @model_validator(mode="before")
    @classmethod
    def _rename_legacy_flag(cls, data: object) -> object:
        if isinstance(data, dict) and "include_history" in data:
            if "include_superseded" in data:
                raise ValueError("Use include_superseded only, not include_history.")
            renamed = {key: value for key, value in data.items() if key != "include_history"}
            renamed["include_superseded"] = data["include_history"]
            return renamed
        return data


class SearchKnowledgeArgs(_SupersededArgs):
    """Arguments for hybrid archive search."""

    query: str = Field(
        min_length=1,
        max_length=200,
        description="Words or a question to search the archive for.",
    )
    result_number: int = Field(
        default=8,
        ge=1,
        le=20,
        description=(
            "Maximum results for each kind of source (files, memories, summaries). "
            "Past conversation windows are always searched and capped separately."
        ),
    )
    include_superseded: bool = Field(
        default=False,
        description=(
            "Also search older versions of files and superseded or deprecated "
            "memories. It does not control conversation-history results."
        ),
    )


class ReadFileArgs(_ToolArgs):
    """Arguments for a bounded file chunk window."""

    file_id: int = Field(gt=0, description="File id from search_knowledge or read_path.")
    chunk: int = Field(
        default=1,
        ge=1,
        description="1-based number of the chunk at the center of the window.",
    )
    chunk_range: int = Field(
        default=1,
        ge=0,
        le=25,
        description=(
            "How many extra chunks to read on each side of chunk; 0 reads only chunk."
        ),
    )


class ReadTimelineArgs(_SupersededArgs):
    """Arguments for the sparse timeline."""

    year: int = Field(ge=1970, le=2100, description="Year of the last day of the window.")
    month: int = Field(ge=1, le=12, description="Month (1-12) of the last day of the window.")
    day: int = Field(ge=1, le=31, description="Day of month of the last day of the window.")
    day_range: int = Field(
        default=7,
        ge=1,
        le=366,
        description=(
            "Window length in days, ending on and including year-month-day; 1 reads "
            "that day only."
        ),
    )
    include_superseded: bool = Field(
        default=False,
        description="Also list superseded or deprecated memories.",
    )


class ReadPathArgs(_ToolArgs):
    """Arguments for listing one library path."""

    path: str = Field(
        default="/",
        min_length=1,
        max_length=1024,
        description="Folder path to list; '/' is the File Library root.",
    )
    path_depth: int = Field(
        default=2,
        ge=1,
        le=10,
        description="How many folder levels below path to list; 1 lists direct children.",
    )
    fuzzy_search: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Fallback when the exact path is unknown: part of a file path or name to "
            "match under path. Folders are not listed in this mode."
        ),
    )


class ReadMemoryArgs(_ToolArgs):
    """Arguments for reading a memory and its chain."""

    memory_id: int = Field(gt=0, description="Memory id, as in [memory:id].")
    memory_range: int = Field(
        default=2,
        ge=0,
        le=10,
        description=(
            "How many memories to include on each side of this one in time order; "
            "0 reads only this memory."
        ),
    )
    trace_history: bool = Field(
        default=True,
        description=(
            "Include the memories this one replaced (supersedes) and the one that "
            "replaced it (superseded_by)."
        ),
    )


class HistoryMessageArgs(_ToolArgs):
    """Arguments for expanding one past conversation window by entry id."""

    message_id: int = Field(
        gt=0,
        description="Entry id from a history_message search hit, as in [history:id].",
    )
    message_range: int = Field(
        default=1,
        ge=0,
        le=5,
        description=(
            "How many neighbouring messages of the same conversation to include on "
            "each side; 0 reads only this message."
        ),
    )


class SaveMemoryArgs(_ToolArgs):
    """Arguments for a memory write or a direct, replacement-free deprecation."""

    content: str | None = Field(
        default=None,
        min_length=1,
        max_length=8000,
        description=(
            "The memory text to save. Omit it when the call only retires the "
            "memories listed in supersedes."
        ),
    )
    supersedes: list[int] = Field(
        default_factory=list,
        max_length=50,
        description="Ids of existing memories this save replaces or retires.",
    )
    reason: str | None = Field(
        default=None,
        max_length=500,
        description=(
            "Why the memories are being retired. Only valid when content is "
            "omitted; it is stored on each deprecated row."
        ),
    )
    occurred_at: datetime | None = Field(
        default=None,
        description=(
            "When the remembered event happened (ISO 8601), if it is not now. Only "
            "valid with content."
        ),
    )
    user_confirmed: bool = Field(
        default=False,
        description=(
            "Legacy model-supplied hint. It never authorizes a write; the backend "
            "records an explicit human approval before executing save_memory."
        ),
    )

    @model_validator(mode="after")
    def _validate_shape(self) -> "SaveMemoryArgs":
        """Require either new content or an explicit deprecation target."""
        has_content = self.content is not None and bool(self.content.strip())
        if has_content:
            if self.reason is not None:
                raise ValueError(
                    "reason is only allowed when content is omitted (deprecation-only)."
                )
            return self
        if self.content is not None:
            raise ValueError("content must not be blank.")
        if not self.supersedes:
            raise ValueError("Provide content to save a memory, or supersedes ids to deprecate.")
        if self.occurred_at is not None:
            raise ValueError("occurred_at is only allowed when saving content.")
        if self.reason is not None and not self.reason.strip():
            raise ValueError("reason must not be blank when provided.")
        return self


class PresentResourceArgs(_ToolArgs):
    """Arguments for a viewer card."""

    resource_type: Literal["file", "memory"] = Field(
        description="Whether resource_id is a file id or a memory id.",
    )
    resource_id: int = Field(gt=0, description="The file id or memory id to show.")
    chunk: int | None = Field(
        default=None,
        ge=1,
        description="For a file: the 1-based chunk the viewer opens at.",
    )


class CalculateArgs(_ToolArgs):
    """Arguments for one arithmetic expression."""

    expression: str = Field(
        min_length=1,
        max_length=MAX_EXPRESSION_CHARS,
        description=(
            f"One arithmetic expression of at most {MAX_EXPRESSION_CHARS} characters, "
            "for example (120 * 15) / 100."
        ),
    )


class RecallMyMemoriesArgs(_ToolArgs):
    """Arguments for the librarian looking up her own memories."""

    query: str = Field(
        default="",
        max_length=200,
        description=(
            "What to remember. Leave empty to recall what comes to mind next."
        ),
    )
    scope: Literal["story", "said", "all"] = Field(
        default="all",
        description=(
            "story: your own memories and the life stories you wrote for this "
            "person; said: what you and the other librarians said to this person "
            "before; all: both."
        ),
    )
    limit: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Maximum memories to return for each scope.",
    )


MemoryScope = Literal["archive", "self"]
SCOPE_DESCRIPTION = (
    'Whose memory to read. "archive" (the default) reads the person\'s own '
    'archive exactly as without this argument. "self" reads only your own '
    "memories as the librarian: your own life, the world knowledge every "
    "librarian carries, the life stories written for this person, and your own "
    "past replies to them. Self results are your memories, never archive "
    "evidence: they carry no citation labels and must not be cited."
)
# The Archive's calendar, for the self timeline (the first lamp is Year 0; the
# present is Year 212; older years are negative).
ARCHIVE_YEAR_MIN = -5000
ARCHIVE_YEAR_MAX = 5000
SELF_MEMORY_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"


def _scope_field() -> Any:
    return Field(default="archive", description=SCOPE_DESCRIPTION)


class SearchKnowledgeScopedArgs(SearchKnowledgeArgs):
    """Arguments for hybrid search of the archive, or of your own memories."""

    scope: MemoryScope = _scope_field()


class ReadTimelineScopedArgs(ReadTimelineArgs):
    """Arguments for the sparse timeline of the archive, or of your own memories."""

    scope: MemoryScope = _scope_field()
    archive_year_start: int | None = Field(
        default=None,
        ge=ARCHIVE_YEAR_MIN,
        le=ARCHIVE_YEAR_MAX,
        description=(
            "Only with scope self: list your lore from this Archive year on. "
            "Archive years count from the first lamp in the Reading Hall (Year 0); "
            "the present is Year 212 and earlier years are negative. Omit it to "
            "start at the beginning; a cut-off result names the year to continue "
            "from."
        ),
    )

    @model_validator(mode="after")
    def _archive_year_needs_self(self) -> "ReadTimelineScopedArgs":
        if self.archive_year_start is not None and self.scope != "self":
            raise ValueError("archive_year_start is only valid with scope self.")
        return self


class ReadMemoryScopedArgs(ReadMemoryArgs):
    """Arguments for reading one archive memory, or one of your own memories."""

    memory_id: int | str = Field(  # type: ignore[assignment]
        description=(
            "With scope archive: the memory number, as in [memory:id]. With scope "
            "self: the id of one of your own memories exactly as a self result "
            "shows it (for example vellum-012 or world-031)."
        ),
    )
    scope: MemoryScope = _scope_field()

    @model_validator(mode="after")
    def _memory_id_matches_scope(self) -> "ReadMemoryScopedArgs":
        value = self.memory_id
        if self.scope == "archive":
            if isinstance(value, str):
                if not value.strip().isdigit():
                    raise ValueError(
                        "With scope archive, memory_id is a memory number; use scope "
                        "self for one of your own memories."
                    )
                value = int(value.strip())
            if value <= 0:
                raise ValueError("memory_id must be greater than 0.")
            self.memory_id = value
            return self
        text = str(value).strip()
        if not re.fullmatch(SELF_MEMORY_ID_PATTERN, text):
            raise ValueError("With scope self, memory_id is an id shown in a self result.")
        self.memory_id = text
        return self


class HistoryMessageScopedArgs(HistoryMessageArgs):
    """Arguments for reading one past message, or one of your own past replies."""

    scope: MemoryScope = _scope_field()


class CompanionActionArgs(_ToolArgs):
    """Arguments for one visible companion gesture."""

    action: CompanionAction
    note: str | None = Field(
        default=None,
        max_length=80,
        description="Optional short caption shown beside the gesture.",
    )


class PlotFigureArgs(BaseModel):
    """One or more Plotly trace objects plus an optional layout object."""

    model_config = ConfigDict(extra="forbid")

    data: list[dict[str, Any]] = Field(min_length=1, max_length=12)
    layout: dict[str, Any] | None = None


class RenderPlotArgs(_ToolArgs):
    """Arguments for one inline Plotly chart."""

    title: str = Field(
        min_length=1,
        max_length=200,
        description="Chart title shown above the chart.",
    )
    caption: str | None = Field(
        default=None,
        max_length=500,
        description="Optional short note shown under the chart.",
    )
    figure: PlotFigureArgs

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        """Reject a whitespace-only title; the chat UI needs a non-empty label."""
        title = value.strip()
        if not title:
            raise ValueError("title must not be blank.")
        return title


class WebSearchArgs(_ToolArgs):
    """Arguments for one public web search."""

    # max_results is capped at 10 and each domain list at 10 entries: a single
    # search must not flood the context window, and the provider must not receive
    # an oversized filter list. The 400-character query limit is enough to express
    # a query while keeping the model from stuffing a whole private document into
    # the URL or query string.
    query: str = Field(
        min_length=1,
        max_length=400,
        description="Public search terms; never private archive content or personal data.",
    )
    # New conversations mark this field required in the model-facing schema
    # (``ToolSpec.required_fields``). It stays optional here so a conversation
    # frozen on archive-tools-v6 remains valid when it sends only ``query``.
    objective: str = Field(
        default="",
        max_length=4096,
        description=(
            "Goal for this search turn; say which documents should rank first, "
            "which should be excluded, and what specific facts or figures to pull "
            "from them."
        ),
    )
    max_results: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum results to return.",
    )
    search_depth: Literal["basic", "advanced"] = Field(
        default="basic",
        description="advanced searches more thoroughly but is slower and costs more.",
    )
    include_domains: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Only return results from these domains, for example example.org.",
    )
    exclude_domains: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Never return results from these domains.",
    )


class WebFetchArgs(_ToolArgs):
    """Arguments for fetching one server-defined page of a public http(s) URL."""

    # page is the only supported starting point: the service slices pages by a
    # fixed character budget, so the model just moves forward with page=1, 2, ...
    # and never has to compute line numbers or offsets. offset / limit / max_chars
    # are kept for compatibility only: old conversations frozen at
    # archive-tools-v4 (url + max_chars) and archive-tools-v5 (offset / limit /
    # page) still send these parameters and must keep passing validation;
    # SkipJsonSchema keeps the model-facing schema limited to url and page for new
    # conversations. Page mode ignores max_chars and limit.
    # The URL length cap matches WebUrlSafety's 1-2048.
    url: str = Field(
        min_length=1,
        max_length=2048,
        description="Public http(s) URL to fetch.",
    )
    page: int = Field(
        default=1,
        ge=1,
        description=(
            "1-based page of the extracted text; use next_page from the previous "
            "result to continue."
        ),
    )
    offset: SkipJsonSchema[int | None] = Field(default=None, ge=1)
    limit: SkipJsonSchema[int | None] = Field(default=None, ge=1, le=2_000)
    max_chars: SkipJsonSchema[int | None] = Field(default=None, ge=1_000, le=20_000)

    @model_validator(mode="before")
    @classmethod
    def _drop_null_page(cls, data: object) -> object:
        """Treat a legacy explicit ``page=null`` as an omitted page.

        The v5 schema allowed ``page: null``; frozen conversations may still
        send it together with ``offset``. Dropping it here keeps that payload
        valid while the new model-facing schema stays a plain integer.
        """
        if isinstance(data, dict) and data.get("page") is None:
            return {key: value for key, value in data.items() if key != "page"}
        return data

    @model_validator(mode="after")
    def _validate_start(self) -> "WebFetchArgs":
        """Reject two explicit start positions in one call.

        ``model_fields_set`` distinguishes an explicit ``offset`` from its
        default, so ``{"page": 2}`` is valid while ``{"offset": 1, "page": 2}``
        is a validation error. A legacy call with only ``offset`` or only
        ``max_chars`` remains valid.
        """
        if "offset" in self.model_fields_set and "page" in self.model_fields_set:
            raise ValueError("Use either offset or page, not both.")
        return self
