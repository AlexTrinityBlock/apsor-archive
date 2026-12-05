"""Isolated child process that rasterizes one SVG into PNG bytes.

Run only by ``svg_rasterizer`` as
``python -I svg_raster_child.py <max-edge> <min-edge> <max-upscale> <font-file>...``
with the SVG on stdin and the PNG on stdout. The drawing is scaled to fit a
``max-edge`` square; when its own size (``width``/``height`` or ``viewBox``,
else resvg's default 100) is smaller than ``min-edge`` it is drawn at
``min-edge`` but never above ``max-upscale`` times its own size, and in
between at its own size. Equal edges (the thumbnail) always draw at that
edge. The
module deliberately imports nothing from ``app``: it is a standalone script
so the parent can start it in isolated mode, in an empty working directory,
with an empty environment.

Before reading any input the process caps its own address space, CPU time,
open files, and file writes, and tries (best effort, usually refused in a
container) to move into an empty network namespace. The SVG is then parsed by
``defusedxml`` (no external entities or DTD fetches), every ``href`` that is
not a same-document fragment (``#id``) or a ``data:`` URL is removed, and the
cleaned tree is rendered by resvg, which runs no scripts, has no network
client, and ignores ``foreignObject``. Removing the hrefs matters: resvg would
otherwise load an ``<image>`` or ``<feImage>`` from any readable local path.

Exit status: 0 with PNG bytes, 2 for input that is not a usable SVG, 3 for a
render failure. A timeout or an exceeded limit ends the process by signal.
The last line of stderr is a JSON report: on success the number of removed
external references, ``<text>`` elements, and skipped element kinds, plus the
renderer version; for status 2 the reason and, for malformed XML, the parser's
line and column; for status 3 resvg's short message (the parent redacts it).
"""

import json
import os
import re
import resource
import sys

# The stdlib module only serializes; every parse goes through defusedxml.
from xml.etree import ElementTree  # nosec B405

# Imported before the process drops into a new user namespace, where files
# that are not world-readable may no longer open.
import resvg_py
from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
XLINK_NAMESPACE = "http://www.w3.org/1999/xlink"

MAX_INPUT_BYTES = 2 * 1024 * 1024
# A render of at most 1600 x 1600 needs far less; this bounds a hostile file.
ADDRESS_SPACE_BYTES = 512 * 1024 * 1024
CPU_SECONDS = 15
OPEN_FILES = 64


