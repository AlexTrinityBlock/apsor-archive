"""read_file(read_image=true) on SVG drawings: verbatim text plus a sandboxed render.

The renderer is the real sandboxed resvg child; the chat provider is always a
fake. The pure tests cover the knowledge-side report (size tier, upscale cap,
parse error position, skipped references, unsupported elements, blank
pictures, timeout, busy slot, redaction) and the agent's render cache (hit,
TTL, failure TTL, size cap, authorization before any lookup, no session held
while rendering, stable replays) on the memory fallback. The integration
tests run real turns against the disposable database.
"""

import asyncio
import base64
import io
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.infrastructure.cache import memory_cache
from app.infrastructure.cache.resilient_cache import ResilientCache
from app.module.agent.domain.agent_domain import KIND_TOOL_RESULT, TranscriptEntry
from app.module.agent.domain.tool_catalog import (
    TOOLS_VERSION,
    latest_tool_definitions,
    tool_definitions,
)
from app.module.agent.domain.tool_image_domain import (
    READ_IMAGE_MAX_BYTES,
    SVG_RENDER_CACHE_TTL_SECONDS,
    SVG_RENDER_FAILURE_TTL_SECONDS,
    TOOL_IMAGE_UNAVAILABLE_TEXT,
    ToolImageRef,
    apply_tool_images,
)
from app.module.agent.protocol.tool_image_protocol import (
    StoredThumbnail,
    ToolImageReaderProtocol,
)
from app.module.agent.service.tool_image_service import (
    SHARED_TOOL_IMAGE_CACHE,
    ToolImageService,
    svg_tool_image,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.exception.domain_error import FileRecordNotFoundError
from app.module.knowledge.service import svg_rasterizer
from app.module.knowledge.service.svg_rasterizer import (
    redact_render_message,
    render_svg_for_reading,
)
from app.shared.spooled_file import SpooledFile
from app.shared.svg_render import (
    SVG_READ_MAX_EDGE,
    SVG_READ_MIN_EDGE,
    SvgRendering,
    SvgRenderReport,
)
from tests.conftest import UserClient
from tests.test_agent_read_file_image import (
    _conversation,
    _send,
    _tool_entry,
    _tool_message,
    _view_turn,
)

NS = "xmlns='http://www.w3.org/2000/svg' xmlns:xlink='http://www.w3.org/1999/xlink'"


def _svg(body: str, *, width: int = 200, height: int = 100) -> bytes:
    return f"<svg {NS} width='{width}' height='{height}'>\n{body}\n</svg>\n".encode()


def _drawing(label: str) -> bytes:
    """A red box on white with a unique comment, so every test has its own bytes."""
    return _svg(f"<!-- {label} -->\n<rect x='20' y='20' width='80' height='40' fill='#ff0000'/>")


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


def _decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


@pytest.fixture(autouse=True)
def _fresh_rendition_cache() -> None:
    SHARED_TOOL_IMAGE_CACHE.clear()


# ---------------------------------------------------------------------------
# Knowledge side: the sandboxed render and its report
# ---------------------------------------------------------------------------


def test_render_reports_size_and_counts() -> None:
    rendering = render_svg_for_reading(_drawing("report"))
    report = rendering.report
    assert report.status == "ok"
    assert report.renderer.startswith("resvg ")
    assert rendering.png is not None
    image = _decode(rendering.png)
    assert image.format == "PNG"
    assert (report.width, report.height) == image.size
    # A 200 x 100 drawing is drawn at the minimum long edge (within 4x).
    assert max(image.size) == SVG_READ_MIN_EDGE
    assert report.blank is False
    assert report.skipped_external == 0
    assert report.unsupported == {}


def test_long_edge_is_at_most_1568_and_upscaling_is_capped() -> None:
    huge = render_svg_for_reading(
        _svg("<rect width='5000' height='3000' fill='#00f'/>", width=5000, height=3000)
    )
    assert huge.report.status == "ok"
    assert max(huge.report.width, huge.report.height) == SVG_READ_MAX_EDGE == 1568
    middle = render_svg_for_reading(
        _svg("<rect width='10' height='10' fill='#00f'/>", width=1000, height=500)
    )
    assert (middle.report.width, middle.report.height) == (1000, 500)
    # A 24 px icon is drawn at most 4x larger, not at the 768 minimum.
    icon = render_svg_for_reading(
        f"<svg {NS} viewBox='0 0 24 12'><rect width='12' height='12' fill='#0f0'/></svg>".encode()
    )
    assert (icon.report.width, icon.report.height) == (96, 48)


def test_parse_error_reports_the_line_and_a_one_based_column() -> None:
    rendering = render_svg_for_reading(f"<svg {NS}>\n<g>\n<rect/>\n</svg>".encode())
    assert rendering.png is None
    assert rendering.report.status == "parse_error"
    assert rendering.report.line == 4
    # "</svg>" closes the wrong element at its first character.
    assert rendering.report.column == 3


def test_external_references_are_counted_as_skipped() -> None:
    rendering = render_svg_for_reading(
        _svg(
            "<rect width='50' height='50' fill='#f00'/>"
            "<image width='10' height='10' href='https://example.com/x.png'/>"
            "<use href='#local'/>"
        )
    )
    assert rendering.report.status == "ok"
    assert rendering.report.skipped_external == 1


def test_script_and_foreign_object_are_reported_unsupported() -> None:
    rendering = render_svg_for_reading(
        _svg(
            "<rect width='50' height='50' fill='#f00'/><text x='5' y='90'>Hi</text>"
            "<script>alert(1)</script><script>2</script>"
            "<foreignObject width='10' height='10'/>"
        )
    )
    assert rendering.report.status == "ok"
    assert rendering.report.unsupported == {"foreignObject": 1, "script": 2}
    assert rendering.report.text_elements == 1


def test_an_empty_drawing_is_blank_not_a_failure() -> None:
    rendering = render_svg_for_reading(_svg("<g/>"))
    assert rendering.report.status == "ok"
    assert rendering.report.blank is True
    assert rendering.png is not None


def test_timeout_and_oversized_input_have_their_own_status() -> None:
    levels = ["<g id='l0'><rect width='1' height='1'/></g>"]
    for level in range(1, 9):
        uses = "".join(f"<use href='#l{level - 1}' x='{index}'/>" for index in range(10))
        levels.append(f"<g id='l{level}'>{uses}</g>")
    fan_out = _svg("<defs>" + "".join(levels) + "</defs><use href='#l8'/>")
    rendering = render_svg_for_reading(fan_out, timeout_seconds=0.5)
    assert rendering.png is None
    assert rendering.report.status in {"timeout", "render_error"}
    assert render_svg_for_reading(None).report.status == "too_large_input"


def test_a_render_that_cannot_get_the_slot_is_busy() -> None:
    assert svg_rasterizer._CHILD_SLOT.acquire(timeout=5)
    try:
        rendering = render_svg_for_reading(_drawing("busy"), slot_wait=0.05)
    finally:
        svg_rasterizer._CHILD_SLOT.release()
    assert rendering.png is None
    assert rendering.report.status == "busy"


def test_render_error_messages_are_redacted() -> None:
    message = redact_render_message("failed to load /home/someone/secret.png from https://x.y/z")
    assert "/home" not in message and "https" not in message and "secret" not in message
    assert redact_render_message("SVG has an invalid size") == "SVG has an invalid size"
    rendering = render_svg_for_reading(f"<svg {NS} width='0' height='10'/>".encode())
    assert rendering.report.status == "render_error"
    assert rendering.report.message


# ---------------------------------------------------------------------------
# Agent side: attached bytes, mime type, and the catalog
# ---------------------------------------------------------------------------


def test_a_large_render_is_re_encoded_within_the_read_budget() -> None:
    buffer = io.BytesIO()
    Image.effect_noise((1568, 1200), 90).convert("RGB").save(buffer, format="PNG")
    png = buffer.getvalue()
    assert len(png) > READ_IMAGE_MAX_BYTES
    image = svg_tool_image(png)
    assert image.mime_type == "image/jpeg"
    assert len(image.data) <= READ_IMAGE_MAX_BYTES
    small = svg_tool_image(render_svg_for_reading(_drawing("small")).png or b"")
    assert small.mime_type == "image/png"


def test_replayed_data_urls_name_the_bytes_actually_sent() -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (1, 2, 3)).save(buffer, format="JPEG")
    ref = ToolImageRef(
        file_id=1,
        variant="svg",
        source="original",
        source_sha256="a" * 64,
        mime_type="image/png",
        width=4,
        height=4,
        size_bytes=1,
        sha256="b" * 64,
    )
    entry = TranscriptEntry(
        id=1,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "c", "content": "<tool_result/>"},),
        data={"image_ref": ref.to_data()},
    )
    enriched = apply_tool_images([entry], {1: buffer.getvalue()}, vision_enabled=True)
    url = enriched[0].messages[0]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")


