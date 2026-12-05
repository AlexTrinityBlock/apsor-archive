"""text_edit (archive-tools-v32, by file id from v38): the agent writes plain-text files.

Covers the pure rules (the four owner-specified branches, the allowlist, the
UTF-8 check, the size cap, the match errors that locate old_str by offsets
into the original text), the catalog, the registry result (card, indexing,
located errors), the real write path (file_id edits, path creates, the
path-on-existing and stale-id refusals, durable text job, folder creation, a
new version, search), row level security across two accounts, and a full
agent turn.
"""

import asyncio
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.module.agent.domain.tool_args import TextEditArgs
from app.module.agent.domain.tool_catalog import (
    TOOL_SPECS,
    TOOLS_VERSION,
    latest_tool_definitions,
    tool_catalog,
    tool_definitions,
)
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.dependencies import build_text_edit_service
from app.module.knowledge.domain.text_edit_domain import (
    TEXT_EDIT_CONTEXT_CHARS,
    TEXT_EDIT_EXTENSIONS,
    TEXT_EDIT_OCCURRENCE_LIMIT,
    apply_text_edit,
    decode_text_original,
    nearest_candidates,
    require_text_edit_extension,
    whitespace_matches,
)
from app.module.knowledge.exception.domain_error import (
    FileRecordNotFoundError,
    FileVersionReplacedError,
    KnowledgeError,
    TextEditAmbiguousMatchError,
    TextEditBusyError,
    TextEditEmptyResultError,
    TextEditFileNotFoundError,
    TextEditNoChangeError,
    TextEditNoMatchError,
    TextEditNotTextError,
    TextEditOverwriteRefusedError,
    TextEditPathExistsError,
    TextEditSpan,
    TextEditTooLargeError,
    TextEditUnsupportedTypeError,
)
from app.module.knowledge.schema.file_schema import (
    FileCardPreviewSchema,
    FileSchema,
    TextEditResultSchema,
)
from app.module.knowledge.service.file_service import TEXT_EXTENSIONS
from app.module.knowledge.service.text_edit_service import TextEditService
from app.shared.text_edit_limits import TEXT_EDIT_MAX_BYTES
from tests.conftest import UserClient
from tests.helpers import create_text

CONVERSATIONS = "/api/v1/agent/conversations"


# --- pure rules -------------------------------------------------------------------------


def test_missing_file_with_empty_old_str_is_created() -> None:
    change = apply_text_edit(None, "", "# Plan\n", path="/Notes/plan.md")
    assert change.action == "created"
    assert change.content == "# Plan\n"
    assert change.size_bytes == 7
    assert change.snippet is None


def test_missing_file_with_old_str_is_not_found_and_lists_similar_paths() -> None:
    with pytest.raises(TextEditFileNotFoundError) as caught:
        apply_text_edit(
            None,
            "old",
            "new",
            path="/Notes/plan.md",
            similar=("/Notes/plans.md", "/Archive/plan.md"),
        )
    assert caught.value.similar == ("/Notes/plans.md", "/Archive/plan.md")
    assert "/Notes/plans.md, /Archive/plan.md" in str(caught.value)
    with pytest.raises(TextEditFileNotFoundError, match="No file with a similar name"):
        apply_text_edit(None, "old", "new", path="/Notes/plan.md")


def test_existing_file_replaces_the_single_occurrence() -> None:
    current = "line one\nline two\nline three\n"
    change = apply_text_edit(current, "line two", "line 2", path="/a.md")
    assert change.action == "edited"
    assert change.content == "line one\nline 2\nline three\n"
    assert change.snippet is not None and "line 2" in change.snippet
    # An empty new_str deletes the text.
    deleted = apply_text_edit(current, "line two\n", "", path="/a.md")
    assert deleted.content == "line one\nline three\n"


def test_zero_or_many_matches_are_refused_with_the_count() -> None:
    with pytest.raises(TextEditNoMatchError, match="found 0 times"):
        apply_text_edit("alpha beta", "gamma", "delta", path="/a.md")
    with pytest.raises(TextEditAmbiguousMatchError, match="found 3 times") as caught:
        apply_text_edit("x x x", "x", "y", path="/a.md")
    assert caught.value.count == 3


def test_existing_file_with_empty_old_str_is_never_overwritten() -> None:
    with pytest.raises(TextEditOverwriteRefusedError, match="whole current content"):
        apply_text_edit("content", "", "replacement", path="/a.md")
    # A full rewrite passes the whole old content.
    rewrite = apply_text_edit("content", "content", "replacement", path="/a.md")
    assert rewrite.content == "replacement"


