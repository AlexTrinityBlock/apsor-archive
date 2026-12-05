"""SVG thumbnails: sandboxed rasterization, fallbacks, and backfill."""

import base64
import io
import os
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, text

from app.module.knowledge.dependencies import build_thumbnail_backfill
from app.module.knowledge.domain.thumbnail_domain import (
    GENERATOR_VERSION,
    MIN_READY_SVG_VERSION,
    SNAPSHOT_EXTENSIONS,
    SVG_MAX_SOURCE_BYTES,
    THUMBNAIL_EXTENSIONS,
    THUMBNAIL_MAX_EDGE,
    ThumbnailRenderError,
    is_snapshot_format,
    min_ready_version_for,
)
from app.module.knowledge.service import svg_raster_child, svg_rasterizer
from app.module.knowledge.service.svg_rasterizer import rasterize_svg
from app.module.knowledge.service.thumbnail_renderer import render_thumbnail

RED = (255, 0, 0)
WHITE = (255, 255, 255)


def _svg(body: str, *, width: int = 100, height: int = 50, head: str = "") -> bytes:
    return (
        f"{head}<svg xmlns='http://www.w3.org/2000/svg' "
        "xmlns:xlink='http://www.w3.org/1999/xlink' "
        f"width='{width}' height='{height}'>{body}</svg>"
    ).encode()


def _use_fan_out(depth: int, fan: int = 10) -> bytes:
    """``fan ** depth`` rectangles from a few kilobytes of nested ``<use>``."""
    levels = ["<g id='l0'><rect width='1' height='1'/></g>"]
    for level in range(1, depth + 1):
        uses = "".join(f"<use href='#l{level - 1}' x='{index}'/>" for index in range(fan))
        levels.append(f"<g id='l{level}'>{uses}</g>")
    return _svg("<defs>" + "".join(levels) + f"</defs><use href='#l{depth}'/>")


