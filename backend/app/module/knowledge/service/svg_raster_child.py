"""Isolated child process that rasterizes one SVG into PNG bytes.

Run only by ``svg_rasterizer.rasterize_svg`` as
``python -I svg_raster_child.py <edge> <font-file>...`` with the SVG on stdin
and the PNG on stdout. The module deliberately imports nothing from ``app``:
it is a standalone script so the parent can start it in isolated mode, in an
empty working directory, with an empty environment.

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
"""

import os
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
# A render of at most 640 x 640 needs far less; this bounds a hostile file.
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


def clean_svg(data: bytes) -> str | None:
    """Parse ``data`` safely and drop every non-local ``href``; ``None`` if not SVG."""
    try:
        root = SafeElementTree.fromstring(
            data,
            forbid_dtd=False,
            forbid_entities=False,
            forbid_external=True,
        )
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        return None
    if root.tag != f"{{{SVG_NAMESPACE}}}svg":
        return None
    for element in root.iter():
        for name in list(element.attrib):
            local = name.rsplit("}", 1)[-1]
            if local == "href" and not _is_local_reference(element.attrib[name]):
                del element.attrib[name]
    ElementTree.register_namespace("", SVG_NAMESPACE)
    ElementTree.register_namespace("xlink", XLINK_NAMESPACE)
    return ElementTree.tostring(root, encoding="unicode")


def main(argv: list[str]) -> int:
    _limit_resources()
    _drop_network()
    edge = int(argv[1])
    font_files = argv[2:]
    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if not data or len(data) > MAX_INPUT_BYTES:
        return 2
    svg = clean_svg(data)
    if svg is None:
        return 2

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
    except (ValueError, RuntimeError, OSError):
        return 3
    sys.stdout.buffer.write(png)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