def test_no_change_empty_result_and_size_cap() -> None:
    with pytest.raises(TextEditNoChangeError):
        apply_text_edit("same", "same", "same", path="/a.md")
    with pytest.raises(TextEditEmptyResultError):
        apply_text_edit(None, "", "  \n", path="/a.md")
    with pytest.raises(TextEditEmptyResultError):
        apply_text_edit("only", "only", "", path="/a.md")
    exact = "a" * TEXT_EDIT_MAX_BYTES
    assert apply_text_edit(None, "", exact, path="/a.txt").size_bytes == TEXT_EDIT_MAX_BYTES
    with pytest.raises(TextEditTooLargeError):
        apply_text_edit(None, "", exact + "a", path="/a.txt")
    # The cap counts UTF-8 bytes, not characters.
    with pytest.raises(TextEditTooLargeError):
        apply_text_edit(None, "", "字" * (TEXT_EDIT_MAX_BYTES // 3 + 1), path="/a.txt")


def test_allowlist_covers_markup_and_refuses_binary_and_secret_files() -> None:
    for suffix in (".md", ".html", ".htm", ".svg", ".txt", ".json", ".css", ".js", ".yaml"):
        require_text_edit_extension(suffix)
    for suffix in (".pdf", ".docx", ".pptx", ".xlsx", ".png", ".jpg", ".env", ".exe", ""):
        with pytest.raises(TextEditUnsupportedTypeError):
            require_text_edit_extension(suffix)
    # Every writable format is a File Library text format, decoded and indexed as text.
    assert TEXT_EDIT_EXTENSIONS <= TEXT_EXTENSIONS
    assert ".env" not in TEXT_EDIT_EXTENSIONS


def test_decode_is_strict_utf8_and_lossless() -> None:
    assert decode_text_original("héllo".encode(), path="/a.md") == "héllo"
    bom = "﻿hello".encode()
    assert decode_text_original(bom, path="/a.md").encode() == bom
    with pytest.raises(TextEditNotTextError):
        decode_text_original(b"\x89PNG\r\n\x1a\n\x00\x00", path="/a.md")
    with pytest.raises(TextEditNotTextError):
        decode_text_original("caf\xe9".encode("latin-1"), path="/a.md")


def _no_match(current: str, old_str: str) -> TextEditNoMatchError:
    with pytest.raises(TextEditNoMatchError) as caught:
        apply_text_edit(current, old_str, "replacement", path="/a.html")
    return caught.value


def test_whitespace_match_gives_the_exact_original_span_and_offsets() -> None:
    current = "<ul>\n    <li>Apples</li>\n    <li>Pears</li>\n</ul>\n"
    # The index strips indentation; the whitespace-insensitive match recovers it.
    error = _no_match(current, "<li>Apples</li>\n<li>Pears</li>")
    assert error.whitespace_only and error.match_total == 1 and error.candidates == ()
    (span,) = error.matches
    assert current[span.start : span.end] == span.text
    assert span.text == "<li>Apples</li>\n    <li>Pears</li>"


def test_whitespace_match_handles_multiple_spaces_crlf_and_markup() -> None:
    current = "Tom &amp;  Jerry\r\n<b>run</b>\r\n\r\nTom &amp; Jerry <b>run</b>"
    spans, total = whitespace_matches(current, "Tom &amp; Jerry\n<b>run</b>")
    assert total == 2 and len(spans) == 2
    for span in spans:
        # Offsets index the original text, CRs and doubled spaces included.
        assert current[span.start : span.end] == span.text
    assert spans[0].text == "Tom &amp;  Jerry\r\n<b>run</b>"
    assert spans[1].text == "Tom &amp; Jerry <b>run</b>"
    # Never an auto-expanded old_str: only the original's characters.
    assert "\r\n" in (spans[0].text or "")


def test_ambiguous_lists_occurrences_with_fixed_context_cap_and_total() -> None:
    unit = "<p>a &lt; b</p>"
    filler = "x" * 100
    current = filler.join([unit] * 14)
    with pytest.raises(TextEditAmbiguousMatchError) as caught:
        apply_text_edit(current, unit, "y", path="/a.html")
    error = caught.value
    assert error.count == 14
    assert len(error.occurrences) == TEXT_EDIT_OCCURRENCE_LIMIT == 10
    first, second = error.occurrences[0], error.occurrences[1]
    assert (first.start, first.end) == (0, len(unit))
    assert first.before == ""  # the file's start cuts the context
    assert first.after == filler[:TEXT_EDIT_CONTEXT_CHARS]
    assert current[second.start : second.end] == unit
    assert second.before == current[second.start - TEXT_EDIT_CONTEXT_CHARS : second.start]
    assert len(second.before or "") == TEXT_EDIT_CONTEXT_CHARS == 80
    assert "found 14 times" in str(error)


def test_ambiguous_offsets_count_crlf_and_multibyte_characters() -> None:
    current = "字\r\nkey = 1\r\n  字字\r\nkey = 1\r\n"
    with pytest.raises(TextEditAmbiguousMatchError) as caught:
        apply_text_edit(current, "key = 1", "key = 2", path="/a.txt")
    starts = [span.start for span in caught.value.occurrences]
    assert starts == [3, 18]
    assert all(current[start : start + 7] == "key = 1" for start in starts)


def test_no_match_lists_nearest_candidate_windows_with_offsets() -> None:
    current = "".join(f"line {n}: the quick brown fox\n" for n in range(40))
    current += "  <div class=\"note\">Plums &amp; pears ripen late</div>\n"
    current += "".join(f"tail {n}\n" for n in range(40))
    error = _no_match(current, '<div class="note">Plums & pears ripen late</div>')
    assert error.matches == () and 1 <= len(error.candidates) <= 3
    assert any("Plums &amp; pears" in (span.text or "") for span in error.candidates)
    for span in error.candidates:
        assert current[span.start : span.end] == span.text
    starts = [span.start for span in error.candidates]
    assert starts == sorted(starts)


def test_no_match_on_one_long_line_finds_the_window() -> None:
    words = " ".join(f"word{n:04d}" for n in range(900))
    current = words + " the harbour ledger closes at dusk " + words
    error = _no_match(current, "the harbor ledger closes at dusk")
    assert error.candidates
    span = next(span for span in error.candidates if "harbour ledger" in (span.text or ""))
    assert current[span.start : span.end] == span.text
    assert span.end - span.start <= 1_200
    assert span.start > 4_000  # deep inside the single line


def test_no_match_without_anything_similar_reads_first() -> None:
    error = _no_match("alpha beta gamma\n", "zzzz qqqq")
    assert error.matches == () and error.candidates == ()
    assert "read the file with read_file first" in str(error)
    assert nearest_candidates("", "x") == ()


def test_argument_contract() -> None:
    args = TextEditArgs.model_validate({"path": "/a.md", "new_str": "x"})
    assert args.old_str == "" and args.file_id is None
    by_id = TextEditArgs.model_validate({"file_id": 41, "old_str": "a", "new_str": "x"})
    assert by_id.file_id == 41 and by_id.path is None
    for invalid in (
        {"new_str": "x"},
        {"path": "/a.md"},
        {"path": "/a.md", "file_id": 41, "new_str": "x"},
        {"file_id": 0, "new_str": "x"},
        {"file_id": True, "new_str": "x"},
        {"path": "/a.md", "new_str": "x", "content": "y"},
        {"path": "/a.md", "new_str": "x" * (TEXT_EDIT_MAX_BYTES + 1)},
    ):
        with pytest.raises(ValidationError):
            TextEditArgs.model_validate(invalid)


# --- catalog and version ------------------------------------------------------------------


def test_v32_offers_text_edit_without_confirmation() -> None:
    assert TOOLS_VERSION == "archive-tools-v38"
    for companion in (False, True):
        names = [item["function"]["name"] for item in tool_definitions(companion=companion)]
        assert "text_edit" in names
    spec = next(spec for spec in TOOL_SPECS if spec.name == "text_edit")
    assert spec.requires_confirmation is False and not spec.retired
    assert AgentToolRegistry.requires_confirmation("text_edit", {"path": "/a.md"}) is False
    catalog = next(item for item in tool_catalog() if item["name"] == "text_edit")
    assert catalog["requires_confirmation"] is False
    assert catalog["parameters"]["required"] == ["new_str"]
    assert {"file_id", "path"} <= set(catalog["parameters"]["properties"])
    description = spec.description
    # The description is the single source of truth for how to call it.
    for needle in (
        "file_id",
        "use file_id to edit it",
        "read_file first",
        "not stable",
        "old_str",
        "new_str",
        "exactly once",
        "empty old_str",
        "whole current content",
        "524,288 bytes",
        ".html",
        ".svg",
        "missing folders are created",
        "viewer card",
        "data: URLs",
    ):
        assert needle in description, needle


def test_text_edit_is_always_the_latest_for_every_conversation() -> None:
    """Tools are always the latest: a conversation frozen before v32 gets text_edit too."""
    frozen = [
        item
        for item in tool_definitions()
        if item["function"]["name"] not in {"text_edit", "trash", "move_file_directory"}
    ]
    sent = latest_tool_definitions(frozen)
    # archive-tools-v38: the whole current tool set, in catalog order.
    assert sent == tool_definitions()
    current = next(item for item in tool_definitions() if item["function"]["name"] == "text_edit")
    assert next(item for item in sent if item["function"]["name"] == "text_edit") == current


# --- registry with a fake writer ----------------------------------------------------------


def _file(file_id: int = 41, version: int = 2) -> FileSchema:
    stamp = datetime(2026, 12, 1, tzinfo=UTC)
    return FileSchema(
        id=file_id,
        raw_file_path="/Notes/page.html",
        file_name="page.html",
        extension=".html",
        mime_type="text/html",
        size_bytes=30,
        version=version,
        supersedes_file_id=40,
        is_current=True,
        total_chunks=1,
        has_original=True,
        ai_summary=None,
        ai_tags=[],
        document_type="html",
        extraction_method="text",
        vision_prompt_sha256=None,
        vision_prompt_mode=None,
        vision_description_language=None,
        created_at=stamp,
        updated_at=stamp,
        deleted_at=None,
    )


class _Writer:
    def __init__(self, result: TextEditResultSchema | Exception) -> None:
        self.result = result
        self.calls: list[tuple[str | None, int | None, str, str, bool]] = []

    async def edit(
        self,
        path: str | None,
        old_str: str,
        new_str: str,
        *,
        file_id: int | None = None,
        allow_existing_path: bool = False,
    ) -> TextEditResultSchema:
        self.calls.append((path, file_id, old_str, new_str, allow_existing_path))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


EDIT_ARGS: dict[str, Any] = {"file_id": 40, "old_str": "<b>old</b>", "new_str": "<b>new</b>"}


def _execute(writer: _Writer | None, arguments: dict[str, Any] | None = None) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(text_edit=writer)

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "text_edit",
            arguments or EDIT_ARGS,
            call_id="call-1",
            max_chars=12_000,
        )
    )