def _center(image: Image.Image) -> tuple[int, ...]:
    pixel = image.convert("RGB").getpixel((image.width // 2, image.height // 2))
    assert isinstance(pixel, tuple)
    return pixel


def _close(pixel: tuple[int, ...], expected: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= 24 for a, b in zip(pixel, expected, strict=False))


def _relative_to_child(path: Path) -> str:
    """A relative href that resolves to ``path`` from the child's working directory.

    The child runs in a fresh directory directly under the system temporary
    directory, so ``../`` plus the path relative to that directory reaches it.
    """
    return "../" + os.path.relpath(path, tempfile.gettempdir())


@pytest.fixture
def red_png(tmp_path: Path) -> Path:
    path = tmp_path / "secret.png"
    Image.new("RGB", (10, 10), RED).save(path)
    return path


def test_svg_is_a_rendered_format_not_a_text_snapshot() -> None:
    assert ".svg" in THUMBNAIL_EXTENSIONS
    assert ".svg" not in SNAPSHOT_EXTENSIONS
    assert not is_snapshot_format(".SVG")
    assert min_ready_version_for(".svg") == MIN_READY_SVG_VERSION
    assert MIN_READY_SVG_VERSION <= GENERATOR_VERSION


def test_a_normal_svg_is_rasterized_to_a_webp_picture() -> None:
    data = _svg("<rect width='200' height='100' fill='#ff0000'/>", width=200, height=100)
    rendered = render_thumbnail(data, ".svg")
    assert rendered is not None
    assert (rendered.width, rendered.height) == (THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE // 2)
    image = Image.open(io.BytesIO(rendered.data))
    assert image.format == "WEBP"
    assert _close(_center(image), RED)


def test_transparent_svg_is_drawn_on_white() -> None:
    image = rasterize_svg(_svg("<circle cx='5' cy='5' r='2'/>"))
    assert image.mode == "RGB"
    assert _close(_center(image), WHITE)


def test_pathological_use_fan_out_is_killed_by_the_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(ThumbnailRenderError) as error:
        rasterize_svg(_use_fan_out(5), timeout_seconds=0.3)
    assert error.value.code == "svg_timeout"
    assert time.monotonic() - started < 5


def test_exponential_use_fan_out_fails_fast_without_hanging() -> None:
    # 10 ** 11 elements from three kilobytes: refused by a limit, never drawn.
    started = time.monotonic()
    with pytest.raises(ThumbnailRenderError):
        rasterize_svg(_use_fan_out(11), timeout_seconds=5)
    assert time.monotonic() - started < 6


@pytest.mark.parametrize("scheme", ["absolute", "relative", "file"])
def test_local_files_are_never_loaded(red_png: Path, scheme: str) -> None:
    href = {
        "absolute": str(red_png),
        "relative": _relative_to_child(red_png),
        "file": red_png.as_uri(),
    }[scheme]
    for element in (
        f"<image width='100' height='50' preserveAspectRatio='none' xlink:href='{href}'/>",
        f"<image width='100' height='50' preserveAspectRatio='none' href='{href}'/>",
        "<filter id='f' x='0' y='0' width='1' height='1'>"
        f"<feImage preserveAspectRatio='none' xlink:href='{href}'/></filter>"
        "<rect width='100' height='50' filter='url(#f)'/>",
    ):
        assert _close(_center(rasterize_svg(_svg(element))), WHITE), element


def test_an_entity_cannot_smuggle_a_local_path(red_png: Path) -> None:
    head = f"<!DOCTYPE svg [<!ENTITY p '{red_png}'>]>"
    body = "<image width='100' height='50' preserveAspectRatio='none' href='&p;'/>"
    assert _close(_center(rasterize_svg(_svg(body, head=head))), WHITE)


@pytest.mark.parametrize("scheme", ["absolute", "relative", "file"])
def test_a_nested_data_svg_cannot_load_a_local_file(red_png: Path, scheme: str) -> None:
    # The cleaning keeps data: URLs, so an embedded SVG's own references are
    # resvg's responsibility. Pin that it never loads them, so a renderer
    # upgrade that starts resolving them fails here instead of leaking.
    href = {
        "absolute": str(red_png),
        "relative": _relative_to_child(red_png),
        "file": red_png.as_uri(),
    }[scheme]
    inner = _svg(
        f"<image width='100' height='50' preserveAspectRatio='none' href='{href}'/>"
        f"<image width='100' height='50' preserveAspectRatio='none' xlink:href='{href}'/>"
    )
    encoded = base64.b64encode(inner).decode()
    for url in (f"data:image/svg+xml;base64,{encoded}", f"data:image/svg+xml,{quote(inner)}"):
        outer = _svg(f"<image width='100' height='50' preserveAspectRatio='none' href='{url}'/>")
        assert _close(_center(rasterize_svg(outer)), WHITE), (scheme, url[:30])


def test_normal_drawings_with_text_render_under_the_memory_cap() -> None:
    body = (
        "<defs><linearGradient id='g'><stop offset='0' stop-color='#ff0000'/>"
        "<stop offset='1' stop-color='#ff0000'/></linearGradient>"
        "<filter id='b'><feGaussianBlur stdDeviation='2'/></filter></defs>"
        "<rect width='4000' height='2000' fill='url(#g)'/>"
        "<circle cx='600' cy='600' r='300' fill='#00ff00' filter='url(#b)'/>"
        "<text x='100' y='1800' font-size='120'>Latin 123 與中文</text>"
    )
    image = rasterize_svg(_svg(body, width=4000, height=2000))
    assert image.size == (640, 320)
    assert _close(_center(image), RED)


def test_at_most_one_child_runs_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    real_run = svg_rasterizer.subprocess.run
    lock = threading.Lock()
    running = 0
    peak = 0

    def counting_run(*args: Any, **kwargs: Any) -> Any:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        try:
            time.sleep(0.05)
            return real_run(*args, **kwargs)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(svg_rasterizer.subprocess, "run", counting_run)
    data = _svg("<rect width='100' height='50' fill='#ff0000'/>")
    with ThreadPoolExecutor(max_workers=4) as pool:
        images = list(pool.map(lambda _: rasterize_svg(data), range(4)))
    assert len(images) == 4
    assert peak == 1


def test_external_entities_are_refused(red_png: Path) -> None:
    head = f"<!DOCTYPE svg [<!ENTITY x SYSTEM '{red_png.as_uri()}'>]>"
    with pytest.raises(ThumbnailRenderError) as error:
        rasterize_svg(_svg("<text>&x;</text>", head=head))
    assert error.value.code == "svg_invalid"


def test_remote_references_are_never_fetched() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(0.5)
        port = server.getsockname()[1]
        url = f"http://127.0.0.1:{port}/pixel.png"
        body = (
            f"<image width='100' height='50' href='{url}'/>"
            f"<style>@import url('{url}');</style>"
            f"<rect width='100' height='50' fill='url({url}#p)'/>"
        )
        rasterize_svg(_svg(body))
        with pytest.raises(TimeoutError):
            server.accept()


def test_scripts_and_event_handlers_are_ignored() -> None:
    body = (
        "<rect id='r' width='100' height='50' fill='#ff0000' "
        "onload=\"this.setAttribute('fill', '#0000ff')\"/>"
        "<script>document.getElementById('r').setAttribute('fill', '#0000ff')</script>"
        "<foreignObject width='100' height='50'>"
        "<div xmlns='http://www.w3.org/1999/xhtml' style='background:#0000ff;"
        "width:100px;height:50px'></div></foreignObject>"
    )
    assert _close(_center(rasterize_svg(_svg(body))), RED)


def test_cleaning_keeps_fragment_and_data_references_only() -> None:
    cleaned = svg_raster_child.clean_svg(
        _svg(
            "<use href='#a'/><use xlink:href='#b'/>"
            "<image href='data:image/png;base64,AAAA'/>"
            "<image href='/etc/passwd'/><image xlink:href='https://example.com/x.png'/>"
            "<a href='javascript:alert(1)'/>"
        )
    )
    assert cleaned is not None
    assert "#a" in cleaned and "#b" in cleaned and "data:image/png" in cleaned
    for removed in ("/etc/passwd", "example.com", "javascript:"):
        assert removed not in cleaned


@pytest.mark.parametrize(
    "data",
    [b"", b"not xml at all", b"<html><body>hi</body></html>", b"<svg"],
    ids=["empty", "text", "html", "truncated"],
)
def test_invalid_input_raises_a_stable_code(data: bytes) -> None:
    with pytest.raises(ThumbnailRenderError) as error:
        rasterize_svg(data)
    assert error.value.code in {"svg_empty", "svg_invalid"}


def test_an_oversized_svg_keeps_a_text_snapshot() -> None:
    padding = "<!--" + "x" * SVG_MAX_SOURCE_BYTES + "-->"
    data = _svg(f"<rect width='100' height='50' fill='#ff0000'/>{padding}")
    rendered = render_thumbnail(data, ".svg")
    assert rendered is not None
    image = Image.open(io.BytesIO(rendered.data)).convert("RGB")
    # A drawn page of markup text, not the red picture.
    assert not _close(_center(image), RED)


def _thumbnail_row(owner_engine: Engine, file_id: int) -> dict[str, Any]:
    with owner_engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT status, error_code, attempts, generator_version "
                    "FROM file_thumbnail WHERE file_id = :id"
                ),
                {"id": file_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _upload_svg(client: TestClient, path: str, data: bytes) -> dict[str, Any]:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, "image/svg+xml")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_uploaded_svg_gets_a_picture_thumbnail(client: TestClient) -> None:
    file = _upload_svg(
        client,
        "/art/flag.svg",
        _svg("<rect width='300' height='150' fill='#ff0000'/>", width=300, height=150),
    )
    assert file["thumbnail"] is not None
    image = client.get(f"/api/v1/files/{file['id']}/thumbnail")
    assert image.status_code == 200
    assert _close(_center(Image.open(io.BytesIO(image.content))), RED)


def test_backfill_rasterizes_older_svg_text_snapshots(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file = _upload_svg(client, "/art/old.svg", _svg("<rect width='100' height='50'/>"))
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE file_thumbnail SET generator_version = 4"))
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    assert client.portal.call(backfill.count_candidates) == 1
    assert client.portal.call(backfill.drain) == 1
    row = _thumbnail_row(owner_engine, int(file["id"]))
    assert row["status"] == "ready"
    assert row["generator_version"] == GENERATOR_VERSION
    assert client.portal.call(backfill.count_candidates) == 0


def test_a_failing_svg_is_recorded_and_retried_only_to_the_limit(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    file = _upload_svg(client, "/art/broken.svg", b"<svg xmlns='http://www.w3.org/2000/svg'")
    row = _thumbnail_row(owner_engine, int(file["id"]))
    assert row["status"] == "failed"
    assert row["error_code"] == "svg_invalid"
    backfill = build_thumbnail_backfill(client.app.state, client.app.state.db)
    for _ in range(5):
        client.portal.call(backfill.drain)
    assert _thumbnail_row(owner_engine, int(file["id"]))["attempts"] == 3
