"""Validated argument models for every agent tool."""

import json
import re
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from app.module.agent.domain.calculation_domain import MAX_EXPRESSION_CHARS
from app.module.agent.domain.schedule_domain import (
    INSTRUCTION_HARD_MAX_CHARS,
    MAX_NAME_CHARS,
    MAX_TIME_ZONE_CHARS,
    MIN_INTERVAL_MINUTES,
)
from app.shared.companion_action import CompanionAction
from app.shared.file_grep import (
    GREP_MAX_CHARS,
    GREP_MAX_MATCHES,
    GREP_MIN_CHARS,
    parse_grep_terms,
)
from app.shared.memory_limits import MEMORY_CONTENT_MAX_CHARS
from app.shared.text.read_slice import (
    MEMORY_WALK_MAX,
    OFFSET_CHUNK_CONFLICT,
    READ_MAX_CHARS,
)
from app.shared.text_edit_limits import TEXT_EDIT_ARG_MAX_CHARS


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
    # Omitted means the default: the archive's configured number of file
    # passages (archive-tools-v28+) and 8 memories and summaries. The schema
    # text never states the number, so changing the setting never changes the
    # frozen tool catalog.
    result_number: int | None = Field(
        default=None,
        ge=1,
        description="Maximum results per kind of source; omit for the archive's defaults.",
    )
    include_superseded: bool = Field(
        default=False,
        description=(
            "Also search older versions of files and superseded or deprecated "
            "memories. It does not control conversation-history results."
        ),
    )


class ReadFileArgs(_ToolArgs):
    """Arguments for reading one file's text, or grepping it.

    The read is one contiguous slice of the file's text: from ``offset``,
    from the first character of ``chunk``, or from the first chunk of
    ``page``, at most ``show_char_length`` characters. At most one place is
    given (none means chunk 1); ``grep`` lists matches instead and takes no
    place and no length. Every conflict is an error with its own code, never
    a silent preference.
    """

    file_id: int = Field(gt=0, description="File id, as in file:<id>.")
    offset: int | None = Field(
        default=None,
        description=(
            "0-based character offset to start reading at (negative reads from 0). "
            "Not with chunk, page, or grep."
        ),
    )
    chunk: int | None = Field(
        default=None,
        ge=1,
        description=(
            "1-based chunk, as in [file:id#chunk]: read from its first character. "
            "Not with offset, page, or grep."
        ),
    )
    show_char_length: int | None = Field(
        default=None,
        ge=1,
        description=(
            f"Characters to read, {READ_MAX_CHARS} by default and at most "
            f"{READ_MAX_CHARS} (larger is clamped). Not with grep."
        ),
    )
    grep: str | None = Field(
        default=None,
        min_length=GREP_MIN_CHARS,
        max_length=GREP_MAX_CHARS,
        description=(
            "Find text in this file instead of reading: literal, case-insensitive "
            "terms, space-separated and OR'd (at most 8); quote a phrase to keep it "
            f'whole, as in "plum tree". Lists at most {GREP_MAX_MATCHES} matching '
            "chunks. Not with offset, chunk, page, or show_char_length."
        ),
    )
    read_image: bool = Field(
        default=False,
        description=(
            "Image file (.jpg, .jpeg, .png, .webp): true attaches the picture "
            "itself instead of a small thumbnail; SVG: also a rendering. Each "
            "attached picture adds to the context."
        ),
    )
    page: int | None = Field(
        default=None,
        ge=1,
        description=(
            "1-based page of the original document (PDF page, PPTX slide, DOCX "
            "page) to read from. Not with offset, chunk, or grep."
        ),
    )
    show_user_file: bool = Field(
        default=False,
        description="Also show the file to the user as a viewer card.",
    )

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if self.grep is not None:
            if self.offset is not None or self.chunk is not None or self.page is not None:
                raise PydanticCustomError(
                    "grep_place_conflict",
                    "grep lists matches and takes no offset, chunk, or page. Grep "
                    "first, then read a match with offset (its offset_start).",
                )
            if self.show_char_length is not None:
                raise PydanticCustomError(
                    "grep_show_char_length_conflict",
                    "grep returns match snippets, not a read, so show_char_length "
                    "does not apply. Drop it, or read a match with offset and "
                    "show_char_length.",
                )
        if self.offset is not None and self.chunk is not None:
            raise PydanticCustomError(
                "offset_chunk_conflict",
                OFFSET_CHUNK_CONFLICT,
            )
        if self.page is not None and self.offset is not None:
            raise PydanticCustomError(
                "page_offset_conflict",
                "Pass page or offset, not both. page starts at that page's first "
                "chunk; the result gives its offset_start, so read on with offset "
                "alone.",
            )
        if self.page is not None and self.chunk is not None:
            raise PydanticCustomError(
                "page_chunk_conflict",
                "Pass page or chunk, not both: each one says where the read starts.",
            )
        return self

    @field_validator("grep")
    @classmethod
    def _grep_has_text(cls, value: str | None) -> str | None:
        if value is not None and not parse_grep_terms(value):
            raise ValueError(
                f"grep needs at least one term of {GREP_MIN_CHARS} or more characters."
            )
        return value

    @property
    def read_length(self) -> int:
        """The requested length, ``READ_MAX_CHARS`` when omitted."""
        return self.show_char_length if self.show_char_length is not None else READ_MAX_CHARS