def test_ready_result_names_the_version_and_shows_the_card() -> None:
    writer = _Writer(
        TextEditResultSchema(
            action="edited",
            status="ready",
            path="/Notes/page.html",
            size_bytes=30,
            job_id=7,
            previous_file_id=40,
            snippet="<p>\n<b>new</b>\n</p>",
            file=_file(),
            preview=FileCardPreviewSchema(text="<p><b>new</b></p>", text_truncated=False),
        )
    )
    outcome = _execute(writer)
    assert outcome.status == "ok"
    assert writer.calls == [(None, 40, "<b>old</b>", "<b>new</b>", False)]
    root = parse(f"<r>{outcome.content}</r>")
    edit = root.find("text_edit")
    assert edit is not None
    # The new version's id with its path: the id the next edit takes.
    assert edit.attrib == {
        "action": "edited",
        "status": "ready",
        "ref": "file:41 /Notes/page.html",
        "version": "2",
        "previous_file_id": "40",
        "size_bytes": "30",
        "job_id": "7",
    }
    shown = root.find("shown_to_user")
    assert shown is not None and shown.get("id") == "41" and shown.get("type") == "file"
    assert root.findtext("edited_lines") == "<p>\n<b>new</b>\n</p>"
    resource = outcome.resource
    assert resource is not None and outcome.data["resource"] == resource
    assert resource["resource_id"] == 41 and resource["viewer_url"] == "/viewer/file/41"
    assert resource["preview_text"] == "<p><b>new</b></p>" and resource["live_preview"]
    # UI-only: the card names the version it shows and sizes its inline render.
    assert resource["version"] == 2 and resource["size_bytes"] == 30
    assert "version" not in shown.attrib and "size_bytes" not in shown.attrib
    assert outcome.data["file_id"] == 41 and outcome.data["size_bytes"] == 30


