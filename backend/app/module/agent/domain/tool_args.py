"""Validated argument models for every agent tool."""

import json
import re
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from app.module.agent.domain.calculation_domain import MAX_EXPRESSION_CHARS
from app.shared.companion_action import CompanionAction
from app.shared.file_grep import (
    GREP_MAX_CHARS,
    GREP_MAX_MATCHES,
    GREP_MIN_CHARS,
    parse_grep_terms,
)
from app.shared.memory_limits import MEMORY_CONTENT_MAX_CHARS
from app.shared.text.read_slice import MEMORY_WALK_MAX, READ_MAX_CHARS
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
        description=(
            "Maximum results for each kind of source (files, memories, summaries, "
            "past conversation windows), at most the search's candidate pool; omit "
            "it to use the archive's defaults."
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
    """Arguments for reading one file's text, or grepping it.

    The read is one contiguous slice of the file's text: from ``offset``,
    from the first character of ``chunk``, or from the first chunk of
    ``page``, at most ``show_char_length`` characters. At most one place is
    given (none means chunk 1); ``grep`` lists matches instead and takes no
    place and no length. Every conflict is an error with its own code, never
    a silent preference.
    """

    file_id: int = Field(gt=0, description="File id from search_knowledge or read_path.")
    offset: int | None = Field(
        default=None,
        description=(
            "0-based character index into the file's text to start reading at "
            "(characters, not bytes); a negative value reads from 0. Every read "
            "returns offset_start, offset_end, and next_offset, so continue with "
            "offset=next_offset. Not with chunk, page, or grep."
        ),
    )
    chunk: int | None = Field(
        default=None,
        ge=1,
        description=(
            "1-based chunk number, as in [file:id#chunk]: start reading at that "
            "chunk's first character. Omit offset, chunk, and page to read from "
            "chunk 1. Not with offset, page, or grep."
        ),
    )
    show_char_length: int | None = Field(
        default=None,
        ge=1,
        description=(
            f"How many characters to return, {READ_MAX_CHARS} by default and at "
            f"most {READ_MAX_CHARS} (a larger value is clamped). Not with grep."
        ),
    )
    grep: str | None = Field(
        default=None,
        min_length=GREP_MIN_CHARS,
        max_length=GREP_MAX_CHARS,
        description=(
            "Text to find inside this file instead of reading: literal, "
            "case-insensitive terms (no wildcards or regex). Space-separated terms "
            "are OR'd (at most 8); quote a phrase to keep it whole, as in \"plum "
            'tree". Returns the matching chunks with the terms that hit, a short '
            "snippet, and where each chunk sits in the text (offset_start), at most "
            f"{GREP_MAX_MATCHES}. Not with offset, chunk, page, or show_char_length."
        ),
    )
    read_image: bool = Field(
        default=False,
        description=(
            "For an image file (.jpg, .jpeg, .png, .webp): true attaches the picture "
            "itself, resized, with its indexed text; false (default) returns the "
            "text with a small thumbnail. For an SVG drawing (.svg): true also "
            "renders it and attaches the picture after the usual verbatim text, "
            "with a <render_note>; false returns the text only. Ignored for other "
            "files."
        ),
    )
    page: int | None = Field(
        default=None,
        ge=1,
        description=(
            "1-based page of the original document (PDF page, PPTX slide, DOCX "
            "page): start reading at the first chunk of that page. With "
            "show_user_file=true the user's viewer opens at that page. Not with "
            "offset, chunk, or grep."
        ),
    )
    show_user_file: bool = Field(
        default=False,
        description=(
            "Also show the file to the user as a viewer card (opening where this "
            "read starts), so they can open it."
        ),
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
                "Pass offset or chunk, not both. chunk starts at that chunk's first "
                "character; every result gives its offset_start, so read on with "
                "offset alone.",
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
        description=(
            "Window length in days, ending on and including year-month-day; 1 reads that day only."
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
            "0-based character index into this memory's text to start reading at "
            "(characters, not bytes); a negative value reads from 0. Only this "
            "memory: neighbours always start at 0. Continue a truncated read with "
            "offset=next_offset."
        ),
    )
    show_char_length: int = Field(
        default=READ_MAX_CHARS,
        ge=1,
        description=(
            f"How many characters of each memory to return, {READ_MAX_CHARS} by "
            f"default and at most {READ_MAX_CHARS} (a larger value is clamped). "
            "Each memory says its own total_chars and whether it was truncated."
        ),
    )
    memory_walk: int = Field(
        default=0,
        ge=-MEMORY_WALK_MAX,
        le=MEMORY_WALK_MAX,
        description=(
            "Neighbouring memories in time order: a negative number reads that "
            "many earlier memories, a positive number that many newer ones, 0 "
            f"(the default) none; -{MEMORY_WALK_MAX} to {MEMORY_WALK_MAX}. Both "
            "sides take two calls."
        ),
    )
    trace_history: bool = Field(
        default=True,
        description=(
            "Include the memories this one replaced (supersedes) and the one that "
            "replaced it (superseded_by)."
        ),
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
        description=(
            "How many neighbouring messages of the same conversation to include on "
            "each side; 0 reads only this message."
        ),
    )
    grep: str | None = Field(
        default=None,
        min_length=GREP_MIN_CHARS,
        max_length=GREP_MAX_CHARS,
        description=(
            "Text to find in past conversations instead of reading one message: "
            "literal, case-insensitive terms (no wildcards or regex). Space-"
            "separated terms are OR'd (at most 8); quote a phrase to keep it "
            'whole, as in "plum tree". Returns the matching messages, newest '
            f"first, at most {GREP_MAX_MATCHES}."
        ),
    )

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
    subject: Literal["user", "agent"] = Field(
        default="user",
        description=(
            'Whose memory: "user" (the default) is the person\'s archive and needs '
            'their explicit request and approval. "agent" is your own private '
            "memory, which you may write to freely, without asking: save what you "
            "learn or decide, and supersede or retire your own memories (their "
            'numbers come from scope "self" results). Story memories are read-only '
            "and cannot be changed."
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
        description=(
            "Id of the existing file to edit, as file:<id> in read_path, "
            "search_knowledge, read_file, or an earlier text_edit result. Give "
            "file_id or path, not both."
        ),
    )
    path: str | None = Field(
        default=None,
        min_length=2,
        max_length=1024,
        description=(
            "Only to create a new file: its File Library path, folders and file "
            "name starting with '/', for example /Notes/plan.md (missing folders "
            "are created). A path that already holds a file is refused with its id."
        ),
    )
    old_str: str = Field(
        default="",
        max_length=TEXT_EDIT_ARG_MAX_CHARS,
        description=(
            "With file_id: the exact text to replace; it must occur exactly once in "
            "the current file. Empty with path, to create the file."
        ),
    )
    new_str: str = Field(
        max_length=TEXT_EDIT_ARG_MAX_CHARS,
        description=(
            "The replacement text, or the whole content of a new file. May be empty "
            "to delete old_str."
        ),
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
                "Pass exactly one of file_id (edit an existing file) or path (create a "
                "new file)."
            )
        return self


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
    'Whose memory to read. "archive" (the default) reads the person\'s own '
    'archive exactly as without this argument. "self" reads your own memory '
    "instead, all together in one place: the story memories (the librarians' "
    "shared story, read-only), the memories you saved yourself, and, while a "
    "librarian speaks, the life stories written for this person and her own "
    "past replies to them. There is nothing to choose inside it. Self results "
    "are your memories, never archive evidence: they carry no citation labels "
    "and must not be cited."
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
            "Archive only: also search older versions of files and superseded or "
            "deprecated memories. Ignored with scope self."
        ),
    )


