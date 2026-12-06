"""WebP file thumbnails: rendering, reuse, caching, isolation, and backfill."""

import io
import zipfile
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfWriter
from sqlalchemy import Engine, text

from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.knowledge.dependencies import build_thumbnail_backfill
from app.module.knowledge.domain.thumbnail_domain import (
    GENERATOR_VERSION,
    MIN_READY_GENERATOR_VERSION,
    MIN_READY_SNAPSHOT_VERSION,
    MIN_READY_TEXT_HEAD_VERSION,
    SNAPSHOT_FONT_PATHS,
    THUMBNAIL_EXTENSIONS,
    THUMBNAIL_MAX_EDGE,
    RenderedThumbnail,
    ThumbnailRenderError,
    markdown_snapshot_lines,
    mask_env_text,
    min_ready_version_for,
    plain_snapshot_lines,
    thumbnail_version,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from app.module.knowledge.schema.file_schema import FileSchema
from app.module.knowledge.service.file_service import ALLOWED_EXTENSIONS
from app.module.knowledge.service.thumbnail_renderer import render_thumbnail
from tests.conftest import UserClient, rls_connection
from tests.helpers import build_pptx_deck


class _FakeVisionExtractor:
    """Offline vision stand-in so image and scanned-PDF uploads index text."""

    configured = True
    model_name = "fake-vision"

    async def extract(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        mode: Literal["image", "document"] = "image",
    ) -> VisionDocument:
        del data, mime_type, system_prompt, mode
        return VisionDocument(
            text="A landscape photo of hills.",
            caption="Hills",
            ocr_text="",
            title="Hills",
            summary="A landscape photo.",
            document_type="photo",
            tags=["photo"],
            language="en",
            description="Rolling hills under a clear sky.",
            tables=[],
        )


class _CountingRenderer:
    """Wraps the real renderer and counts how often it actually runs."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, data: bytes, extension: str) -> RenderedThumbnail | None:
        self.calls += 1
        return render_thumbnail(data, extension)


def _png(width: int, height: int) -> bytes:
    image = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _blank_pdf(width: float = 612, height: float = 792) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=height)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _office_package(deck: bytes, *, preview: bool, blank: bool = False) -> bytes:
    """Rewrite a package without its preview parts, optionally adding one."""
    source = zipfile.ZipFile(io.BytesIO(deck))
    target_buffer = io.BytesIO()
    with zipfile.ZipFile(target_buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            if item.filename.startswith("docProps/thumbnail"):
                continue
            target.writestr(item, source.read(item.filename))
        if preview:
            image = io.BytesIO()
            picture = Image.new("RGB", (256, 192), (255, 255, 255) if blank else (40, 90, 160))
            if not blank:
                ImageDraw.Draw(picture).rectangle((24, 24, 160, 120), fill=(240, 200, 60))
            picture.save(image, format="JPEG")
            target.writestr("docProps/thumbnail.jpeg", image.getvalue())
    return target_buffer.getvalue()


def _upload(
    client: TestClient,
    path: str,
    data: bytes,
    mime_type: str,
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, mime_type)},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _thumbnail_rows(owner_engine: Engine) -> dict[int, dict[str, Any]]:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT file_id, status, error_code, attempts, generator_version "
                "FROM file_thumbnail"
            )
        ).mappings()
        return {int(row["file_id"]): dict(row) for row in rows}


@pytest.fixture
def vision(client: TestClient) -> None:
    client.app.state.vision_extractor = _FakeVisionExtractor()


@pytest.mark.usefixtures("vision")
def test_async_image_upload_renders_a_cacheable_webp(client: TestClient) -> None:
    response = client.post(
        "/api/v1/files/async",
        data={"path": "/photos/hills.png"},
        files={"file": ("hills.png", _png(2000, 1000), "image/png")},
    )
    assert response.status_code == 202, response.text
    assert client.portal.call(client.app.state.ingest_worker.run_once) is True
    job = client.get(f"/api/v1/files/ingest-jobs/{response.json()['id']}").json()
    assert job["status"] == "ready", job
    file_id = int(job["file_id"])

    file = client.get(f"/api/v1/files/{file_id}").json()
    thumbnail = file["thumbnail"]
    assert thumbnail["width"] == THUMBNAIL_MAX_EDGE
    assert thumbnail["height"] == THUMBNAIL_MAX_EDGE // 2
    assert len(thumbnail["version"]) == 16

    listing = client.get("/api/v1/paths", params={"path": "/photos"})
    assert listing.status_code == 200, listing.text
    [listed] = listing.json()["files"]
    assert listed["thumbnail"] == thumbnail

    image = client.get(
        f"/api/v1/files/{file_id}/thumbnail",
        params={"v": thumbnail["version"]},
    )
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/webp"
    assert image.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert image.headers["vary"] == "Cookie"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert len(image.content) <= 12 * 1024
    decoded = Image.open(io.BytesIO(image.content))
    assert decoded.format == "WEBP"
    assert decoded.size == (thumbnail["width"], thumbnail["height"])

    unversioned = client.get(f"/api/v1/files/{file_id}/thumbnail")
    assert unversioned.headers["cache-control"] == "private, max-age=0, must-revalidate"
    etag = unversioned.headers["etag"]
    assert etag.startswith('"') and not etag.startswith("W/")

    cached = client.get(
        f"/api/v1/files/{file_id}/thumbnail",
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304
    assert cached.content == b""


@pytest.mark.usefixtures("vision")
def test_pdf_thumbnail_keeps_the_page_aspect(client: TestClient) -> None:
    file = _upload(client, "/docs/letter.pdf", _blank_pdf(), "application/pdf")
    thumbnail = file["thumbnail"]
    assert thumbnail is not None
    assert thumbnail["height"] == THUMBNAIL_MAX_EDGE
    assert thumbnail["width"] == round(THUMBNAIL_MAX_EDGE * 612 / 792)


def test_office_files_use_their_embedded_preview(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    with_preview = _upload(
        client,
        "/slides/with-preview.pptx",
        _office_package(build_pptx_deck(), preview=True),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    assert with_preview["thumbnail"] == {
        "version": with_preview["thumbnail"]["version"],
        "width": 256,
        "height": 192,
    }

    # Without an embedded preview the first slide is drawn as a snapshot.
    without_preview = _upload(
        client,
        "/slides/plain.pptx",
        _office_package(build_pptx_deck(), preview=False),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    snapshot = without_preview["thumbnail"]
    assert snapshot is not None
    assert snapshot["width"] == THUMBNAIL_MAX_EDGE
    assert snapshot["height"] < snapshot["width"]
    rows = _thumbnail_rows(owner_engine)
    assert rows[int(without_preview["id"])]["status"] == "ready"
    assert rows[int(without_preview["id"])]["generator_version"] == GENERATOR_VERSION


def test_blank_embedded_office_preview_falls_back_to_a_snapshot(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    # python-docx/python-pptx templates and some exporters embed a plain white
    # placeholder; a blank card is worse than the drawn first slide.
    blank = _upload(
        client,
        "/slides/blank-preview.pptx",
        _office_package(build_pptx_deck(), preview=True, blank=True),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    assert blank["thumbnail"] is not None
    assert blank["thumbnail"]["width"] == THUMBNAIL_MAX_EDGE
    assert _thumbnail_rows(owner_engine)[int(blank["id"])]["status"] == "ready"


def _xlsx() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["Month", "Income", "Spend"])
    for month in range(1, 13):
        sheet.append([f"2026-{month:02d}", 1000 * month, 400 * month])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _docx() -> bytes:
    document = Document()
    document.add_heading("Trip report", 0)
    document.add_paragraph("We walked along the river and saw the old houses.")
    buffer = io.BytesIO()
    document.save(buffer)
    # python-docx embeds a blank placeholder preview, so the snapshot is drawn.
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("path", "data", "mime_type", "portrait"),
    [
        ("/notes/plain.txt", b"Plain text notes.\nSecond line.", "text/plain", True),
        (
            "/notes/recipes.md",
            "# Recipes 食譜\n\n- flour\n- water\n\n> Knead well.".encode(),
            "text/markdown",
            True,
        ),
        ("/data/config.json", b'{"name": "apsor", "items": [1, 2]}', "application/json", True),
        ("/data/table.csv", b"name,age\nAda,36\nAlan,41\n", "text/csv", False),
        (
            "/data/budget.xlsx",
            _xlsx(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            False,
        ),
        (
            "/docs/trip.docx",
            _docx(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            True,
        ),
    ],
    ids=["txt", "md", "json", "csv", "xlsx", "docx"],
)
def test_text_and_table_formats_get_a_snapshot(
    client: TestClient,
    path: str,
    data: bytes,
    mime_type: str,
    portrait: bool,
) -> None:
    file = _upload(client, path, data, mime_type)
    thumbnail = file["thumbnail"]
    assert thumbnail is not None, path
    assert max(thumbnail["width"], thumbnail["height"]) == THUMBNAIL_MAX_EDGE
    assert (thumbnail["height"] > thumbnail["width"]) is portrait

    image = client.get(f"/api/v1/files/{file['id']}/thumbnail")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/webp"
    assert len(image.content) <= 12 * 1024
    decoded = Image.open(io.BytesIO(image.content))
    assert decoded.format == "WEBP"
    # Something was drawn: a snapshot is never a blank sheet.
    low, high = decoded.convert("L").getextrema()
    assert isinstance(low, int) and isinstance(high, int)
    assert high - low > 60


def test_every_ingestible_format_is_a_thumbnail_candidate() -> None:
    assert ALLOWED_EXTENSIONS <= THUMBNAIL_EXTENSIONS


def test_markdown_snapshot_keeps_structure_and_drops_markup() -> None:
    lines = markdown_snapshot_lines(
        "---\ntitle: hidden\n---\n# Title\n\n\n\nSee **[docs](http://x)**.\n"
        "- item\n  - nested\n> quote\n```\ncode()\n```\n---\n|a|b|\n|---|---|\n"
    )
    assert [(line.text, line.style, line.indent) for line in lines] == [
        ("Title", "title", 0),
        ("", "body", 0),
        ("See docs.", "body", 0),
        ("• item", "body", 1),
        ("• nested", "body", 2),
        ("quote", "quote", 0),
        ("code()", "code", 0),
        ("", "rule", 0),
        ("a   b", "body", 0),
    ]


def test_env_snapshot_never_shows_values() -> None:
    assert mask_env_text("API_KEY=sk-secret") == "API_KEY=" + "•" * 6
    assert mask_env_text("EMPTY=") == "EMPTY="
    assert mask_env_text("# comment = kept") == "# comment =" + "•" * 6
    assert mask_env_text("# just a note") == "# just a note"
    lines = plain_snapshot_lines("A=1\nB=two\n\n", mask_values=True)
    assert [line.text for line in lines] == ["A=" + "•" * 6, "B=" + "•" * 6]
    assert render_thumbnail(b"TOKEN=abc123\n", ".env") is not None


def test_binary_text_file_records_a_failure_not_a_picture() -> None:
    with pytest.raises(ThumbnailRenderError) as raised:
        render_thumbnail(b"\x00\x01binary", ".txt")
    assert raised.value.code == "text_binary"


def test_missing_thumbnail_is_a_404(client: TestClient, owner_engine: Engine) -> None:
    def nothing(data: bytes, extension: str) -> RenderedThumbnail | None:
        del data, extension
        return None

    client.app.state.thumbnail_renderer = nothing
    file = _upload(client, "/notes/plain.txt", b"Plain text notes.", "text/plain")
    assert file["thumbnail"] is None
    assert _thumbnail_rows(owner_engine)[int(file["id"])]["status"] == "none"

    missing = client.get(f"/api/v1/files/{file['id']}/thumbnail")
    assert missing.status_code == 404
    assert missing.json()["error"] == "thumbnail_not_found"

    unknown = client.get("/api/v1/files/999999/thumbnail")
    assert unknown.status_code == 404
    assert unknown.json()["error"] == "file_not_found"


@pytest.mark.usefixtures("vision")
def test_render_failure_never_fails_the_ingest(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    def broken(data: bytes, extension: str) -> RenderedThumbnail | None:
        del data, extension
        raise ThumbnailRenderError("image_unreadable")

    client.app.state.thumbnail_renderer = broken
    file = _upload(client, "/photos/broken.png", _png(64, 64), "image/png")
    assert file["thumbnail"] is None
    row = _thumbnail_rows(owner_engine)[int(file["id"])]
    assert row["status"] == "failed"
    assert row["error_code"] == "image_unreadable"


@pytest.mark.usefixtures("vision")
def test_copy_move_and_folder_copy_reuse_the_thumbnail(client: TestClient) -> None:
    renderer = _CountingRenderer()
    client.app.state.thumbnail_renderer = renderer
    original = _upload(client, "/album/a/hills.png", _png(800, 600), "image/png")
    assert renderer.calls == 1
    version = original["thumbnail"]["version"]

    copied = client.post(
        f"/api/v1/files/{original['id']}/copy",
        json={"path": "/album/b/hills.png"},
    )
    assert copied.status_code in (200, 201), copied.text
    assert copied.json()["thumbnail"]["version"] == version

    moved = client.post(
        f"/api/v1/files/{original['id']}/move",
        json={"path": "/album/c/hills.png"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["thumbnail"]["version"] == version

    folder = client.post(
        "/api/v1/folders/copy",
        json={"path": "/album/c", "target_path": "/album/d"},
    )
    assert folder.status_code == 201, folder.text
    listing = client.get("/api/v1/paths", params={"path": "/album/d"}).json()
    [copied_in_folder] = listing["files"]
    assert copied_in_folder["thumbnail"]["version"] == version

    reuploaded = _upload(client, "/album/e/hills.png", _png(800, 600), "image/png")
    assert reuploaded["thumbnail"]["version"] == version
    assert renderer.calls == 1


def _png_claiming(width: int, height: int) -> bytes:
    """A real 1x1 PNG whose IHDR header claims a different canvas size."""
    data = bytearray(_png(1, 1))
    # Signature (8) + chunk length (4) + "IHDR" (4), then width and height.
    data[16:24] = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    data[29:33] = zlib.crc32(bytes(data[12:29])).to_bytes(4, "big")
    return bytes(data)


@pytest.mark.parametrize("edge", [7_000, 30_000])
def test_oversized_images_fail_before_decoding(edge: int) -> None:
    # Pixel bombs must fail cleanly without Pillow's DecompressionBombWarning,
    # which the suite treats as an error.
    with pytest.raises(ThumbnailRenderError) as raised:
        render_thumbnail(_png_claiming(edge, edge), ".png")
    assert raised.value.code == "image_too_large"


@pytest.mark.usefixtures("vision")
def test_backfill_restores_missing_thumbnails_for_every_account(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    member = user_client_factory()
    member.client.app.state.vision_extractor = _FakeVisionExtractor()
    mine = _upload(client, "/photos/mine.png", _png(400, 300), "image/png")
    theirs = _upload(member.client, "/photos/theirs.png", _png(300, 400), "image/png")
    notes = _upload(client, "/notes/now-visual.txt", b"Text gets a snapshot.", "text/plain")
    with owner_engine.begin() as connection:
        connection.execute(text("DELETE FROM file_thumbnail"))

    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    assert client.portal.call(backfill.count_candidates) == 3
    assert client.portal.call(backfill.drain) == 3
    rows = _thumbnail_rows(owner_engine)
    assert rows[int(mine["id"])]["status"] == "ready"
    assert rows[int(theirs["id"])]["status"] == "ready"
    assert rows[int(notes["id"])]["status"] == "ready"
    assert client.portal.call(backfill.drain) == 0

    restored = client.get(f"/api/v1/files/{mine['id']}").json()["thumbnail"]
    assert restored is not None


@pytest.mark.usefixtures("vision")
def test_backfill_renders_older_empty_rows_but_keeps_older_pictures(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    renderer = _CountingRenderer()
    client.app.state.thumbnail_renderer = renderer
    photo = _upload(client, "/photos/kept.png", _png(200, 100), "image/png")
    sheet = _upload(client, "/data/old.csv", b"a,b\n1,2\n", "text/csv")
    # Simulate generator 2: the photo was ready, the CSV had no picture.
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE file_thumbnail SET generator_version = 2"))
        connection.execute(
            text(
                "UPDATE file_thumbnail SET status = 'none', data = NULL, sha256 = NULL, "
                "width = NULL, height = NULL WHERE file_id = :id"
            ),
            {"id": int(sheet["id"])},
        )
    calls = renderer.calls
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    assert client.portal.call(backfill.count_candidates) == 1
    assert client.portal.call(backfill.drain) == 1
    assert renderer.calls == calls + 1
    rows = _thumbnail_rows(owner_engine)
    assert rows[int(sheet["id"])]["status"] == "ready"
    assert rows[int(sheet["id"])]["generator_version"] == GENERATOR_VERSION
    assert rows[int(photo["id"])]["generator_version"] == 2
    assert client.portal.call(backfill.count_candidates) == 0


@pytest.mark.usefixtures("vision")
def test_backfill_redraws_older_ready_snapshots_but_keeps_older_photos(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    renderer = _CountingRenderer()
    client.app.state.thumbnail_renderer = renderer
    photo = _upload(client, "/photos/kept.png", _png(200, 100), "image/png")
    notes = _upload(client, "/notes/mixed.txt", "Latin 123 與中文".encode(), "text/plain")
    # Generator 3 snapshots drew Latin text as boxes; its photos are fine.
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE file_thumbnail SET generator_version = 3"))
    calls = renderer.calls
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    assert client.portal.call(backfill.count_candidates) == 1
    assert client.portal.call(backfill.drain) == 1
    assert renderer.calls == calls + 1
    rows = _thumbnail_rows(owner_engine)
    assert rows[int(notes["id"])]["status"] == "ready"
    assert rows[int(notes["id"])]["generator_version"] == GENERATOR_VERSION
    assert rows[int(photo["id"])]["generator_version"] == 3
    assert client.portal.call(backfill.count_candidates) == 0


@pytest.mark.usefixtures("vision")
def test_backfill_refreshes_an_outdated_row_from_an_identical_file(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    # A copy whose own row predates MIN_READY_GENERATOR_VERSION, beside a
    # byte-identical file with a current thumbnail: the reuse path must
    # replace the old row, not report success and leave it for every scan.
    renderer = _CountingRenderer()
    client.app.state.thumbnail_renderer = renderer
    fresh = _upload(client, "/photos/a.png", _png(200, 100), "image/png")
    stale = _upload(client, "/photos/b.png", _png(200, 100), "image/png")
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE file_thumbnail SET generator_version = 1, width = 1 "
                "WHERE file_id = :id"
            ),
            {"id": int(stale["id"])},
        )
    calls = renderer.calls
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    assert client.portal.call(backfill.count_candidates) == 1
    assert client.portal.call(backfill.drain) == 1
    assert renderer.calls == calls
    rows = _thumbnail_rows(owner_engine)
    assert rows[int(stale["id"])]["generator_version"] == GENERATOR_VERSION
    assert rows[int(stale["id"])]["generator_version"] == (
        rows[int(fresh["id"])]["generator_version"]
    )
    assert client.portal.call(backfill.count_candidates) == 0


def test_min_ready_version_is_stricter_for_snapshot_formats() -> None:
    assert min_ready_version_for(".MD") == MIN_READY_TEXT_HEAD_VERSION
    assert min_ready_version_for(".xlsx") == MIN_READY_SNAPSHOT_VERSION
    assert min_ready_version_for(".png") == MIN_READY_GENERATOR_VERSION
    assert MIN_READY_SNAPSHOT_VERSION <= GENERATOR_VERSION


def test_installed_snapshot_font_draws_latin_punctuation_and_cjk() -> None:
    path = next((p for p in SNAPSHOT_FONT_PATHS if Path(p).is_file()), None)
    if path is None:
        pytest.skip("no snapshot font installed on this host")
    font = ImageFont.truetype(path, 24)

    def glyph(char: str) -> bytes:
        canvas = Image.new("L", (40, 40))
        ImageDraw.Draw(canvas).text((4, 4), char, font=font, fill=255)
        return canvas.tobytes()

    # A missing glyph renders as the font's .notdef box; every sample must
    # differ from it, so no character of a mixed line is drawn as a box.
    notdef = glyph("\U0010fffd")
    for sample in ("A", "z", "7", "•", "—", "中", "简", "體", "，"):
        assert glyph(sample) != notdef, sample


@pytest.mark.usefixtures("vision")
def test_backfill_stops_after_the_attempt_limit(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file = _upload(client, "/photos/flaky.png", _png(64, 64), "image/png")

    def broken(data: bytes, extension: str) -> RenderedThumbnail | None:
        del data, extension
        raise ThumbnailRenderError("image_unreadable")

    client.app.state.thumbnail_renderer = broken
    with owner_engine.begin() as connection:
        connection.execute(text("DELETE FROM file_thumbnail"))
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    for _ in range(5):
        client.portal.call(backfill.drain)
    row = _thumbnail_rows(owner_engine)[int(file["id"])]
    assert row["status"] == "failed"
    assert row["attempts"] == 3


@pytest.mark.usefixtures("vision")
def test_other_accounts_cannot_read_a_thumbnail(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
) -> None:
    file = _upload(client, "/photos/private.png", _png(200, 200), "image/png")
    version = file["thumbnail"]["version"]
    assert thumbnail_version("a" * 64) == "a" * 16

    member = user_client_factory()
    denied = member.client.get(
        f"/api/v1/files/{file['id']}/thumbnail",
        params={"v": version},
    )
    assert denied.status_code == 404
    assert denied.json()["error"] == "file_not_found"


@pytest.mark.usefixtures("vision")
def test_rls_hides_thumbnail_rows_from_other_accounts(
    client: TestClient,
    root_account: UserClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    _upload(client, "/photos/rls.png", _png(120, 90), "image/png")
    member = user_client_factory()
    with rls_connection(owner_engine, user_id=member.user_id, role="user") as connection:
        hidden = connection.execute(text("SELECT count(*) FROM file_thumbnail")).scalar_one()
    with rls_connection(owner_engine, user_id=root_account.user_id, role="root") as connection:
        visible = connection.execute(text("SELECT count(*) FROM file_thumbnail")).scalar_one()
    assert hidden == 0
    assert visible == 1


@pytest.mark.usefixtures("vision")
def test_present_resource_exposes_the_thumbnail_to_the_ui_only(client: TestClient) -> None:
    file = _upload(client, "/photos/presented.png", _png(640, 480), "image/png")
    schema = FileSchema.model_validate(file)

    class _Files:
        async def get_file(self, file_id: int) -> FileSchema:
            assert file_id == schema.id
            return schema

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield SimpleNamespace(file_service=_Files())

    registry = AgentToolRegistry(scope)

    async def run() -> Any:
        return await registry.execute(
            "present_resource",
            {"resource_type": "file", "resource_id": schema.id},
            call_id="call-1",
            max_chars=4000,
        )

    outcome = client.portal.call(run)
    assert outcome.status == "ok", outcome.content
    assert outcome.resource is not None
    assert outcome.resource["thumbnail"] == file["thumbnail"]
    assert file["thumbnail"]["version"] not in outcome.content
