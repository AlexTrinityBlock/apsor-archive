"""The SVG render that ``read_file(read_image=true)`` shows the agent.

The knowledge slice owns the sandboxed rasterizer; the agent slice decides
when to call it and how the result reads to the model. This module is the one
definition both sides share: the size tier, the status vocabulary, and the
report the rasterizer returns beside the PNG bytes.
"""

from dataclasses import dataclass, field
from typing import Literal

SVG_EXTENSIONS = frozenset({".svg"})
# Originals larger than this are never rendered (the thumbnail draws them as
# text instead; the agent gets status too_large_input).
SVG_SOURCE_MAX_BYTES = 2 * 1024 * 1024
# A render (thumbnail or agent) is killed after this many seconds.
SVG_RENDER_TIMEOUT = 10.0
# An agent render waits at most this long for the process's one renderer slot
# before it gives up with status "busy".
SVG_READ_SLOT_WAIT = 15.0
# The agent's render: the long edge is scaled to fit at most this many pixels,
# the same edge as a raster read_image.
SVG_READ_MAX_EDGE = 1568
# A tiny drawing (an icon) is drawn larger, up to this long edge, so a vision
# model can see its detail; anything larger keeps its own size up to the cap.
SVG_READ_MIN_EDGE = 768
# ... but never more than this many times its own size, so a tiny viewBox with
# heavy filters cannot turn into a huge render.
SVG_READ_MAX_UPSCALE = 4
# A tier names one (min, max, upscale) set in cache keys, so a later tier never
# collides with this one.
SVG_READ_TIER = "read1568x4"

SvgRenderStatus = Literal[
    "ok",
    "parse_error",
    "render_error",
    "timeout",
    "too_large_input",
    "busy",
]


@dataclass(frozen=True)
class SvgRenderReport:
    """What one sandboxed SVG render did, for the model's ``<render_note>``.

    ``line``/``column`` are set for ``parse_error`` (from the XML parser);
    ``message`` is a short, redacted reason for ``render_error``. The counts
    come from the cleaned tree the child rendered: ``skipped_external`` is the
    number of external references removed, ``text_elements`` the number of
    ``<text>`` elements (drawn with the bundled fonts only), and
    ``unsupported`` the element kinds resvg skips (``script``,
    ``foreignObject``) with how many there are. ``blank`` is true when the
    rendered picture is a single uniform colour.
    """

    status: SvgRenderStatus
    renderer: str = ""
    width: int = 0
    height: int = 0
    skipped_external: int = 0
    text_elements: int = 0
    unsupported: dict[str, int] = field(default_factory=dict)
    blank: bool = False
    line: int | None = None
    column: int | None = None
    message: str = ""


@dataclass(frozen=True)
class SvgRendering:
    """A render's PNG (``None`` unless the status is ``ok``) and its report."""

    png: bytes | None
    report: SvgRenderReport


__all__ = [
    "SVG_EXTENSIONS",
    "SVG_READ_MAX_EDGE",
    "SVG_READ_MAX_UPSCALE",
    "SVG_READ_MIN_EDGE",
    "SVG_READ_SLOT_WAIT",
    "SVG_READ_TIER",
    "SVG_RENDER_TIMEOUT",
    "SVG_SOURCE_MAX_BYTES",
    "SvgRenderReport",
    "SvgRenderStatus",
    "SvgRendering",
]