class ReadTimelineScopedArgs(ReadTimelineArgs):
    """Arguments for the timeline of the archive, or of your own memories."""

    scope: MemoryScope = _scope_field()
    include_superseded: bool = Field(
        default=False,
        description="Archive only: also list superseded or deprecated memories.",
    )
    page: int | None = Field(
        default=None,
        ge=1,
        le=SELF_TIMELINE_MAX_PAGE,
        description=(
            "Which page to read; 1 (the default) is the first. A result that "
            "continues names its next_page. With scope archive only together "
            "with day_range 1 (a whole day); with scope self, the page of your "
            "memories in timeline order."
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
            "With scope archive: the memory number, as in [memory:id]. With scope "
            "self: the number of one of your own memories (or a story memory) as a "
            "self result shows it."
        ),
    )
    scope: MemoryScope = _scope_field()


class HistoryMessageScopedArgs(HistoryMessageArgs):
    """Arguments for reading one past message, or anything of your own."""

    message_id: int | str | None = Field(  # type: ignore[assignment]
        default=None,
        description=(
            "With scope archive: the entry id from a history hit or a grep match, "
            "as in [history:id]. With scope self: the number of one of your own "
            "past replies. Omit it when passing grep."
        ),
    )
    scope: MemoryScope = _scope_field()

    @model_validator(mode="before")
    @classmethod
    def _self_message_id_is_an_integer(cls, data: object) -> object:
        # Refused before coercion, as read_memory's memory_id is: with scope
        # self, "12" or true would otherwise read reply 12 or reply 1.
        if not isinstance(data, dict) or data.get("scope") != "self":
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
                f"With scope self, message_id must be a JSON integer (the number of one "
                f"of your own past replies), not {shown}."
            )
        return data

    @model_validator(mode="after")
    def _message_id_matches_scope(self) -> "HistoryMessageScopedArgs":
        value = self.message_id
        if value is None:
            return self
        if self.scope == "archive" or isinstance(value, int):
            if isinstance(value, str):
                if not value.strip().isdigit():
                    raise ValueError(
                        "With scope archive, message_id is an entry number; use scope "
                        "self for one of your own memories."
                    )
                value = int(value.strip())
            if value <= 0:
                raise ValueError("message_id must be greater than 0.")
            self.message_id = value
            return self
        # Scope self with a non-integer was refused before coercion.
        raise ValueError(
            "With scope self, message_id is the number of one of your own past replies."
        )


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
            "true lists the enabled MCP servers and their usable tools instead of "
            "running a tool; give server to list one server, and tool too to read "
            "that tool's full description and input_schema."
        ),
    )
    server: str | None = Field(
        default=None,
        pattern=MCP_SERVER_PATTERN,
        description=(
            "Short id of the MCP server, exactly as the listing shows it. Required "
            "to run a tool; optional when listing."
        ),
    )
    tool: str | None = Field(
        default=None,
        pattern=MCP_TOOL_PATTERN,
        description=(
            "Name of the tool on that server, exactly as the listing shows it: the "
            "tool to run, or, with list_tools=true, the tool whose full definition "
            "to read."
        ),
    )
    arguments: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The tool's arguments as one JSON object that matches its input_schema. "
            "Leave it out when listing."
        ),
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
            "delete moves one file (file_id) or one folder with everything in it "
            "(path) to the paper basket; list shows the basket at one original "
            "location; search finds names; restore brings back one item by id."
        ),
    )
    file_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "delete only: the id of one current file to move to the paper basket, as "
            "file:<id> in a listing or search result. Give file_id or path, not both."
        ),
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=1024,
        description=(
            "delete: the File Library path of a folder, which goes with everything in "
            "it as one basket item (a file is deleted by file_id; give path or "
            "file_id, not both). list: the "
            "original folder to list, '/' when omitted (a deleted folder's own path "
            "lists what is inside it). search: only match below this original folder."
        ),
    )
    query: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="search only: text to find in file and folder names, case-insensitive.",
    )
    id: str | None = Field(
        default=None,
        pattern=TRASH_ID_PATTERN,
        description=(
            "restore only: a deleted file's id such as 123, or a deleted folder's id "
            "such as F7, exactly as list or search shows it."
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
        description=(
            "The File Library path of the file or folder to move, for example "
            "/Inbox/scan.pdf or /Inbox/Trip. Give from_path or from_file_id, not both."
        ),
    )
    from_file_id: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Instead of from_path: the id of one current file to move, as file:<id> "
            "in a listing or search result."
        ),
    )
    to_path: str = Field(
        min_length=1,
        max_length=1024,
        description=(
            "The item's complete new path, not the folder to put it in: to move "
            "/Inbox/scan.pdf into /Taxes pass /Taxes/scan.pdf. A different last "
            "name renames it; a file keeps its extension."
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