def test_indexing_result_has_no_card() -> None:
    writer = _Writer(
        TextEditResultSchema(
            action="created",
            status="indexing",
            path="/Notes/page.html",
            size_bytes=30,
            job_id=8,
        )
    )
    outcome = _execute(writer)
    assert outcome.status == "ok" and outcome.resource is None
    root = parse(f"<r>{outcome.content}</r>")
    edit = root.find("text_edit")
    assert edit is not None and edit.get("status") == "indexing"
    assert edit.get("path") == "/Notes/page.html" and "ref" not in edit.attrib
    assert "content is saved" in (root.findtext("indexing") or "")
    assert "resource" not in outcome.data
    # With the reserved id the indexing result names it already.
    reserved = _execute(
        _Writer(
            TextEditResultSchema(
                action="created",
                status="indexing",
                path="/Notes/page.html",
                size_bytes=30,
                job_id=8,
                file_id=52,
            )
        ),
        {"path": "/Notes/page.html", "old_str": "", "new_str": "<p>x</p>"},
    )
    assert parse(f"<r>{reserved.content}</r>").find("text_edit").get("ref") == (  # type: ignore[union-attr]
        "file:52 /Notes/page.html"
    )


def _located(error: TextEditNoMatchError | TextEditAmbiguousMatchError) -> Any:
    error.location.file_id = 41
    error.location.version = 2
    error.location.total_chars = 500
    return _execute(_Writer(error))


def test_whitespace_match_error_gives_the_original_span_with_offsets() -> None:
    original = "<li>Apples</li>\n    <li>Pears &amp; plums</li>"
    span = TextEditSpan(start=120, end=120 + len(original), text=original, chunk=3)
    outcome = _located(
        TextEditNoMatchError("/Notes/page.html", matches=(span,), match_total=1)
    )
    assert outcome.status == "error"
    assert outcome.error_code == "text_edit_no_match_error"
    root = parse(f"<r>{outcome.content}</r>")
    assert "found 0 times" in (root.findtext("error") or "")
    matches = root.find("whitespace_matches")
    assert matches is not None
    assert matches.get("ref") == "file:41 /Notes/page.html" and matches.get("version") == "2"
    assert matches.get("total_chars") == "500" and matches.get("total") == "1"
    assert "original file text" in (matches.get("offsets") or "")
    match = matches.find("match")
    assert match is not None
    assert (match.get("start"), match.get("end"), match.get("chunk")) == (
        "120",
        str(120 + len(original)),
        "3",
    )
    assert match.text == original  # verbatim: indentation, `<` and `&` kept
    assert outcome.data["whitespace_matches"][0]["text"] == original
    assert outcome.data["file_id"] == 41 and outcome.data["total"] == 1


