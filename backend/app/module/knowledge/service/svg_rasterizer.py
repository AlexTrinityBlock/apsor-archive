"""Rasterize an SVG original for its thumbnail in a short-lived child process.

SVG is active content: it can carry scripts, external references, and
constructs (deep ``<use>`` fan-out, huge filters, pattern recursion) that cost
far more to draw than their size suggests. It is therefore never drawn in the
API or worker process. ``rasterize_svg`` starts ``svg_raster_child.py`` in
isolated mode (``python -I``) with an empty environment and an empty working
directory, feeds it at most ``SVG_MAX_SOURCE_BYTES`` on stdin, and kills it
after ``SVG_RENDER_TIMEOUT_SECONDS``; one process runs at most one child at a
time. The child caps its own memory, CPU time,
open files, and file writes, removes every non-local reference, and renders
with resvg (no scripts, no network client, no ``foreignObject``). Every
failure raises ``ThumbnailRenderError`` with a stable code, so the thumbnail
row records it and the backfill stops after ``MAX_THUMBNAIL_ATTEMPTS``.
"""

# The child is started with a fixed argument list and no shell.
import subprocess  # nosec B404
import sys
import tempfile
import threading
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

_CHILD_SCRIPT = Path(__file__).with_name("svg_raster_child.py")
# The PNG of one SVG_RENDER_EDGE square is far below this; more means misuse.
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
# At most one SVG child per process, whichever path asks (ingestion executor
# threads or the backfill), so concurrent renders cannot stack their memory.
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


def rasterize_svg(
    data: bytes,
    *,
    timeout_seconds: float = SVG_RENDER_TIMEOUT_SECONDS,
) -> Image.Image:
    """Render ``data`` to a decoded RGB image in the sandboxed child."""
    if not data:
        raise ThumbnailRenderError("svg_empty")
    fonts = [path for path in SNAPSHOT_FONT_PATHS if Path(path).is_file()]
    argv = [sys.executable, "-I", str(_CHILD_SCRIPT), str(SVG_RENDER_EDGE), *fonts]
    with _CHILD_SLOT, tempfile.TemporaryDirectory(prefix="apsor-svg-") as workdir:
        try:
            completed = subprocess.run(  # nosec B603
                argv,
                input=data,
                capture_output=True,
                timeout=timeout_seconds,
                cwd=workdir,
                env={},
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ThumbnailRenderError("svg_timeout") from exc
        except OSError as exc:
            raise ThumbnailRenderError("svg_renderer_unavailable") from exc
    if completed.returncode == 2:
        raise ThumbnailRenderError("svg_invalid")
    if completed.returncode != 0:
        raise ThumbnailRenderError("svg_render_failed")
    png = completed.stdout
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