class ReadTimelineArgs(_SupersededArgs):
    """Arguments for the timeline: one whole day, or a sampled range."""

    year: int = Field(ge=1970, le=2100, description="Year of the last day of the window.")
    month: int = Field(ge=1, le=12, description="Month (1-12) of the last day of the window.")
    day: int = Field(ge=1, le=31, description="Day of month of the last day of the window.")
    day_range: int = Field(
        default=7,
        ge=1,
        le=366,
        description="Window length in days, ending on year-month-day; 1 reads that whole day.",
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
        description="Folder levels below path to list; 1 lists direct children.",
    )
    fuzzy_search: str | None = Field(
        default=None,
        max_length=128,
        description="Part of a file path or name to match under path (files only).",
    )


# The retired life story id (g-12). Life stories are memories now, read by
# their memory id; an old ref is answered, never translated at runtime.
LIFE_STORY_REF = re.compile(r"g-[0-9]+")
LEGACY_REF_HINT = (
    "{ref} is a retired life story id. Life stories are memories now, with "
    "integer ids (kind life_story): find it with search_knowledge or "
    "read_timeline (scope self) and read it with read_memory."
)


def legacy_ref_error(value: object) -> PydanticCustomError | None:
    """Return the ``legacy_ref_unmapped`` error for a retired ``g-N`` id, else ``None``."""
    if isinstance(value, str) and LIFE_STORY_REF.fullmatch(value.strip()):
        return PydanticCustomError(
            "legacy_ref_unmapped",
            "{detail}",
            {"detail": LEGACY_REF_HINT.format(ref=json.dumps(value.strip()))},
        )
    return None


class ReadMemoryArgs(_ToolArgs):
    """Arguments for reading a memory, its neighbours, and its chain."""

    memory_id: int = Field(gt=0, description="Memory id, as in [memory:id].")
    offset: int = Field(
        default=0,
        description=(
            "0-based character offset into this memory only (neighbours start at "
            "0); negative reads from 0."
        ),
    )
    show_char_length: int = Field(
        default=READ_MAX_CHARS,
        ge=1,
        description=(
            f"Characters of each memory, {READ_MAX_CHARS} by default and at most "
            f"{READ_MAX_CHARS} (larger is clamped)."
        ),
    )
    memory_walk: int = Field(
        default=0,
        ge=-MEMORY_WALK_MAX,
        le=MEMORY_WALK_MAX,
        description=(
            f"Neighbours in time order, -{MEMORY_WALK_MAX} to {MEMORY_WALK_MAX}: "
            "negative that many earlier, positive that many newer, 0 none; both "
            "sides take two calls."
        ),
    )
    trace_history: bool = Field(
        default=True,
        description="Include the memories it replaced and the one that replaced it.",
    )
    show_user_memory: bool = Field(
        default=False,
        description="Also show this memory to the user as a viewer card.",
    )

    @field_validator("memory_id", mode="before")
    @classmethod
    def _memory_id_is_an_integer(cls, value: object) -> object:
        # Refused before coercion: "12" or true would otherwise read memory 12
        # or memory 1.
        legacy = legacy_ref_error(value)
        if legacy is not None:
            raise legacy
        if type(value) is not int:
            raise PydanticCustomError(
                "memory_id_type_error",
                "{detail}",
                {"detail": memory_id_type_detail(value)},
            )
        return value

    @property
    def walk_before(self) -> int:
        """How many earlier neighbours ``memory_walk`` asks for."""
        return max(0, -self.memory_walk)

    @property
    def walk_after(self) -> int:
        """How many newer neighbours ``memory_walk`` asks for."""
        return max(0, self.memory_walk)