def test_ambiguous_error_lists_occurrences_with_context_and_total() -> None:
    spans = tuple(
        TextEditSpan(start=10 * n, end=10 * n + 3, before=f"<{n}&", after="]]>after")
        for n in range(10)
    )
    outcome = _located(TextEditAmbiguousMatchError("/Notes/page.html", 14, spans))
    assert outcome.error_code == "text_edit_ambiguous_match_error"
    root = parse(f"<r>{outcome.content}</r>")
    wrapper = root.find("occurrences")
    assert wrapper is not None
    assert wrapper.get("total") == "14" and wrapper.get("listed") == "10"
    listed = wrapper.findall("occurrence")
    assert len(listed) == 10
    assert listed[1].get("start") == "10" and listed[1].get("end") == "13"
    assert "chunk" not in listed[1].attrib  # no chunk ranges: left out
    assert listed[1].findtext("before") == "<1&"
    assert listed[1].findtext("after") == "]]>after"  # CDATA terminator survives
    assert outcome.data["total"] == 14 and len(outcome.data["occurrences"]) == 10


def test_nearest_error_lists_candidates() -> None:
    span = TextEditSpan(start=4_921, end=5_100, text="the harbour ledger", text_truncated=True)
    outcome = _located(TextEditNoMatchError("/Notes/page.html", candidates=(span,)))
    root = parse(f"<r>{outcome.content}</r>")
    nearest = root.find("nearest")
    assert nearest is not None and nearest.get("listed") == "1"
    candidate = nearest.find("candidate")
    assert candidate is not None and candidate.get("start") == "4921"
    assert candidate.get("text_truncated") == "true"
    assert outcome.data["candidates"][0]["text"] == "the harbour ledger"


def test_no_match_without_location_is_the_plain_error() -> None:
    outcome = _execute(_Writer(TextEditNoMatchError("/Notes/page.html")))
    assert outcome.error_code == "text_edit_no_match_error"
    root = parse(f"<r>{outcome.content}</r>")
    assert [child.tag for child in root] == ["error"]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TextEditOverwriteRefusedError("/a.md"), "text_edit_overwrite_refused_error"),
        (TextEditAmbiguousMatchError("/a.md", 2), "text_edit_ambiguous_match_error"),
        (TextEditPathExistsError("/a.md", 41), "text_edit_path_exists_error"),
        (FileVersionReplacedError(40, 41, "/a.md"), "file_version_replaced_error"),
        (TextEditFileNotFoundError("/a.md", ("/b.md",)), "text_edit_file_not_found_error"),
        (TextEditBusyError("/a.md"), "text_edit_busy_error"),
    ],
)
def test_expected_failures_are_tool_errors(error: KnowledgeError, code: str) -> None:
    outcome = _execute(_Writer(error))
    assert outcome.status == "error" and outcome.error_code == code


def test_refusals_name_the_id_to_use() -> None:
    exists = _execute(
        _Writer(TextEditPathExistsError("/Notes/page.html", 41)),
        {"path": "/Notes/page.html", "old_str": "a", "new_str": "b"},
    )
    assert "use file_id=41" in exists.content
    stale = _execute(_Writer(FileVersionReplacedError(40, 41, "/Notes/page.html")))
    assert "File 40 was replaced by 41" in stale.content
    assert "read 41 first" in stale.content


def test_a_new_call_never_writes_an_existing_file_by_path() -> None:
    """Only a resumed approval (``approved=True``) may keep a legacy path call."""
    writer = _Writer(TextEditBusyError("/a.md"))
    legacy = {"path": "/Notes/page.html", "old_str": "<b>old</b>", "new_str": "<b>new</b>"}
    _execute(writer, legacy)
    assert writer.calls[-1][4] is False

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(text_edit=writer, file_approvals=None)

    asyncio.run(
        AgentToolRegistry(scope).execute(
            "text_edit", legacy, call_id="call-2", max_chars=12_000, approved=True
        )
    )
    assert writer.calls[-1] == ("/Notes/page.html", None, "<b>old</b>", "<b>new</b>", True)


def test_a_missing_writer_is_refused() -> None:
    missing = _execute(None)
    assert missing.status == "error"
    assert missing.error_code == "agent_text_edit_unavailable_error"


# --- the real write path --------------------------------------------------------------------


def _writer(client: TestClient, account: UserClient) -> TextEditService:
    """The production writer; its poll sleep drains the ingestion worker instead."""
    state = client.app.state

    async def drain(_seconds: float) -> None:
        await state.ingest_worker.run_once()

    state.text_edit_sleep = drain
    return build_text_edit_service(state, state.db, user_id=account.user_id, role=account.role)