def test_read_file_is_always_the_latest_definition() -> None:
    assert TOOLS_VERSION == "archive-tools-v40"
    current = next(t for t in tool_definitions() if t["function"]["name"] == "read_file")
    frozen = [
        {"type": "function", "function": {"name": "read_file", "description": "old"}},
        {"type": "function", "function": {"name": "read_path", "description": "old too"}},
    ]
    # archive-tools-v38: every tool is the latest, not only read_file.
    latest = latest_tool_definitions(frozen)
    assert latest == tool_definitions()
    assert current in latest and frozen[1] not in latest
    assert "SVG" in json.dumps(current)


# ---------------------------------------------------------------------------
# Agent side: the render cache (memory fallback of the resilient cache)
# ---------------------------------------------------------------------------


class _Reader:
    """An owner-scoped reader stand-in that records what was asked."""

    def __init__(self, path: Path, *, allowed: bool = True) -> None:
        self.path = path
        self.allowed = allowed
        self.calls: list[str] = []

    @asynccontextmanager
    async def spool_original(self, file_id: int, *, max_bytes: int) -> AsyncIterator[SpooledFile]:
        self.calls.append("spool")
        yield SpooledFile(path=self.path, size=self.path.stat().st_size, sha256="s" * 64)

    async def read_thumbnail(self, file_id: int) -> StoredThumbnail | None:
        return None

    async def original_hash(self, file_id: int) -> str:
        self.calls.append("authorize")
        if not self.allowed:
            raise FileRecordNotFoundError(file_id)
        return "h" * 64