def memory_id_type_detail(value: object) -> str:
    """Why ``value`` is not a memory id, and what to pass instead."""
    shown = json.dumps(value, ensure_ascii=False, default=str)[:80]
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return f"must be a JSON integer, not the string {shown}: pass memory_id={int(text)}."
    if isinstance(value, bool):
        return f"must be an integer memory id, not the boolean {shown}."
    return f"must be an integer memory id, not {shown}."


class ReadSummaryArgs(_ToolArgs):
    """Arguments for reading one whole periodic summary."""

    summary_id: int = Field(gt=0, description="Summary id, as in a summary search hit.")


class HistoryMessageArgs(_ToolArgs):
    """Arguments for reading one past message by entry id, or grepping them all."""

    message_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Entry id from a history hit or a grep match, as in [history:id]. "
            "Omit it when passing grep."
        ),
    )
    message_range: int = Field(
        default=1,
        ge=0,
        le=5,
        description="Neighbouring messages on each side; 0 reads only this message.",
    )
    grep: str | None = Field(
        default=None,
        min_length=GREP_MIN_CHARS,
        max_length=GREP_MAX_CHARS,
        description=(
            "Find messages instead of reading one; terms as in read_file grep. "
            f"Lists at most {GREP_MAX_MATCHES}. Not with message_id."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _message_id_is_an_integer(cls, data: object) -> object:
        # Refused before coercion in every scope, as read_memory's memory_id
        # is: "12" or true would otherwise read entry 12 or entry 1.
        if not isinstance(data, dict):
            return data
        value = data.get("message_id")
        if value is None:
            return data
        legacy = legacy_ref_error(value)
        if legacy is not None:
            raise legacy
        if type(value) is not int:
            shown = json.dumps(value, ensure_ascii=False, default=str)[:80]
            raise ValueError(
                "message_id must be a JSON integer (an entry id, or with scope self "
                f"the number of one of your own past replies), not {shown}."
            )
        return data

    @field_validator("grep")
    @classmethod
    def _grep_has_text(cls, value: str | None) -> str | None:
        if value is not None and not parse_grep_terms(value):
            raise ValueError(
                f"grep needs at least one term of {GREP_MIN_CHARS} or more characters."
            )
        return value

    @model_validator(mode="after")
    def _one_mode(self) -> "HistoryMessageArgs":
        if (self.message_id is None) == (self.grep is None):
            raise ValueError(
                "Pass exactly one of message_id (read one message) or grep (find messages)."
            )
        return self


class SaveMemoryArgs(_ToolArgs):
    """Arguments for a memory write or a direct, replacement-free deprecation."""

    content: str | None = Field(
        default=None,
        min_length=1,
        max_length=MEMORY_CONTENT_MAX_CHARS,
        description="The memory text. Omit it to only retire the supersedes ids.",
    )
    supersedes: list[int] = Field(
        default_factory=list,
        max_length=50,
        description="Ids of memories this save replaces or retires.",
    )
    reason: str | None = Field(
        default=None,
        max_length=500,
        description="Why the memories are retired; only without content.",
    )
    occurred_at: datetime | None = Field(
        default=None,
        description="When the event happened (ISO 8601), if not now; only with content.",
    )
    user_confirmed: bool = Field(
        default=False,
        description="Legacy hint; it never authorizes a write.",
    )
    subject: Literal["user", "agent"] = Field(
        default="user",
        description=(
            '"user" (default): the person\'s archive, only on their explicit '
            'request. "agent": your own private memory, written freely (numbers '
            'from scope "self" results).'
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


class TextEditArgs(_ToolArgs):
    """Arguments for editing one existing plain-text file, or creating a new one.

    Exactly one of ``file_id`` (edit that file) or ``path`` (create a new
    file). Calls stored before file ids existed name an existing file by
    ``path``; they still validate, and the tool refuses them with the file's
    id unless an approval made at that time is being resumed.
    """

    file_id: int | None = Field(
        default=None,
        gt=0,
        description="Id of the current version of the file to edit. Not with path.",
    )
    path: str | None = Field(
        default=None,
        min_length=2,
        max_length=1024,
        description=(
            "Only to create a new file: its full path, such as /Notes/plan.md "
            "(missing folders are created). Not with file_id."
        ),
    )
    old_str: str = Field(
        default="",
        max_length=TEXT_EDIT_ARG_MAX_CHARS,
        description=(
            "With file_id: the exact text to replace, occurring exactly once. Empty with path."
        ),
    )
    new_str: str = Field(
        max_length=TEXT_EDIT_ARG_MAX_CHARS,
        description="The replacement, or a new file's whole content; empty deletes old_str.",
    )

    @field_validator("file_id", mode="before")
    @classmethod
    def _file_id_is_a_number(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("file_id must be a file id number such as 123, not true or false.")
        return value

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.file_id is None) == (self.path is None):
            raise ValueError(
                "Pass exactly one of file_id (edit an existing file) or path (create a new file)."
            )
        return self


class DownloadUrlArgs(_ToolArgs):
    """Arguments for downloading one public URL into the File Library."""

    url: str = Field(
        min_length=1,
        max_length=2048,
        description="Public http(s) URL of the file to download.",
    )
    folder: str | None = Field(
        default=None,
        min_length=1,
        max_length=1024,
        description=(
            "File Library folder to save it in, such as /Papers (missing folders are "
            "created). Default /Downloads."
        ),
    )
    file_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=240,
        description=(
            "Name with its extension, such as report.pdf. Default: the server's name, "
            "else the URL's last segment; a taken name gets a number."
        ),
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
        description=("What to remember. Leave empty to recall what comes to mind next."),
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
    '"archive" (default): the person\'s archive. "self": your own memory, as '
    "search_knowledge describes it; never cited."
)
# The Archive's calendar, for the archive-tools-v24 self timeline (the first
# lamp is Year 0; the present is Year 212; older years are negative).
ARCHIVE_YEAR_MIN = -5000
ARCHIVE_YEAR_MAX = 5000
SELF_TIMELINE_MAX_PAGE = 100


def _scope_field() -> Any:
    return Field(default="archive", description=SCOPE_DESCRIPTION)


class SearchKnowledgeScopedArgs(SearchKnowledgeArgs):
    """Arguments for hybrid search of the archive, or of your own memories."""

    scope: MemoryScope = _scope_field()
    include_superseded: bool = Field(
        default=False,
        description=(
            "Archive only (ignored with scope self): also search old file versions "
            "and retired memories."
        ),
    )


class ReadTimelineScopedArgs(ReadTimelineArgs):
    """Arguments for the timeline of the archive, or of your own memories."""

    scope: MemoryScope = _scope_field()
    include_superseded: bool = Field(
        default=False,
        description="Archive only (ignored with scope self): also list retired memories.",
    )
    page: int | None = Field(
        default=None,
        ge=1,
        le=SELF_TIMELINE_MAX_PAGE,
        description=(
            "Page to read, 1 by default. Scope archive: only with day_range=1. "
            "Scope self: a page of your memories."
        ),
    )
    # The archive-tools-v24 self timeline paged by Archive year. It is no longer
    # offered, but conversations frozen on v24 still send it.
    archive_year_start: SkipJsonSchema[int | None] = Field(
        default=None,
        ge=ARCHIVE_YEAR_MIN,
        le=ARCHIVE_YEAR_MAX,
    )

    @model_validator(mode="after")
    def _self_only_fields(self) -> "ReadTimelineScopedArgs":
        if self.scope != "self" and self.archive_year_start is not None:
            raise ValueError("archive_year_start is only valid with scope self.")
        if self.scope != "self" and self.page is not None and self.day_range != 1:
            raise ValueError(
                "page with scope archive reads a whole day: pass day_range=1. A longer "
                "range is a sampled overview with no pages."
            )
        return self


class ReadMemoryScopedArgs(ReadMemoryArgs):
    """Arguments for reading one archive memory, or one of your own memories."""

    memory_id: int = Field(
        gt=0,
        description=(
            "Integer memory id, as in [memory:id]; with scope self, the number a self result shows."
        ),
    )
    scope: MemoryScope = _scope_field()


class HistoryMessageScopedArgs(HistoryMessageArgs):
    """Arguments for reading one past message, or anything of your own."""

    message_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Integer entry id, as in [history:id]; with scope self, the number of "
            "one of your past replies. Not with grep."
        ),
    )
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
            "Goal of this search: what should rank first, what to exclude, and which facts to pull."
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
        description="1-based page of the extracted text; read on page by page.",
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


# Server ids are the MCP Library slugs; tool names follow the MCP specification.
MCP_SERVER_PATTERN = r"^[a-z0-9_-]{1,32}$"
MCP_TOOL_PATTERN = r"^[A-Za-z0-9_.-]{1,128}$"
MCP_ARGUMENTS_MAX_CHARS = 32_000


def _bounded_mcp_arguments(value: dict[str, Any]) -> dict[str, Any]:
    size = len(json.dumps(value, ensure_ascii=False, default=str))
    if size > MCP_ARGUMENTS_MAX_CHARS:
        raise ValueError(
            f"arguments are {size} characters as JSON; the maximum is {MCP_ARGUMENTS_MAX_CHARS}"
        )
    return value


class McpToolsArgs(_ToolArgs):
    """Arguments of the retired ``mcp_tools``, an alias of ``mcp(list_tools=true)``."""

    server: str | None = Field(
        default=None,
        pattern=MCP_SERVER_PATTERN,
        description="Short id of one MCP server, as mcp_tools lists it; omit for every server.",
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Words that filter the list by tool name or description.",
    )
    tool: str | None = Field(
        default=None,
        pattern=MCP_TOOL_PATTERN,
        description=(
            "Exact name of one tool: returns its full description and input_schema "
            "instead of the list. Give server too when several servers have the name."
        ),
    )


class McpCallArgs(_ToolArgs):
    """Arguments of the retired ``mcp_call``, an alias of ``mcp(server, tool, arguments)``."""

    server: str = Field(
        pattern=MCP_SERVER_PATTERN,
        description="Short id of the MCP server, exactly as mcp_tools lists it.",
    )
    tool: str = Field(
        pattern=MCP_TOOL_PATTERN,
        description="Name of the tool on that server, exactly as mcp_tools lists it.",
    )
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="The tool's arguments as one JSON object that matches its input_schema.",
    )

    @field_validator("arguments")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _bounded_mcp_arguments(value)


