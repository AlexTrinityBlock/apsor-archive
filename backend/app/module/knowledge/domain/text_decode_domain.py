"""Decode the bytes of a plain-text original (or its first bytes) into text.

Ingestion, thumbnails, and card previews share this one rule. The order is
fixed so the result is predictable:

1. A byte-order mark (``codecs.BOM_*``) names the Unicode encoding; the text is
   decoded with it and the mark is dropped. This is how UTF-16 and UTF-32
   files, which are full of NUL bytes, are accepted.
2. Without a mark, a NUL byte in the first 8 KiB means binary: ``None``.
3. Valid UTF-8 is always UTF-8.
4. Anything else goes to ``charset_normalizer.from_bytes(data).best()``, the
   library's documented detection API (GBK/GB18030, Big5, Shift-JIS, ...). It
   returns ``None`` when no encoding decodes the bytes coherently.
5. Nothing detected: the latin-1 fallback, which decodes every byte.

``final=False`` decodes a head cut at a byte limit: every codec runs through
its documented incremental decoder (``codecs.getincrementaldecoder``) with
``final=False``, which holds back a multi-byte sequence cut at the end instead
of failing or writing U+FFFD. Detection is given the head without its last
one to three bytes until it finds an encoding, since a cut character makes
every candidate look wrong.

Only new uploads and reindexing use this for indexing; stored chunks are never
re-decoded.
"""

import codecs

from charset_normalizer import from_bytes

BINARY_SNIFF_BYTES = 8192
# The longest character of the detected codecs (GB18030) is four bytes, so a
# cut leaves at most three bytes of it.
_MAX_CUT_BYTES = 3

# UTF-32 marks first: the UTF-32-LE mark starts with the UTF-16-LE mark.
_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


def _decode(data: bytes, encoding: str, *, final: bool) -> str:
    """Strictly decode ``data``; with ``final=False`` a cut last character is dropped."""
    return codecs.getincrementaldecoder(encoding)().decode(data, final=final)


def _decode_with_bom(data: bytes, *, final: bool) -> str | None:
    """The text after a byte-order mark, or ``None`` without a valid one."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return _decode(data[len(bom) :], encoding, final=final)
            except UnicodeDecodeError:
                return None
    return None


def _detected(data: bytes, *, final: bool) -> str | None:
    """Decode with the encoding charset-normalizer finds, or ``None``."""
    cuts = range(1) if final else range(min(_MAX_CUT_BYTES, len(data) - 1) + 1)
    for cut in cuts:
        best = from_bytes(data[: len(data) - cut]).best()
        if best is None:
            continue
        if final:
            return str(best)
        try:
            return _decode(data, best.encoding, final=False)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def decode_text_bytes(data: bytes, *, final: bool = True) -> str | None:
    """Decode a text original; ``None`` when the bytes look binary.

    ``final=False`` says ``data`` is a head cut at a byte limit.
    """
    marked = _decode_with_bom(data, final=final)
    if marked is not None:
        return marked
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return None
    try:
        return _decode(data, "utf-8", final=final)
    except UnicodeDecodeError:
        pass
    detected = _detected(data, final=final)
    if detected is not None:
        return detected
    return data.decode("latin-1")


__all__ = ["BINARY_SNIFF_BYTES", "decode_text_bytes"]
