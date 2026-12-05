"""text_edit (archive-tools-v32): the agent writes plain-text files of its own archive.

Covers the pure rules (the four owner-specified branches, the allowlist, the
UTF-8 check, the size cap, the quoted nearest text), the frozen catalog and
version gate, the registry result (card, indexing, quoted error), the real
write path (durable text job, folder creation, a new version, search), row
level security across two accounts, and a full agent turn.
"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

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
    TEXT_EDIT_EXTENSIONS,
    apply_text_edit,
    decode_text_original,
    nearest_text,
    require_text_edit_extension,
)
from app.module.knowledge.exception.domain_error import (
    KnowledgeError,
    TextEditAmbiguousMatchError,
    TextEditBusyError,
    TextEditEmptyResultError,
    TextEditFileNotFoundError,
    TextEditNoChangeError,
    TextEditNoMatchError,
    TextEditNotTextError,
    TextEditOverwriteRefusedError,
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


def test_nearest_text_quotes_the_exact_current_text() -> None:
    current = "<ul>\n    <li>Apples</li>\n    <li>Pears</li>\n</ul>\n"
    # The index strips indentation; the whitespace-insensitive match recovers it.
    quoted, whitespace_only = nearest_text(current, "<li>Apples</li>\n<li>Pears</li>")
    assert whitespace_only is True
    assert quoted == "<li>Apples</li>\n    <li>Pears</li>"
    with pytest.raises(TextEditNoMatchError) as caught:
        apply_text_edit(current, "<li>Apples</li>\n<li>Pears</li>", "x", path="/a.html")
    assert caught.value.whitespace_only and caught.value.nearest == quoted
    # Otherwise the lines around the most similar line, verbatim.
    similar, exact = nearest_text(current, "<li>Pear</li>")
    assert exact is False and similar is not None and "    <li>Pears</li>" in similar
    assert nearest_text(current, "something else entirely") == (None, False)


def test_argument_contract() -> None:
    args = TextEditArgs.model_validate({"path": "/a.md", "new_str": "x"})
    assert args.old_str == ""
    for invalid in (
        {"new_str": "x"},
        {"path": "/a.md"},
        {"path": "/a.md", "new_str": "x", "content": "y"},
        {"path": "/a.md", "new_str": "x" * (TEXT_EDIT_MAX_BYTES + 1)},
    ):
        with pytest.raises(ValidationError):
            TextEditArgs.model_validate(invalid)


# --- catalog and version ------------------------------------------------------------------


def test_v32_offers_text_edit_without_confirmation() -> None:
    assert TOOLS_VERSION == "archive-tools-v37"
    for companion in (False, True):
        names = [item["function"]["name"] for item in tool_definitions(companion=companion)]
        assert "text_edit" in names
    spec = next(spec for spec in TOOL_SPECS if spec.name == "text_edit")
    assert spec.requires_confirmation is False and not spec.retired
    assert AgentToolRegistry.requires_confirmation("text_edit", {"path": "/a.md"}) is False
    catalog = next(item for item in tool_catalog() if item["name"] == "text_edit")
    assert catalog["requires_confirmation"] is False
    assert catalog["parameters"]["required"] == ["path", "new_str"]
    description = spec.description
    # The description is the single source of truth for how to call it.
    for needle in (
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
    names = [item["function"]["name"] for item in sent]
    assert names[-3:] == ["text_edit", "move_file_directory", "trash"]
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
        self.calls: list[tuple[str, str, str]] = []

    async def edit(self, path: str, old_str: str, new_str: str) -> TextEditResultSchema:
        self.calls.append((path, old_str, new_str))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _execute(writer: _Writer | None, tools_version: str | None = TOOLS_VERSION) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(text_edit=writer)

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "text_edit",
            {"path": "/Notes/page.html", "old_str": "<b>old</b>", "new_str": "<b>new</b>"},
            call_id="call-1",
            max_chars=12_000,
            tools_version=tools_version,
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
    assert writer.calls == [("/Notes/page.html", "<b>old</b>", "<b>new</b>")]
    root = parse(f"<r>{outcome.content}</r>")
    edit = root.find("text_edit")
    assert edit is not None
    assert edit.attrib == {
        "action": "edited",
        "status": "ready",
        "path": "/Notes/page.html",
        "file_id": "41",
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
    assert edit is not None and edit.get("status") == "indexing" and "file_id" not in edit.attrib
    assert "content is saved" in (root.findtext("indexing") or "")
    assert "resource" not in outcome.data


def test_no_match_error_quotes_the_current_text_verbatim() -> None:
    nearest = "<li>Apples</li>\n    <li>Pears</li>"
    outcome = _execute(
        _Writer(TextEditNoMatchError("/Notes/page.html", nearest, whitespace_only=True))
    )
    assert outcome.status == "error"
    assert outcome.error_code == "text_edit_no_match_error"
    root = parse(f"<r>{outcome.content}</r>")
    assert "found 0 times" in (root.findtext("error") or "")
    quoted = root.find("current_text")
    assert quoted is not None and quoted.get("match") == "whitespace_insensitive"
    assert quoted.text == nearest  # indentation and line breaks kept
    assert outcome.data["current_text"] == nearest


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TextEditOverwriteRefusedError("/a.md"), "text_edit_overwrite_refused_error"),
        (TextEditAmbiguousMatchError("/a.md", 2), "text_edit_ambiguous_match_error"),
        (TextEditFileNotFoundError("/a.md", ("/b.md",)), "text_edit_file_not_found_error"),
        (TextEditBusyError("/a.md"), "text_edit_busy_error"),
    ],
)
def test_expected_failures_are_tool_errors(error: KnowledgeError, code: str) -> None:
    outcome = _execute(_Writer(error))
    assert outcome.status == "error" and outcome.error_code == code


def test_frozen_conversations_run_it_and_a_missing_writer_is_refused() -> None:
    writer = _Writer(TextEditBusyError("/a.md"))
    frozen = _execute(writer, "archive-tools-v31")
    assert frozen.status == "error" and frozen.error_code == "text_edit_busy_error"
    assert writer.calls == [("/Notes/page.html", "<b>old</b>", "<b>new</b>")]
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
    path: str,
    old_str: str,
    new_str: str,
) -> TextEditResultSchema:
    assert client.portal is not None
    return client.portal.call(_writer(client, account).edit, path, old_str, new_str)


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

    edited = _edit(
        client,
        root_account,
        "/Projects/Garden/plan.html",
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


def test_real_path_refusals(client: TestClient, root_account: UserClient) -> None:
    create_text(client, "/Notes/plan.md", "alpha\nbeta\nalpha\n")
    with pytest.raises(TextEditFileNotFoundError) as missing:
        _edit(client, root_account, "/Notes/plam.md", "alpha", "x")
    assert "/Notes/plan.md" in missing.value.similar
    with pytest.raises(TextEditOverwriteRefusedError):
        _edit(client, root_account, "/Notes/plan.md", "", "replacement")
    with pytest.raises(TextEditAmbiguousMatchError):
        _edit(client, root_account, "/Notes/plan.md", "alpha", "gamma")
    with pytest.raises(TextEditNoMatchError):
        _edit(client, root_account, "/Notes/plan.md", "delta", "gamma")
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
        _edit(client, root_account, "/Notes/latin.txt", "lait", "the")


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
    edited = _edit(client, root_account, "/Notes/busy.md", "Queued", "Edited")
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