def _limit_resources() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (OPEN_FILES, OPEN_FILES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _drop_network() -> None:
    """Try to enter an empty network namespace; best effort only.

    This is not a guarantee and nothing depends on it: resvg has no network
    client and external references are removed before rendering. Containers
    (Docker's default seccomp profile) and hardened kernels refuse
    unprivileged namespaces, and the render then proceeds without one.
    """
    unshare = getattr(os, "unshare", None)
    flags = getattr(os, "CLONE_NEWUSER", 0) | getattr(os, "CLONE_NEWNET", 0)
    if unshare is None or flags == 0:
        return
    try:
        unshare(flags)
    except OSError:
        return


def _is_local_reference(value: str) -> bool:
    stripped = value.strip()
    return stripped.startswith("#") or stripped[:5].lower() == "data:"


# Elements resvg never draws; the report counts them so the model knows.
UNSUPPORTED_ELEMENTS = ("script", "foreignObject")
# CSS absolute units in pixels (96 per inch), for a drawing's own size.
_UNIT_PIXELS = {
    "": 1.0,
    "px": 1.0,
    "pt": 96 / 72,
    "pc": 16.0,
    "in": 96.0,
    "cm": 96 / 2.54,
    "mm": 96 / 25.4,
    "em": 16.0,
    "ex": 8.0,
}
_LENGTH = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*([a-zA-Z]*)\s*$")


class SvgRejected(Exception):
    """Input that is not a usable SVG, with the report the parent reads."""

    def __init__(self, report: dict[str, object]) -> None:
        super().__init__(str(report.get("reason")))
        self.report = report


def _local_name(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def inspect_svg(data: bytes) -> tuple[str, dict[str, object]]:
    """Parse ``data`` safely, drop every non-local ``href``, and count what was done.

    Returns the cleaned markup and the report counts; raises ``SvgRejected``
    for input that is not SVG (with the parser's line and column when the XML
    is malformed).
    """
    try:
        root = SafeElementTree.fromstring(
            data,
            forbid_dtd=False,
            forbid_entities=False,
            forbid_external=True,
        )
    except ElementTree.ParseError as exc:
        position = getattr(exc, "position", None)
        line, column = position if isinstance(position, tuple) else (None, None)
        # expat counts columns from 0; editors and people count from 1.
        column = column + 1 if isinstance(column, int) else None
        raise SvgRejected({"reason": "parse_error", "line": line, "column": column}) from exc
    except (DefusedXmlException, ValueError) as exc:
        raise SvgRejected({"reason": "forbidden_xml"}) from exc
    if root.tag != f"{{{SVG_NAMESPACE}}}svg":
        raise SvgRejected({"reason": "not_svg"})
    removed = 0
    text_elements = 0
    unsupported: dict[str, int] = {}
    for element in root.iter():
        local_tag = _local_name(element.tag)
        if local_tag == "text":
            text_elements += 1
        elif local_tag in UNSUPPORTED_ELEMENTS:
            unsupported[local_tag] = unsupported.get(local_tag, 0) + 1
        for name in list(element.attrib):
            if _local_name(name) == "href" and not _is_local_reference(element.attrib[name]):
                del element.attrib[name]
                removed += 1
    ElementTree.register_namespace("", SVG_NAMESPACE)
    ElementTree.register_namespace("xlink", XLINK_NAMESPACE)
    report: dict[str, object] = {
        "skipped_external": removed,
        "text_elements": text_elements,
        "unsupported": unsupported,
        "intrinsic_edge": _intrinsic_edge(root.attrib),
    }
    return ElementTree.tostring(root, encoding="unicode"), report


def clean_svg(data: bytes) -> str | None:
    """Parse ``data`` safely and drop every non-local ``href``; ``None`` if not SVG."""
    try:
        return inspect_svg(data)[0]
    except SvgRejected:
        return None


def _length(value: str | None) -> float | None:
    if value is None:
        return None
    match = _LENGTH.match(value)
    if match is None:
        return None
    scale = _UNIT_PIXELS.get(match.group(2).lower())
    if scale is None:
        return None
    number = float(match.group(1)) * scale
    return number if number > 0 else None


def _intrinsic_edge(attributes: dict[str, str]) -> float | None:
    """The drawing's own long edge in pixels, or ``None`` when it is unknown."""
    width = _length(attributes.get("width"))
    height = _length(attributes.get("height"))
    if width is not None and height is not None:
        return max(width, height)
    parts = re.split(r"[\s,]+", attributes.get("viewBox", "").strip())
    if len(parts) == 4:
        try:
            box = max(float(parts[2]), float(parts[3]))
        except ValueError:
            box = 0.0
        if box > 0:
            return box
    return width or height


# resvg's size for a drawing that names neither width/height nor a viewBox.
DEFAULT_INTRINSIC_EDGE = 100.0


def target_edge(max_edge: int, min_edge: int, max_upscale: int, intrinsic: object) -> int:
    """The square edge the drawing is fitted into."""
    if min_edge >= max_edge:
        return max_edge
    own = intrinsic if isinstance(intrinsic, float) else DEFAULT_INTRINSIC_EDGE
    edge = min(max(min_edge, round(own)), round(own * max_upscale), max_edge)
    return max(1, edge)


def _report(payload: dict[str, object]) -> None:
    sys.stderr.write("\n" + json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stderr.flush()


def main(argv: list[str]) -> int:
    _limit_resources()
    _drop_network()
    max_edge = int(argv[1])
    min_edge = int(argv[2])
    max_upscale = int(argv[3])
    font_files = argv[4:]
    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if not data:
        _report({"reason": "empty"})
        return 2
    if len(data) > MAX_INPUT_BYTES:
        _report({"reason": "too_large_input"})
        return 2
    try:
        svg, report = inspect_svg(data)
    except SvgRejected as exc:
        _report(exc.report)
        return 2
    edge = target_edge(max_edge, min_edge, max_upscale, report.pop("intrinsic_edge", None))

    family = "WenQuanYi Micro Hei"
    try:
        png = resvg_py.svg_to_bytes(
            svg_string=svg,
            width=edge,
            height=edge,
            background="#ffffff",
            skip_system_fonts=True,
            font_files=font_files,
            font_family=family,
            serif_family=family,
            sans_serif_family=family,
            monospace_family=family,
            cursive_family=family,
            fantasy_family=family,
            resources_dir=os.getcwd(),
        )
    except (ValueError, RuntimeError, OSError) as exc:
        _report({"reason": "render_error", "message": str(exc)[:200]})
        return 3
    version = getattr(resvg_py, "__resvg_version__", "")
    _report({**report, "renderer": f"resvg {version}".strip()})
    sys.stdout.buffer.write(png)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