class McpArgs(_ToolArgs):
    """Arguments for the single MCP tool (archive-tools-v35).

    ``list_tools=true`` lists (optionally one server, or one tool's full
    definition); otherwise ``server`` and ``tool`` name the tool to run with
    ``arguments``. Listing with arguments, or running without server and
    tool, is a validation error the model can act on.
    """

    list_tools: bool = Field(
        default=False,
        description=(
            "true lists servers and tools instead of running one; with server, one "
            "server; with tool too, that tool's full definition."
        ),
    )
    server: str | None = Field(
        default=None,
        pattern=MCP_SERVER_PATTERN,
        description="Server id as listed; required to run a tool.",
    )
    tool: str | None = Field(
        default=None,
        pattern=MCP_TOOL_PATTERN,
        description="Tool name as listed: the tool to run, or to read with list_tools.",
    )
    arguments: dict[str, Any] | None = Field(
        default=None,
        description="The tool's arguments, matching the tool's schema; not when listing.",
    )

    @field_validator("arguments")
    @classmethod
    def _bounded(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else _bounded_mcp_arguments(value)

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        if self.list_tools:
            if self.arguments:
                raise ValueError(
                    "list_tools=true only lists tools; leave out arguments, or set "
                    "list_tools to false to run a tool"
                )
            return self
        missing = [name for name in ("server", "tool") if getattr(self, name) is None]
        if missing:
            raise ValueError(
                "to run a tool pass both server and tool (missing: "
                + ", ".join(missing)
                + "); to see the servers and tools, pass list_tools=true"
            )
        return self


TRASH_ID_PATTERN = r"^[Ff]?[1-9][0-9]{0,18}$"
_TRASH_FIELDS: dict[str, frozenset[str]] = {
    "delete": frozenset({"path", "file_id"}),
    "list": frozenset({"path"}),
    "search": frozenset({"query", "path"}),
    "restore": frozenset({"id"}),
}


class TrashArgs(_ToolArgs):
    """Arguments for the paper basket tool (archive-tools-v34)."""

    action: Literal["delete", "list", "search", "restore"] = Field(
        description=(
            "delete: file_id or path. list: path. search: query, optional path. restore: id."
        ),
    )
    file_id: int | None = Field(
        default=None,
        gt=0,
        description="delete: one file's id. Not with path.",
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=1024,
        description=(
            "delete: a folder, with everything in it (a file goes by file_id). "
            "list: the original folder, '/' by default; a deleted folder's path "
            "lists inside it. search: only below this folder."
        ),
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="search: text in file and folder names, case-insensitive.",
    )
    id: str | None = Field(
        default=None,
        pattern=TRASH_ID_PATTERN,
        description=(
            "restore: a deleted folder's id (F7) or a deleted file's id (123), also "
            "one file inside a deleted folder, as listed."
        ),
    )

    @field_validator("id", mode="before")
    @classmethod
    def _id_text(cls, value: object) -> object:
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return value

    @field_validator("file_id", mode="before")
    @classmethod
    def _file_id_is_a_number(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("file_id must be a file id number such as 123, not true or false.")
        return value

    @model_validator(mode="after")
    def _fields_for_action(self) -> Self:
        allowed = _TRASH_FIELDS[self.action]
        given = {
            name for name in ("path", "query", "id", "file_id") if getattr(self, name) is not None
        }
        extra = sorted(given - allowed)
        if extra:
            raise ValueError(f"{', '.join(extra)} is not used by action {self.action!r}.")
        if self.action == "delete" and (self.path is None) == (self.file_id is None):
            raise ValueError(
                "delete needs exactly one of file_id (one file) or path (a folder with "
                "everything in it)."
            )
        if self.action == "search" and self.query is None:
            raise ValueError("search needs query.")
        if self.action == "restore" and self.id is None:
            raise ValueError("restore needs id.")
        return self


class MoveFileDirectoryArgs(_ToolArgs):
    """Arguments for moving one file or one folder tree (archive-tools-v36).

    The source is ``from_path`` (a file or a folder) or ``from_file_id`` (one
    current file), exactly one of them.
    """

    from_path: str | None = Field(
        default=None,
        min_length=1,
        max_length=1024,
        description="Path of the file or folder to move. Not with from_file_id.",
    )
    from_file_id: int | None = Field(
        default=None,
        gt=0,
        description="Instead of from_path: the id of one file to move.",
    )
    to_path: str = Field(
        min_length=1,
        max_length=1024,
        description=(
            "The complete new path, not the target folder: /Inbox/scan.pdf into "
            "/Taxes is /Taxes/scan.pdf. A new last name renames; keep the extension."
        ),
    )

    @field_validator("from_file_id", mode="before")
    @classmethod
    def _file_id_is_a_number(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(
                "from_file_id must be a file id number such as 123, not true or false."
            )
        return value

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.from_path is None) == (self.from_file_id is None):
            raise ValueError(
                "Pass exactly one of from_path (a file or folder) or from_file_id (one file)."
            )
        return self


# The arguments each manage_schedule action takes besides ``action``.
_SCHEDULE_TIMING_FIELDS = frozenset(
    {"recurrence", "time_of_day", "run_date", "weekdays", "interval_minutes", "time_zone"}
)
_SCHEDULE_FIELDS: dict[str, frozenset[str]] = {
    "list": frozenset(),
    "get": frozenset({"schedule_id"}),
    "create": frozenset({"title", "content", "request_mail_calendar_writes"})
    | _SCHEDULE_TIMING_FIELDS,
    "update": frozenset(
        {"schedule_id", "title", "content", "enabled", "request_mail_calendar_writes"}
    )
    | _SCHEDULE_TIMING_FIELDS,
    "delete": frozenset({"schedule_id"}),
}


class ManageScheduleArgs(_ToolArgs):
    """Arguments for the person's schedules (archive-tools-v46).

    Only the shape per action is checked here; the field rules (lengths, the
    time zone, which time fields a recurrence takes, the limit) are the
    Schedules API's own, applied when the call runs.
    """

    action: Literal["list", "get", "create", "update", "delete"] = Field(
        description=(
            "get: schedule_id, the whole schedule (list clips content). create: title, "
            "content, recurrence and its time fields. update: schedule_id and only the "
            "fields to change. delete: schedule_id."
        ),
    )
    schedule_id: int | None = Field(
        default=None, gt=0, description="get, update, delete: the id list shows."
    )
    title: str | None = Field(
        default=None,
        max_length=MAX_NAME_CHARS,
        description="A short name; also its conversation's title.",
    )
    content: str | None = Field(
        default=None,
        max_length=INSTRUCTION_HARD_MAX_CHARS,
        description=(
            "The complete task for each run; nobody is there to answer questions. "
            "update replaces it whole. Its length limit is root's setting; list shows it."
        ),
    )
    recurrence: Literal["daily", "weekdays", "weekly", "interval", "once"] | None = Field(
        default=None,
        description=(
            "daily and weekdays (Mon-Fri) take time_of_day; weekly also weekdays; "
            "interval takes interval_minutes; once runs one time, at run_date and "
            "time_of_day, then switches itself off."
        ),
    )
    time_of_day: str | None = Field(
        default=None, max_length=8, description="Local HH:MM (24-hour)."
    )
    run_date: str | None = Field(
        default=None, max_length=10, description="once only: local date YYYY-MM-DD."
    )
    weekdays: list[int] | None = Field(
        default=None,
        max_length=7,
        description="ISO days, 1 is Monday ... 7 is Sunday.",
    )
    interval_minutes: int | None = Field(
        default=None,
        description=f"Minutes between runs, {MIN_INTERVAL_MINUTES} to 1440.",
    )
    time_zone: str | None = Field(
        default=None,
        max_length=MAX_TIME_ZONE_CHARS,
        description="IANA zone such as Asia/Taipei; omit for the person's own.",
    )
    enabled: bool | None = Field(
        default=None, description="update only: false pauses, true resumes."
    )
    request_mail_calendar_writes: bool | None = Field(
        default=None,
        description=(
            "true asks the person, on one card for the whole request, to let its runs "
            "send or trash mail and change calendar events without asking (nothing is "
            "saved until they decide); false removes those permissions. Ask only when "
            "the task needs them unattended."
        ),
    )

    @field_validator("schedule_id", "interval_minutes", mode="before")
    @classmethod
    def _number_not_bool(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("must be a whole number, not true or false.")
        return value

    @model_validator(mode="after")
    def _fields_for_action(self) -> Self:
        allowed = _SCHEDULE_FIELDS[self.action]
        given = {name for name in ManageScheduleArgs.model_fields if name != "action"}
        given = {name for name in given if getattr(self, name) is not None}
        extra = sorted(given - allowed)
        if extra:
            raise ValueError(f"{', '.join(extra)} is not used by action {self.action!r}.")
        if self.action in {"get", "update", "delete"} and self.schedule_id is None:
            raise ValueError(f"{self.action} needs schedule_id; list shows each schedule's id.")
        if self.action == "create":
            missing = [name for name in ("title", "content", "recurrence") if name not in given]
            if missing:
                raise ValueError(f"create needs {', '.join(missing)}.")
        if self.action == "update" and given == {"schedule_id"}:
            raise ValueError("update needs at least one field to change besides schedule_id.")
        return self