def _edit(
    client: TestClient,
    account: UserClient,
    target: str | int,
    old_str: str,
    new_str: str,
) -> TextEditResultSchema:
    """Create at a path (``str``) or edit the file with that id (``int``)."""
    assert client.portal is not None
    writer = _writer(client, account)
    if isinstance(target, int):

        async def by_id() -> TextEditResultSchema:
            return await writer.edit(None, old_str, new_str, file_id=target)

        return client.portal.call(by_id)
    return client.portal.call(writer.edit, target, old_str, new_str)


def _file_id_at(client: TestClient, path: str) -> int:
    folder, _, _name = path.rpartition("/")
    listing = client.get("/api/v1/paths", params={"path": folder or "/"})
    assert listing.status_code == 200, listing.text
    return next(
        int(item["file_id"])
        for item in listing.json()["files"]
        if item["raw_file_path"] == path
    )


def _content(client: TestClient, file_id: int) -> str:
    response = client.get(f"/api/v1/files/{file_id}/content")
    assert response.status_code == 200, response.text
    return response.text


def test_create_then_edit_through_the_durable_job(
    client: TestClient,
    root_account: UserClient,
) -> None:
    html = "<!doctype html>\n<html>\n  <body>\n    <h1>Garden plan</h1>\n  </body>\n</html>\n"
    created = _edit(client, root_account, "/Projects/Garden/plan.html", "", html)
    assert created.action == "created" and created.status == "ready"
    assert created.file is not None and created.file.version == 1
    assert created.size_bytes == len(html.encode())
    assert created.previous_file_id is None
    assert _content(client, created.file.id) == html
    # The missing folders were created like an upload's.
    tree = client.get("/api/v1/paths", params={"path": "/Projects", "path_depth": 2})
    assert tree.status_code == 200, tree.text
    assert [item["path"] for item in tree.json()["directories"]] == ["/Projects/Garden"]
    jobs = client.get("/api/v1/files/ingest-jobs").json()["jobs"]
    assert jobs[0]["id"] == created.job_id and jobs[0]["source_kind"] == "text"

    # path only creates: the existing file is named by its id.
    with pytest.raises(TextEditPathExistsError) as exists:
        _edit(client, root_account, "/Projects/Garden/plan.html", "plan", "Plan")
    assert exists.value.file_id == created.file.id
    assert f"use file_id={created.file.id}" in str(exists.value)
    edited = _edit(
        client,
        root_account,
        created.file.id,
        "<h1>Garden plan</h1>",
        "<h1>Garden plan</h1>\n    <p>Tomatoes by the south wall.</p>",
    )
    assert edited.action == "edited" and edited.status == "ready"
    assert edited.file is not None and edited.file.version == 2
    assert edited.previous_file_id == created.file.id
    assert edited.snippet is not None and "Tomatoes" in edited.snippet
    assert "Tomatoes by the south wall" in _content(client, edited.file.id)
    # The previous version is kept and no longer current.
    old = client.get(f"/api/v1/files/{created.file.id}").json()
    assert old["is_current"] is False
    # The new version is indexed for search.
    hits = client.get("/api/v1/search", params={"query": "Tomatoes south wall"})
    assert hits.status_code == 200, hits.text
    assert edited.file.id in {item["file_id"] for item in hits.json()["file_results"]}
    # The old id is refused with the current one; nothing is written.
    with pytest.raises(FileVersionReplacedError) as stale:
        _edit(client, root_account, created.file.id, "Garden plan", "Orchard plan")
    assert stale.value.current_file_id == edited.file.id
    assert f"read {edited.file.id} first" in str(stale.value)
    assert "Garden plan" in _content(client, edited.file.id)


def test_match_errors_locate_the_text_in_the_stored_original(
    client: TestClient,
    root_account: UserClient,
) -> None:
    original = "<ul>\r\n    <li>Apples &amp; pears</li>\r\n    <li>Plums</li>\r\n</ul>\r\n"
    file_id = int(create_text(client, "/Notes/list.html", original)["id"])  # type: ignore[call-overload]
    stored = _content(client, file_id)
    with pytest.raises(TextEditNoMatchError) as caught:
        _edit(client, root_account, file_id, "<li>Apples &amp; pears</li>\n<li>Plums</li>", "x")
    error = caught.value
    assert error.location.file_id == file_id and error.location.version == 1
    assert error.location.total_chars == len(stored)
    (span,) = error.matches
    assert stored[span.start : span.end] == span.text
    assert span.chunk == 1
    with pytest.raises(TextEditAmbiguousMatchError) as ambiguous:
        _edit(client, root_account, file_id, "<li>", "<li class='x'>")
    assert ambiguous.value.count == 2 and ambiguous.value.location.file_id == file_id
    assert [stored[o.start : o.end] for o in ambiguous.value.occurrences] == ["<li>", "<li>"]