class _Scope:
    """A reader scope that counts open sessions."""

    def __init__(self, tmp_path: Path, data: bytes, *, allowed: bool = True) -> None:
        path = tmp_path / "drawing.svg"
        path.write_bytes(data)
        self.reader = _Reader(path, allowed=allowed)
        self.open = 0

    def __call__(self) -> AbstractAsyncContextManager[ToolImageReaderProtocol]:
        return self._scope()

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[ToolImageReaderProtocol]:
        self.open += 1
        try:
            yield self.reader
        finally:
            self.open -= 1


class _Renderer:
    version = "fake-resvg 1"

    def __init__(self, report: SvgRenderReport | None = None) -> None:
        self.report = report
        self.calls = 0
        self.scope: _Scope | None = None
        self.sessions_open_while_rendering: list[int] = []

    def render(self, data: bytes | None) -> SvgRendering:
        self.calls += 1
        if self.scope is not None:
            self.sessions_open_while_rendering.append(self.scope.open)
        if self.report is not None:
            return SvgRendering(None, self.report)
        return render_svg_for_reading(data)


class _RecordingCache(ResilientCache):
    def __init__(self) -> None:
        super().__init__(primary=None)
        self.reads: list[str] = []

    async def get_json(self, key: str) -> Any:
        self.reads.append(key)
        return await super().get_json(key)


