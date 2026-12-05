"""Rasterize an SVG original in a short-lived child process.

SVG is active content: it can carry scripts, external references, and
constructs (deep ``<use>`` fan-out, huge filters, pattern recursion) that cost
far more to draw than their size suggests. It is therefore never drawn in the
API or worker process. Every render starts ``svg_raster_child.py`` in
isolated mode (``python -I``) with an empty environment and an empty working
directory, feeds it at most ``SVG_MAX_SOURCE_BYTES`` on stdin, and kills it
after ``SVG_RENDER_TIMEOUT_SECONDS``; one process runs at most one child at a
time. The child caps its own memory, CPU time,
open files, and file writes, removes every non-local reference, and renders
with resvg (no scripts, no network client, no ``foreignObject``).

``rasterize_svg`` draws the thumbnail: every failure raises
``ThumbnailRenderError`` with a stable code, so the thumbnail row records it
and the backfill stops after ``MAX_THUMBNAIL_ATTEMPTS``.

``render_svg_for_reading`` runs the same child for the agent's
``read_file(read_image=true)``: a larger size tier (long edge at most
``SVG_READ_MAX_EDGE``; a tiny drawing is drawn at ``SVG_READ_MIN_EDGE``) and a
``SvgRenderReport`` instead of an exception, so the model learns whether the
drawing rendered, why not (with the XML parser's line and column), and what
was skipped. It never raises for a bad drawing.
"""

import functools
import importlib.metadata
import json
import re

# The child is started with a fixed argument list and no shell.
import subprocess  # nosec B404
import sys
import tempfile
import threading
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.module.knowledge.domain.thumbnail_domain import (
    MAX_SOURCE_PIXELS,
    SNAPSHOT_FONT_PATHS,
    SVG_MAX_SOURCE_BYTES,
    SVG_RENDER_EDGE,
    SVG_RENDER_TIMEOUT_SECONDS,
    ThumbnailRenderError,
)
from app.shared.spooled_file import BinarySource, open_binary
from app.shared.svg_render import (
    SVG_READ_MAX_EDGE,
    SVG_READ_MAX_UPSCALE,
    SVG_READ_MIN_EDGE,
    SVG_READ_SLOT_WAIT,
    SvgRendering,
    SvgRenderReport,
)

_CHILD_SCRIPT = Path(__file__).with_name("svg_raster_child.py")
# The PNG of one SVG_READ_MAX_EDGE square is far below this; more means misuse.
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
# At most one SVG child per process, whichever path asks (ingestion executor
# threads, the backfill, or an agent read), so concurrent renders cannot
# stack their memory.
_CHILD_SLOT = threading.BoundedSemaphore(1)


def read_svg_source(source: BinarySource) -> bytes | None:
    """Return the SVG bytes, or ``None`` when the original is over the limit."""
    try:
        with open_binary(source) as stream:
            data = stream.read(SVG_MAX_SOURCE_BYTES + 1)
    except OSError as exc:
        raise ThumbnailRenderError("svg_unreadable") from exc
    if len(data) > SVG_MAX_SOURCE_BYTES:
        return None
    return data


@dataclass(frozen=True)
class _ChildRun:
    returncode: int
    png: bytes
    report: dict[str, object]


class _SlotBusy(Exception):
    """The renderer slot stayed taken for the whole allowed wait."""


def _run_child(
    data: bytes,
    *,
    max_edge: int,
    min_edge: int,
    timeout_seconds: float,
    max_upscale: int = 1,
    slot_wait: float | None = None,
) -> _ChildRun:
    """Run the sandboxed child once; ``subprocess`` errors propagate.

    ``slot_wait`` bounds the wait for the process's one renderer slot
    (``None`` waits as long as it takes, as the thumbnail path always has).
    """
    fonts = [path for path in SNAPSHOT_FONT_PATHS if Path(path).is_file()]
    argv = [
        sys.executable,
        "-I",
        str(_CHILD_SCRIPT),
        str(max_edge),
        str(min_edge),
        str(max_upscale),
        *fonts,
    ]
    acquired = _CHILD_SLOT.acquire(timeout=slot_wait) if slot_wait is not None else (
        _CHILD_SLOT.acquire()
    )
    if not acquired:
        raise _SlotBusy
    try:
        with tempfile.TemporaryDirectory(prefix="apsor-svg-") as workdir:
            completed = subprocess.run(  # nosec B603
                argv,
                input=data,
                capture_output=True,
                timeout=timeout_seconds,
                cwd=workdir,
                env={},
                check=False,
            )
    finally:
        _CHILD_SLOT.release()
    return _ChildRun(completed.returncode, completed.stdout, _child_report(completed.stderr))


def _child_report(stderr: bytes) -> dict[str, object]:
    """The child's JSON report: the last non-empty stderr line, or ``{}``."""
    for line in reversed(stderr.decode("utf-8", "replace").splitlines()):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _decode_png(png: bytes) -> Image.Image:
    """Decode and bound the child's PNG; anything else is a render failure."""
    if not png or len(png) > _MAX_OUTPUT_BYTES:
        raise ThumbnailRenderError("svg_render_failed")
    try:
        with Image.open(BytesIO(png)) as image:
            if image.format != "PNG" or image.width * image.height > MAX_SOURCE_PIXELS:
                raise ThumbnailRenderError("svg_render_failed")
            image.load()
            return image.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ThumbnailRenderError("svg_render_failed") from exc


