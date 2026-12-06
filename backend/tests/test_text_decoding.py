"""Plain-text originals decode predictably: BOM, UTF-8, charset-normalizer, latin-1."""

import codecs

import pytest

from app.module.knowledge.domain.text_decode_domain import DETECT_SAMPLE_BYTES, decode_text_bytes
from app.module.knowledge.domain.thumbnail_domain import (
    SNAPSHOT_TEXT_HEAD_BYTES,
    ThumbnailRenderError,
)
from app.module.knowledge.exception.domain_error import EmptyContentError
from app.module.knowledge.service.file_service import FileService
from app.module.knowledge.service.thumbnail_renderer import render_thumbnail, text_head

ZH_HANS = "我们今天去公园散步，天气很好，阳光明媚。孩子们在草地上玩耍，老人们在树下下棋。"
ZH_HANT = "我們今天去公園散步，天氣很好，陽光明媚。孩子們在草地上玩耍，老人們在樹下下棋。"
JA = "今日は公園を散歩しました。天気がとても良くて、子供たちは芝生で遊んでいました。"


def test_valid_utf8_stays_utf8() -> None:
    text = "Plain ASCII, café, 公園, 公园 and 散歩."
    assert decode_text_bytes(text.encode("utf-8")) == text


def test_utf8_bom_is_stripped() -> None:
    assert decode_text_bytes(codecs.BOM_UTF8 + "公園 notes".encode()) == "公園 notes"


@pytest.mark.parametrize(
    ("bom", "encoding"),
    [(codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")],
)
def test_utf16_with_bom_is_accepted(bom: bytes, encoding: str) -> None:
    text = "Hello 公園\nsecond line"
    assert decode_text_bytes(bom + text.encode(encoding)) == text


@pytest.mark.parametrize(
    ("text", "encoding"),
    [(ZH_HANS, "gbk"), (ZH_HANT, "big5"), (JA, "shift_jis")],
    ids=["gbk", "big5", "shift_jis"],
)
def test_legacy_cjk_encodings_are_detected(text: str, encoding: str) -> None:
    data = text.encode(encoding)
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")
    assert decode_text_bytes(data) == text


@pytest.mark.parametrize(
    ("bom", "encoding"),
    [(codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be")],
    ids=["utf-32-le", "utf-32-be"],
)
def test_utf32_with_bom_is_accepted(bom: bytes, encoding: str) -> None:
    text = "Hello 公園 𝄞"
    assert decode_text_bytes(bom + text.encode(encoding)) == text


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        ("café", "cp1252"),
        ("naïve résumé", "cp1252"),
        ("El niño comió jamón en la mañana.", "cp1252"),
        ("“Quoted” – 10 €", "cp1252"),
        ("Größe Ärger Übermaß", "latin-1"),
        ("Crème fraîche, façade, garçon.", "latin-1"),
    ],
)
def test_short_western_single_byte_text_is_never_detected_as_something_else(
    text: str, encoding: str
) -> None:
    # Detection is limited to East Asian codecs; Western text keeps latin-1.
    data = text.encode(encoding)
    assert decode_text_bytes(data) == data.decode("latin-1")
    if encoding == "latin-1":
        assert decode_text_bytes(data) == text


def test_a_large_legacy_file_is_detected_from_a_bounded_prefix() -> None:
    line = ZH_HANS + "\n"
    data = line.encode("gbk") * (DETECT_SAMPLE_BYTES // len(line.encode("gbk")) * 3)
    assert len(data) > 2 * DETECT_SAMPLE_BYTES
    assert decode_text_bytes(data) == line * (len(data) // len(line.encode("gbk")))


def test_binary_is_refused() -> None:
    data = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256))
    assert decode_text_bytes(data) is None
    with pytest.raises(EmptyContentError):
        FileService._decode_text(data)


def test_undetectable_bytes_fall_back_to_latin1() -> None:
    data = bytes(range(1, 256)) * 4
    assert decode_text_bytes(data) == data.decode("latin-1")


def test_service_strips_the_bom() -> None:
    assert FileService._decode_text(codecs.BOM_UTF8 + b"notes") == "notes"


# --- thumbnail and card-preview heads (the same rule, cut at a byte limit) ----------


def test_utf16_text_gets_a_snapshot_head() -> None:
    data = codecs.BOM_UTF16_LE + ("Hello 公園\n" * 4000).encode("utf-16-le")
    assert len(data) > SNAPSHOT_TEXT_HEAD_BYTES
    head = text_head(data)
    assert head.startswith("Hello 公園\nHello")
    assert set(head.splitlines()) == {"Hello 公園"}
    assert render_thumbnail(data, ".txt") is not None


@pytest.mark.parametrize(
    ("text", "encoding"),
    [(ZH_HANS, "gbk"), (ZH_HANT, "big5"), (JA, "shift_jis")],
    ids=["gbk", "big5", "shift_jis"],
)
def test_legacy_cjk_heads_decode_like_ingestion(text: str, encoding: str) -> None:
    unit = (text + "\n").encode(encoding)
    data = unit * (SNAPSHOT_TEXT_HEAD_BYTES // len(unit) + 2)
    head = text_head(data)
    assert set(head.splitlines()) == {text}


@pytest.mark.parametrize("cut", [1, 2])
def test_utf8_char_cut_at_the_limit_is_dropped_not_replaced(cut: int) -> None:
    # One line without a newline, so no partial last line is dropped: the
    # three-byte 公 has ``cut`` bytes inside the limit.
    filler = b"a" * (SNAPSHOT_TEXT_HEAD_BYTES - cut)
    data = filler + "公園".encode() + b"tail"
    assert text_head(data) == "a" * len(filler)


def test_gbk_char_cut_at_the_limit_is_dropped() -> None:
    unit = ZH_HANS.encode("gbk")
    repeats = SNAPSHOT_TEXT_HEAD_BYTES // len(unit)
    pad = SNAPSHOT_TEXT_HEAD_BYTES - repeats * len(unit) - 1
    data = unit * repeats + b"a" * pad + "公园".encode("gbk") + b"tail"
    assert text_head(data) == ZH_HANS * repeats + "a" * pad


def test_binary_head_is_still_refused() -> None:
    with pytest.raises(ThumbnailRenderError) as raised:
        text_head(b"\x00\x01binary" * 10)
    assert raised.value.code == "text_binary"