def test_real_path_refusals(client: TestClient, root_account: UserClient) -> None:
    plan = int(create_text(client, "/Notes/plan.md", "alpha\nbeta\nalpha\n")["id"])  # type: ignore[call-overload]
    with pytest.raises(TextEditFileNotFoundError) as missing:
        _edit(client, root_account, "/Notes/plam.md", "alpha", "x")
    assert "/Notes/plan.md" in missing.value.similar
    assert "pass its file_id" in str(missing.value)
    with pytest.raises(TextEditPathExistsError):
        _edit(client, root_account, "/Notes/plan.md", "", "replacement")
    with pytest.raises(TextEditOverwriteRefusedError):
        _edit(client, root_account, plan, "", "replacement")
    with pytest.raises(TextEditAmbiguousMatchError):
        _edit(client, root_account, plan, "alpha", "gamma")
    with pytest.raises(TextEditNoMatchError):
        _edit(client, root_account, plan, "delta", "gamma")
    with pytest.raises(FileRecordNotFoundError):
        _edit(client, root_account, 999_999, "alpha", "gamma")
    with pytest.raises(TextEditUnsupportedTypeError):
        _edit(client, root_account, "/Notes/report.pdf", "", "text")
    # A folder is not a file.
    assert client.post("/api/v1/folders", json={"path": "/Box.md"}).status_code == 201
    with pytest.raises(KnowledgeError):
        _edit(client, root_account, "/Box.md", "", "text")
    # Nothing was queued by any refusal.
    jobs = client.get("/api/v1/files/ingest-jobs").json()["jobs"]
    assert jobs == []


def test_a_non_utf8_original_is_refused(client: TestClient, root_account: UserClient) -> None:
    upload = client.post(
        "/api/v1/files/async",
        data={"path": "/Notes/latin.txt"},
        files={"file": ("latin.txt", "caf\xe9 au lait".encode("latin-1"), "text/plain")},
    )
    assert upload.status_code == 202, upload.text
    assert client.portal is not None
    client.portal.call(client.app.state.ingest_worker.run_once)
    with pytest.raises(TextEditNotTextError):
        _edit(client, root_account, _file_id_at(client, "/Notes/latin.txt"), "lait", "the")


def test_an_account_never_reads_or_writes_another_accounts_file(
    client: TestClient,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    secret = create_text(client, "/Private/diary.md", "Root's private diary entry.")
    other = user_client_factory()
    # Editing the same path from the other account cannot see root's file.
    with pytest.raises(TextEditFileNotFoundError) as caught:
        _edit(client, other, "/Private/diary.md", "private", "public")
    assert caught.value.similar == ()  # root's paths are invisible, even as hints
    # Root's file id is unknown to the other account, never a hint either.
    with pytest.raises(FileRecordNotFoundError):
        _edit(client, other, int(secret["id"]), "private", "public")  # type: ignore[call-overload]
    # Creating it writes the other account's own file; root's stays unchanged.
    own = _edit(client, other, "/Private/diary.md", "", "The other account's own note.")
    assert own.status == "ready" and own.file is not None
    assert own.file.id != secret["id"] and own.previous_file_id is None
    assert _content(client, int(secret["id"])) == "Root's private diary entry."  # type: ignore[call-overload]
    other_view = other.client.get(f"/api/v1/files/{own.file.id}")
    assert other_view.status_code == 200
    assert client.get(f"/api/v1/files/{own.file.id}").status_code == 404


def test_an_active_job_on_the_path_makes_the_edit_wait_then_busy(
    client: TestClient,
    root_account: UserClient,
) -> None:
    queued = client.post(
        "/api/v1/files/text/async",
        json={"path": "/Notes/busy.md", "content": "Queued content."},
    )
    assert queued.status_code == 202, queued.text
    state = client.app.state
    sleeps: list[float] = []
    clock = iter(range(1000))

    async def no_drain(seconds: float) -> None:
        sleeps.append(seconds)

    service = build_text_edit_service(
        state, state.db, user_id=root_account.user_id, role=root_account.role
    )
    service.sleep = no_drain
    service.clock = lambda: float(next(clock))
    service.wait_seconds = 3
    assert client.portal is not None
    with pytest.raises(TextEditBusyError):
        client.portal.call(service.edit, "/Notes/busy.md", "Queued", "Edited")
    assert len(sleeps) >= 1
    # Once the queued upload is indexed, the same edit applies on top of it.
    client.portal.call(state.ingest_worker.run_once)
    edited = _edit(client, root_account, _file_id_at(client, "/Notes/busy.md"), "Queued", "Edited")
    assert edited.status == "ready" and edited.file is not None
    assert _content(client, edited.file.id) == "Edited content."


# --- a full agent turn ----------------------------------------------------------------------


def test_agent_writes_a_file_and_shows_it(client: TestClient) -> None:
    state = client.app.state

    async def drain(_seconds: float) -> None:
        await state.ingest_worker.run_once()

    state.text_edit_sleep = drain
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect/></svg>\n'
    state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "text_edit",
                {"path": "/Drawings/box.svg", "old_str": "", "new_str": svg},
                call_id="call_write",
            ),
            text_result("Saved."),
        ]
    )
    created = client.post(CONVERSATIONS, json={"title": "Draw"})
    assert created.status_code == 201, created.text
    response = client.post(
        f"{CONVERSATIONS}/{created.json()['id']}/messages",
        json={"content": "Draw a box and save it."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    result = next(
        entry
        for entry in response.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "text_edit"
    )
    data = result["data"]
    assert data["status"] == "ok" and data["action"] == "created"
    resource = data["resource"]
    assert resource["title"] == "box.svg" and resource["mime_type"] == "image/svg+xml"
    assert _content(client, int(resource["resource_id"])) == svg


def _send(client: TestClient, conversation_id: int, scripted: list[Any]) -> Any:
    generator = FakeChatGenerator(scripted)
    client.app.state.agent_chat_generator = generator
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Go on."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json(), generator


def _system_data(owner_engine: Engine, conversation_id: int) -> dict[str, Any]:
    with owner_engine.begin() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT data FROM agent_entry "
                    "WHERE conversation_id = :id AND kind = 'pi.system'"
                ),
                {"id": conversation_id},
            ).scalar_one()
        )