def rasterize_svg(
    data: bytes,
    *,
    timeout_seconds: float = SVG_RENDER_TIMEOUT_SECONDS,
) -> Image.Image:
    """Render ``data`` to a decoded RGB thumbnail source in the sandboxed child."""
    if not data:
        raise ThumbnailRenderError("svg_empty")
    try:
        run = _run_child(
            data,
            max_edge=SVG_RENDER_EDGE,
            min_edge=SVG_RENDER_EDGE,
            timeout_seconds=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ThumbnailRenderError("svg_timeout") from exc
    except OSError as exc:
        raise ThumbnailRenderError("svg_renderer_unavailable") from exc
    if run.returncode == 2:
        raise ThumbnailRenderError("svg_invalid")
    if run.returncode != 0:
        raise ThumbnailRenderError("svg_render_failed")
    return _decode_png(run.png)


def render_svg_for_reading(
    data: bytes | None,
    *,
    max_edge: int = SVG_READ_MAX_EDGE,
    min_edge: int = SVG_READ_MIN_EDGE,
    max_upscale: int = SVG_READ_MAX_UPSCALE,
    timeout_seconds: float = SVG_RENDER_TIMEOUT_SECONDS,
    slot_wait: float = SVG_READ_SLOT_WAIT,
) -> SvgRendering:
    """Render an SVG original for the agent and report what happened.

    ``data`` is ``None`` when the original is over ``SVG_MAX_SOURCE_BYTES``.
    Every failure is a report status with no PNG. The PNG is resvg's own
    output (the same bytes for the same input), drawn on white, its long edge
    at most ``max_edge`` and at most ``max_upscale`` times its own size. A
    render that cannot get the renderer slot within ``slot_wait`` seconds is
    ``busy``.
    """
    if data is None or len(data) > SVG_MAX_SOURCE_BYTES:
        return SvgRendering(None, SvgRenderReport(status="too_large_input"))
    if not data:
        return SvgRendering(
            None, SvgRenderReport(status="parse_error", message=_REJECT_MESSAGES["empty"])
        )
    try:
        run = _run_child(
            data,
            max_edge=max_edge,
            min_edge=min_edge,
            timeout_seconds=timeout_seconds,
            max_upscale=max_upscale,
            slot_wait=slot_wait,
        )
    except _SlotBusy:
        return SvgRendering(None, SvgRenderReport(status="busy"))
    except subprocess.TimeoutExpired:
        return SvgRendering(None, SvgRenderReport(status="timeout"))
    except OSError:
        return _render_error("The renderer is unavailable.")
    if run.returncode == 2:
        return SvgRendering(None, _rejected_report(run.report))
    if run.returncode == 3:
        return _render_error(redact_render_message(str(run.report.get("message", ""))))
    if run.returncode != 0:
        # Killed by a signal: the CPU, memory, or file limit of the child.
        return _render_error("The renderer stopped at a resource limit.")
    try:
        image = _decode_png(run.png)
    except ThumbnailRenderError:
        return _render_error("The renderer output was unusable.")
    report = run.report
    return SvgRendering(
        run.png,
        SvgRenderReport(
            status="ok",
            renderer=str(report.get("renderer") or "resvg"),
            width=image.width,
            height=image.height,
            skipped_external=_count(report.get("skipped_external")),
            text_elements=_count(report.get("text_elements")),
            unsupported=_unsupported(report.get("unsupported")),
            blank=_is_uniform(image),
        ),
    )


@functools.cache
def svg_renderer_version() -> str:
    """The installed renderer, for cache keys (read without importing resvg)."""
    try:
        return f"resvg-py {importlib.metadata.version('resvg-py')}"
    except importlib.metadata.PackageNotFoundError:
        return "resvg-py unknown"


def _render_error(message: str) -> SvgRendering:
    return SvgRendering(None, SvgRenderReport(status="render_error", message=message))


_REJECT_MESSAGES = {
    "empty": "The file is empty.",
    "not_svg": "The root element is not <svg>.",
    "forbidden_xml": "The file declares an XML entity or DTD feature that is refused.",
}


def _rejected_report(report: dict[str, object]) -> SvgRenderReport:
    reason = report.get("reason")
    if reason == "too_large_input":
        return SvgRenderReport(status="too_large_input")
    if reason == "parse_error":
        line = report.get("line")
        column = report.get("column")
        return SvgRenderReport(
            status="parse_error",
            line=line if isinstance(line, int) else None,
            column=column if isinstance(column, int) else None,
            message="The XML is not well-formed.",
        )
    message = _REJECT_MESSAGES.get(str(reason), "The file is not a usable SVG.")
    return SvgRenderReport(status="parse_error", message=message)


# A URL, or any run with a slash (an absolute or relative path), in resvg's text.
_PATHLIKE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+|\S*[/\\]\S*")
_UNSAFE = re.compile(r"[^\w .,:;'\"()<>=#%+\-]")
_MESSAGE_LIMIT = 160


def redact_render_message(message: str) -> str:
    """A short renderer message with paths, URLs, and control characters removed."""
    cleaned = _PATHLIKE.sub("<redacted>", " ".join(message.split()))
    cleaned = _UNSAFE.sub("", cleaned).strip()
    if not cleaned:
        return "The renderer could not draw this SVG."
    return cleaned[:_MESSAGE_LIMIT]


def _count(value: object) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _unsupported(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {
        str(name): count
        for name, count in sorted(value.items())
        if isinstance(count, int) and count > 0
    }


def _is_uniform(image: Image.Image) -> bool:
    """Whether every pixel has one colour (the drawing rendered empty)."""
    return all(
        isinstance(band, tuple) and band[0] == band[1] for band in image.getextrema()
    )