def _service(
    renderer: _Renderer,
    cache: ResilientCache,
    scope: _Scope,
    *,
    user_id: int = 7,
    max_bytes: int = 1_500_000,
) -> ToolImageService:
    renderer.scope = scope
    return ToolImageService(
        user_id=user_id,
        reader_scope=scope,
        svg_renderer=renderer,
        render_cache=cache,
        svg_cache_max_bytes=max_bytes,
    )


def test_second_read_is_a_cache_hit_until_the_ttl_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1_000.0]
    monkeypatch.setattr(memory_cache.time, "monotonic", lambda: clock[0])
    renderer = _Renderer()
    scope = _Scope(tmp_path, _drawing("ttl"))
    service = _service(renderer, ResilientCache(primary=None), scope)

    first = asyncio.run(service.render_svg(file_id=3))
    second = asyncio.run(service.render_svg(file_id=3))
    assert first.cached is False and second.cached is True
    assert first.ref is not None and second.ref == first.ref
    assert first.ref.mime_type == "image/png"
    assert renderer.calls == 1
    # No database session is open while the drawing renders.
    assert renderer.sessions_open_while_rendering == [0]

    clock[0] += SVG_RENDER_CACHE_TTL_SECONDS + 1
    third = asyncio.run(service.render_svg(file_id=3))
    assert third.cached is False
    assert renderer.calls == 2


def test_failures_are_cached_briefly_and_busy_never(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1_000.0]
    monkeypatch.setattr(memory_cache.time, "monotonic", lambda: clock[0])
    scope = _Scope(tmp_path, _drawing("failure"))
    stuck = _Renderer(SvgRenderReport(status="timeout"))
    service = _service(stuck, ResilientCache(primary=None), scope)
    outcome = asyncio.run(service.render_svg(file_id=5))
    assert outcome.ref is None and outcome.report.status == "timeout"
    again = asyncio.run(service.render_svg(file_id=5))
    assert again.cached is True and again.report.status == "timeout"
    assert stuck.calls == 1
    clock[0] += SVG_RENDER_FAILURE_TTL_SECONDS + 1
    asyncio.run(service.render_svg(file_id=5))
    assert stuck.calls == 2

    busy = _Renderer(SvgRenderReport(status="busy"))
    service = _service(busy, ResilientCache(primary=None), scope)
    asyncio.run(service.render_svg(file_id=6))
    asyncio.run(service.render_svg(file_id=6))
    assert busy.calls == 2


def test_renders_over_the_size_cap_are_not_cached(tmp_path: Path) -> None:
    renderer = _Renderer()
    scope = _Scope(tmp_path, _drawing("cap"))
    service = _service(renderer, ResilientCache(primary=None), scope, max_bytes=100)
    assert asyncio.run(service.render_svg(file_id=4)).cached is False
    assert asyncio.run(service.render_svg(file_id=4)).cached is False
    assert renderer.calls == 2


def test_memory_fallback_is_bounded_least_recently_used_first() -> None:
    cache = memory_cache.MemoryCache(max_bytes=40)

    async def run() -> tuple[object, object, object]:
        await cache.set_json("a", "x" * 15, 60)
        await cache.set_json("b", "y" * 15, 60)
        await cache.get_json("a")  # a is now the most recently used
        await cache.set_json("c", "z" * 15, 60)
        await cache.set_json("huge", "w" * 100, 60)  # over the whole budget
        return await cache.get_json("a"), await cache.get_json("b"), await cache.get_json("huge")

    a, b, huge = asyncio.run(run())
    assert a == "x" * 15
    assert b is None
    assert huge is None


