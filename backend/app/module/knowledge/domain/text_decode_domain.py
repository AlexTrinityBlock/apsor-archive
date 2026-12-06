"""Decode the bytes of an uploaded plain-text original into text.

The order is fixed so the result is predictable:

1. A byte-order mark (``codecs.BOM_*``) names the Unicode encoding; the text is
   decoded with it and the mark is dropped. This is how UTF-16 and UTF-32
   files, which are full of NUL bytes, are accepted.
2. Without a mark, a NUL byte in the first 8 KiB means binary: ``None``.
3. Valid UTF-8 is always UTF-8.
4. Anything else goes to ``charset_normalizer.from_bytes(data).best()``, the
   library's documented detection API (GBK/GB18030, Big5, Shift-JIS, ...). It
   returns ``None`` when no encoding decodes the bytes coherently.
5. Nothing detected: the latin-1 fallback, which decodes every byte.

Only new uploads and reindexing use this; stored chunks are never re-decoded.
"""

import codecs

from charset_normalizer import from_bytes

BINARY_SNIFF_BYTES = 8192

# UTF-32 marks first: the UTF-32-LE mark starts with the UTF-16-LE mark.
_BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


def _decode_with_bom(data: bytes) -> str | None:
    """The text after a byte-order mark, or ``None`` without a valid one."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return data[len(bom) :].decode(encoding)
            except UnicodeDecodeError:
                return None
    return None


def decode_text_bytes(data: bytes) -> str | None:
    """Decode a text original; ``None`` when the bytes look binary."""
    marked = _decode_with_bom(data)
    if marked is not None:
        return marked
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    best = from_bytes(data).best()
    if best is not None:
        return str(best)
    return data.decode("latin-1")


__all__ = ["BINARY_SNIFF_BYTES", "decode_text_bytes"]