def test_an_old_conversation_gets_the_current_tools_and_refuses_path_edits(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    """archive-tools-v38: no frozen version gates a tool; the stored snapshot stays."""
    created = client.post(CONVERSATIONS, json={"title": "Old"})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    _send(client, conversation_id, [text_result("Hello.")])
    # Freeze it as a v30 conversation: an old read_file and no file tools at all.
    old_tools = [
        {"type": "function", "function": {"name": "read_file", "description": "old"}},
        *(
            item
            for item in tool_definitions()
            if item["function"]["name"] in {"search_knowledge", "read_path"}
        ),
    ]
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_entry SET data = jsonb_set(jsonb_set(data, '{tools_version}', "
                "'\"archive-tools-v30\"'), '{tools}', CAST(:tools AS jsonb)) "
                "WHERE conversation_id = :id AND kind = 'pi.system'"
            ),
            {"id": conversation_id, "tools": json.dumps(old_tools)},
        )
    file_id = int(create_text(client, "/Notes/old.md", "alpha beta")["id"])  # type: ignore[call-overload]

    body, generator = _send(
        client,
        conversation_id,
        [
            tool_call_result(
                "text_edit",
                {"path": "/Notes/old.md", "old_str": "alpha", "new_str": "gamma"},
                call_id="legacy_path",
            ),
            text_result("Refused."),
        ],
    )
    sent = {item["function"]["name"]: item for item in generator.requests[0].tools}
    current = {item["function"]["name"]: item for item in tool_definitions()}
    for name in ("read_file", "read_path", "text_edit", "move_file_directory", "trash"):
        assert sent[name] == current[name], name
    # The stored snapshot is never rewritten: replay stays byte-stable.
    stored = _system_data(owner_engine, conversation_id)
    assert stored["tools"] == old_tools and stored["tools_version"] == "archive-tools-v30"
    # A new call with the old form (path on an existing file) is refused with the id.
    result = next(
        entry["data"]
        for entry in body["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "text_edit"
    )
    assert result["status"] == "error", result
    assert result["error_code"] == "text_edit_path_exists_error"
    assert f"use file_id={file_id}" in result["detail"]
    assert _content(client, file_id) == "alpha beta"


# --- HTML and SVG never run same-origin -------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "mime"),
    [("/Pages/hello.html", "text/html"), ("/Pages/box.svg", "image/svg+xml")],
)
def test_html_and_svg_originals_are_sandboxed_when_opened_directly(
    client: TestClient,
    path: str,
    mime: str,
) -> None:
    created = create_text(client, path, "<script>alert(document.cookie)</script>")
    file_id = int(created["id"])  # type: ignore[call-overload]
    inline = client.get(f"/api/v1/files/{file_id}/content")
    assert inline.status_code == 200
    assert inline.headers["content-type"].startswith(mime)
    policy = inline.headers["content-security-policy"]
    # ``sandbox`` without allow-scripts / allow-same-origin: no script, opaque origin.
    assert "sandbox" in policy and "allow-" not in policy and "default-src 'none'" in policy
    assert inline.headers["x-content-type-options"] == "nosniff"
    download = client.get(f"/api/v1/files/{file_id}/download")
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_the_app_document_limits_where_its_frames_may_navigate(
    settings: Any,
    tmp_path: Any,
) -> None:
    from app.main import SPA_CONTENT_SECURITY_POLICY, create_app

    static = tmp_path / "spa"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Apsor</title>")
    with TestClient(create_app(settings.model_copy(update={"static_dir": static}))) as app:
        page = app.get("/chat")
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == SPA_CONTENT_SECURITY_POLICY
    assert SPA_CONTENT_SECURITY_POLICY == "frame-src 'self'"