def test_authorization_runs_before_any_cache_lookup(tmp_path: Path) -> None:
    cache = _RecordingCache()
    owner_scope = _Scope(tmp_path, _drawing("authorize"))
    owner = _service(_Renderer(), cache, owner_scope, user_id=1)
    asyncio.run(owner.render_svg(file_id=9))
    assert owner_scope.reader.calls[0] == "authorize"
    reads_before = list(cache.reads)

    # Another account asking for the same file id never reaches the cache,
    # and its key could not match anyway (the owner is part of it).
    denied_scope = _Scope(tmp_path, _drawing("authorize"), allowed=False)
    other = _service(_Renderer(), cache, denied_scope, user_id=2)
    with pytest.raises(FileRecordNotFoundError):
        asyncio.run(other.render_svg(file_id=9))
    assert cache.reads == reads_before
    assert denied_scope.reader.calls == ["authorize"]
    assert all(":u1:" in key for key in cache.reads)


def _entry_for(ref: ToolImageRef, entry_id: int = 11) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "c", "content": "<tool_result/>"},),
        data={"image_ref": ref.to_data()},
    )


def _second_part(service: ToolImageService, entry: TranscriptEntry) -> dict[str, Any]:
    enriched = asyncio.run(service.enrich_transcript([entry], vision_enabled=True))
    part = enriched[0].messages[0]["content"][1]
    assert isinstance(part, dict)
    return part


def test_a_replay_never_flips_between_image_and_note(tmp_path: Path) -> None:
    cache = ResilientCache(primary=None)
    scope = _Scope(tmp_path, _drawing("stable"))
    good = _Renderer()
    service = _service(good, cache, scope)
    outcome = asyncio.run(service.render_svg(file_id=21))
    assert outcome.ref is not None
    entry = _entry_for(outcome.ref)

    # The renderer now fails and every process copy is gone: the last good
    # bytes remembered in the shared cache are replayed unchanged.
    SHARED_TOOL_IMAGE_CACHE.clear()
    failing = _Renderer(SvgRenderReport(status="render_error", message="x"))
    service = _service(failing, cache, scope)
    first = _second_part(service, entry)
    assert first["type"] == "image_url"
    assert failing.calls == 0

    # With nothing remembered and a failing render, the note is pinned...
    SHARED_TOOL_IMAGE_CACHE.clear()
    empty_cache = ResilientCache(primary=None)
    service = _service(failing, empty_cache, scope)
    lost = _second_part(service, entry)
    assert lost == {"type": "text", "text": TOOL_IMAGE_UNAVAILABLE_TEXT}
    # ... and stays even once the renderer works again.
    service = _service(_Renderer(), empty_cache, scope)
    assert _second_part(service, entry) == lost


# ---------------------------------------------------------------------------
# Integration: real turns, fake provider
# ---------------------------------------------------------------------------


def test_read_image_on_svg_returns_text_and_the_rendered_picture(client: TestClient) -> None:
    file = _upload_svg(client, "/art/box.svg", _drawing("integration"))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})

    data = _tool_entry(body)["data"]
    assert data["status"] == "ok"
    assert data["image_status"] == "attached"
    assert data["image_attached"] is True
    assert data["render_note"]["status"] == "ok"
    assert data["render_note"]["cached"] is False
    ref = data["image_ref"]
    assert ref["variant"] == "svg" and ref["mime_type"] == "image/png"
    assert max(ref["width"], ref["height"]) <= SVG_READ_MAX_EDGE
    assert "base64" not in json.dumps(data)

    tool = _tool_message(fake.requests[1].messages, "call_img")
    text_part, image_part = tool["content"]
    text = text_part["text"]
    assert 'verbatim="true"' in text
    assert "fill='#ff0000'" in text
    assert '<render_note status="ok"' in text
    assert 'renderer="resvg ' in text
    assert 'cached="false"' in text
    assert "source for edits" in text
    url = image_part["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    png = base64.b64decode(url.split(",", 1)[1])
    assert _decode(png).size == (ref["width"], ref["height"])

    # A later turn replays the same picture byte for byte, even after the
    # process-wide copy is gone.
    SHARED_TOOL_IMAGE_CACHE.clear()
    follow = FakeChatGenerator.from_texts("Still a box.")
    client.app.state.agent_chat_generator = follow
    _send(client, conversation_id, "And now?")
    earlier = fake.requests[1].messages[:-1]
    later = follow.requests[0].messages[: len(earlier)]
    assert json.dumps(later, sort_keys=True) == json.dumps(earlier, sort_keys=True)

    # Reading it again is served from the cache.
    again = FakeChatGenerator(
        [
            tool_call_result(
                "read_file",
                {"file_id": file["id"], "read_image": True},
                call_id="call_again",
            ),
            text_result("Same box."),
        ]
    )
    client.app.state.agent_chat_generator = again
    again_body = _send(client, conversation_id, "Look once more.")
    assert _tool_entry(again_body)["data"]["render_note"]["cached"] is True
    again_text = _tool_message(again.requests[1].messages, "call_again")["content"][0]["text"]
    assert 'cached="true"' in again_text


def test_read_image_false_on_svg_returns_text_only(client: TestClient) -> None:
    file = _upload_svg(client, "/art/plain.svg", _drawing("text-only"))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"]})
    data = _tool_entry(body)["data"]
    assert "image_ref" not in data and "render_note" not in data
    content = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert isinstance(content, str)
    assert "fill='#ff0000'" in content
    assert "<render_note" not in content


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "<image width='9' height='9' href='https://example.com/a.png'/>"
            "<rect width='50' height='50' fill='#f00'/>",
            'skipped_external="1"',
        ),
        (
            "<rect width='50' height='50' fill='#f00'/><script>x()</script>"
            "<foreignObject width='5' height='5'/>",
            'unsupported="foreignObject:1 script:1"',
        ),
        ("<g/>", 'blank="true"'),
    ],
    ids=["external", "unsupported", "blank"],
)
def test_render_note_reports_what_was_skipped(
    client: TestClient,
    body: str,
    expected: str,
) -> None:
    file = _upload_svg(client, "/art/note.svg", _svg(body))
    conversation_id = _conversation(client)
    fake, _body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    text = _tool_message(fake.requests[1].messages, "call_img")["content"][0]["text"]
    assert expected in text
    if expected == 'blank="true"':
        assert "transparent background is invisible here" in text


def test_parse_error_keeps_the_text_and_attaches_nothing(client: TestClient) -> None:
    broken = f"<svg {NS} width='10' height='10'>\n<g>\n<rect/>\n</svg>\n".encode()
    file = _upload_svg(client, "/art/broken.svg", broken)
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    data = _tool_entry(body)["data"]
    assert data["status"] == "ok"
    assert data["image_attached"] is False
    assert data["render_note"]["status"] == "parse_error"
    assert data["render_note"]["line"] == 4
    assert data["render_note"]["column"] == 3
    assert "image_ref" not in data
    content = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert isinstance(content, str)
    assert '<render_note status="parse_error" line="4" column="3"' in content
    assert "<rect/>" in content
    assert "still readable" in content


def test_timeout_keeps_the_text(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.module.agent import dependencies

    monkeypatch.setattr(
        dependencies,
        "render_svg_for_reading",
        lambda data: SvgRendering(None, SvgRenderReport(status="timeout")),
    )
    file = _upload_svg(client, "/art/slow.svg", _drawing("slow"))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    data = _tool_entry(body)["data"]
    assert data["render_note"]["status"] == "timeout"
    assert "image_ref" not in data
    content = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert isinstance(content, str)
    assert '<render_note status="timeout"' in content
    assert "fill='#ff0000'" in content


def test_the_render_note_survives_result_clipping(
    user_client_factory: Callable[..., UserClient],
) -> None:
    from app.module.agent.dependencies import (
        _SvgRenderer,
        _ToolImageReaderScope,
        _ToolServiceScope,
    )
    from app.module.agent.service.tool_registry import AgentToolRegistry

    alice = user_client_factory("alice")
    padding = "\n".join(f"<!-- line {index:04d} of padding -->" for index in range(400))
    file = _upload_svg(alice.client, "/art/long.svg", _svg(padding + "\n<rect width='9'/>"))

    class _Request:
        def __init__(self, app: Any) -> None:
            self.app = app
            self.path_params: dict[str, str] = {}

    request = _Request(alice.client.app)
    registry = AgentToolRegistry(
        _ToolServiceScope(request, user_id=alice.user_id, role="user"),  # type: ignore[arg-type]
        tool_images=ToolImageService(
            user_id=alice.user_id,
            reader_scope=_ToolImageReaderScope(
                request,  # type: ignore[arg-type]
                user_id=alice.user_id,
                role="user",
            ),
            svg_renderer=_SvgRenderer(),
            render_cache=alice.client.app.state.cache,
        ),
    )

    async def run() -> Any:
        return await registry.execute(
            "read_file",
            {"file_id": file["id"], "read_image": True},
            call_id="c",
            max_chars=4_000,
            vision_enabled=True,
        )

    outcome = alice.client.portal.call(run)
    assert outcome.data["truncated"] is True
    assert len(outcome.content) <= 4_000
    assert '<render_note status="ok"' in outcome.content
    assert outcome.content.rstrip().endswith("</render_note>")


def test_non_vision_model_gets_the_note_without_a_picture(client: TestClient) -> None:
    client.app.state.agent_vision_override = False
    file = _upload_svg(client, "/art/blind.svg", _drawing("blind"))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    data = _tool_entry(body)["data"]
    assert data["image_status"] == "no_vision"
    assert "image_ref" not in data
    content = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert isinstance(content, str)
    assert '<render_note status="ok"' in content
    assert 'status="no_vision"' in content
    assert "image_url" not in json.dumps(fake.requests[1].messages)


def test_another_account_cannot_read_a_drawing_even_when_cached(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file = _upload_svg(alice.client, "/art/private.svg", _drawing("private"))
    conversation = _conversation(alice.client)
    _view_turn(alice.client, conversation, {"file_id": file["id"], "read_image": True})

    share = alice.client.post(
        "/api/v1/shares",
        json={"file_id": file["id"], "recipient_user_id": bob.user_id},
    )
    assert share.status_code == 201, share.text
    bob_conversation = _conversation(bob.client)
    fake, body = _view_turn(
        bob.client, bob_conversation, {"file_id": file["id"], "read_image": True}
    )
    data = _tool_entry(body)["data"]
    assert data["status"] == "error"
    # Shared: no picture crosses accounts.
    assert data["error_code"] == "invalid_chunk_window_error"
    assert "image_url" not in json.dumps(fake.requests[1].messages)


def test_a_replayed_drawing_ref_to_another_accounts_file_is_never_loaded(
    user_client_factory: Callable[..., UserClient],
) -> None:
    from app.module.agent.dependencies import _SvgRenderer, _ToolImageReaderScope

    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file = _upload_svg(alice.client, "/art/secret.svg", _drawing("secret"))
    conversation = _conversation(alice.client)
    _view_turn(alice.client, conversation, {"file_id": file["id"], "read_image": True})
    ref = ToolImageRef(
        file_id=int(file["id"]),
        variant="svg",
        source="original",
        source_sha256="c" * 64,
        mime_type="image/png",
        width=768,
        height=384,
        size_bytes=1,
        sha256="d" * 64,
    )

    class _Request:
        def __init__(self, app: Any) -> None:
            self.app = app

    service = ToolImageService(
        user_id=bob.user_id,
        reader_scope=_ToolImageReaderScope(
            _Request(bob.client.app),  # type: ignore[arg-type]
            user_id=bob.user_id,
            role="user",
        ),
        svg_renderer=_SvgRenderer(),
        render_cache=bob.client.app.state.cache,
    )

    async def run() -> list[TranscriptEntry]:
        return await service.enrich_transcript([_entry_for(ref, 1)], vision_enabled=True)

    enriched = bob.client.portal.call(run)
    assert enriched[0].messages[0]["content"][1] == {
        "type": "text",
        "text": TOOL_IMAGE_UNAVAILABLE_TEXT,
    }
