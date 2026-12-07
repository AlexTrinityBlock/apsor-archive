"""Offset reads: one contiguous slice of a text, its coordinates, and its seams.

``read_text`` is the one slicing rule of read_file and read_memory (spec §3,
§4); ``build_file_text`` places a file's chunks in the text an offset
indexes, and ``seams`` reports where those chunks sit around a read as
coordinates only (spec §3.1). Pure functions: no database.
"""

from app.module.knowledge.domain.chunking_domain import chunk_text
from app.module.knowledge.domain.file_text_domain import (
    ChunkRow,
    ChunkSpan,
    build_file_text,
    seams,
)
from app.shared.text.read_slice import READ_MAX_CHARS, READ_UNIT, read_text
from app.shared.text.windows import (
    WINDOW_CHARS,
    WINDOW_OVERLAP_CHARS,
    WINDOW_SHAPE,
    WINDOW_STRIDE_CHARS,
)


def _rows(text: str) -> list[ChunkRow]:
    return [
        ChunkRow(draft.index, draft.content, draft.page_start, draft.page_end)
        for draft in chunk_text(text)
    ]


# --- read_text --------------------------------------------------------------------------


def test_a_read_is_a_slice_with_the_shared_fields() -> None:
    text = "".join(str(index % 10) for index in range(10_000))
    read = read_text(text, offset=1_539, length=411)
    assert read.text == text[1_539:1_950]
    assert read.fields() == {
        "unit": READ_UNIT,
        "total_chars": 10_000,
        "offset_start": 1_539,
        "offset_end": 1_950,
        "show_char_length": 411,
        "requested_char_length": 411,
        "truncated": True,
        # The end is exclusive, so the next unread character is offset_end.
        "next_offset": 1_950,
    }
    assert read.notes == ()


def test_the_length_is_clamped_and_both_lengths_are_reported() -> None:
    read = read_text("x" * 9_000, offset=0, length=9_000)
    assert read.show_char_length == READ_MAX_CHARS
    assert read.requested_char_length == 9_000
    assert read.next_offset == READ_MAX_CHARS


def test_the_edge_cases_of_the_spec() -> None:
    past = read_text("abc", offset=3, length=10)
    assert (past.text, past.truncated, past.next_offset, past.notes) == (
        "",
        False,
        None,
        ("offset_past_end",),
    )
    clamped = read_text("abc", offset=-4, length=2)
    assert (clamped.text, clamped.offset_start, clamped.notes) == ("ab", 0, ("offset_clamped",))
    empty = read_text("", offset=0, length=10)
    assert (empty.total_chars, empty.text, empty.notes) == (0, "", ("empty",))
    whole = read_text("abc", offset=0, length=10)
    assert whole.truncated is False and whole.next_offset is None


def test_the_unit_is_characters_not_bytes() -> None:
    text = "館員🌙" * 1_000  # 3,000 characters, far more bytes
    read = read_text(text, offset=2, length=3)
    assert read.text == "🌙館員"
    assert read.total_chars == 3_000


# --- seams ------------------------------------------------------------------------------


def test_seams_are_coordinates_of_the_chunks_around_a_read() -> None:
    spans = [ChunkSpan(4, 1_161, 1_572), ChunkSpan(5, 1_539, 1_950), ChunkSpan(6, 1_917, 2_328)]
    found = seams(spans, 1_539, 1_950)  # exactly chunk 5
    assert [span.chunk for span in found.spans] == [4, 5, 6]
    assert found.seam_offsets == (1_917,)
    # Chunk 4 also holds 1,539-1,572 and chunk 6 also 1,917-1,950.
    assert found.overlap_prev_chars == 33
    assert found.overlap_next_chars == 33
    assert (found.chunk_start, found.chunk_end) == (4, 6)

    inside = seams(spans, 1_600, 1_700)
    assert [span.chunk for span in inside.spans] == [5]
    assert inside.seam_offsets == ()
    # Chunk 5 starts before the read and runs past it: reading it would repeat
    # all 100 characters, on either side.
    assert inside.overlap_prev_chars == 100
    assert inside.overlap_next_chars == 100
    assert seams(spans, 10, 10).spans == ()


def test_window_seams_overlap_by_exactly_the_window_overlap() -> None:
    text = "".join(chr(0x4E00 + index % 500) for index in range(3_000))
    file_text = build_file_text(_rows(text), WINDOW_SHAPE, original=text)
    assert file_text.verbatim and file_text.text == text
    span = file_text.chunk_span(3)
    assert span is not None and span.start == 2 * WINDOW_STRIDE_CHARS
    found = seams(file_text.spans, span.start, span.end)
    assert found.overlap_prev_chars == WINDOW_OVERLAP_CHARS
    assert found.overlap_next_chars == WINDOW_OVERLAP_CHARS
    assert span.end - span.start == WINDOW_CHARS


# --- the file's text --------------------------------------------------------------------


def test_a_plain_text_original_is_the_text_offsets_index() -> None:
    original = "\r\n  Title\r\n\r\n" + "plain words, " * 300 + "\r\n"
    file_text = build_file_text(_rows(original), WINDOW_SHAPE, original=original)
    assert file_text.verbatim is True
    assert file_text.text == original
    for span in file_text.spans:
        piece = original[span.start : span.end]
        assert piece.strip()  # every window sits on real text of the original


def test_extracted_text_is_rebuilt_from_its_windows() -> None:
    extracted = "Page one text. " * 80 + "\n\n" + "Page two text. " * 80
    rows = [
        ChunkRow(draft.index, draft.content, 1 if draft.index < 4 else 2, 2)
        for draft in chunk_text(extracted)
    ]
    file_text = build_file_text(rows, WINDOW_SHAPE)
    assert file_text.verbatim is False
    assert file_text.text == extracted.strip()
    for row, span in zip(rows, file_text.spans, strict=True):
        assert file_text.text[span.start : span.end] == row.content
        assert span.page_start == row.page_start
    assert file_text.spans[1].start == WINDOW_STRIDE_CHARS


def test_an_original_that_no_longer_matches_falls_back_to_the_chunks() -> None:
    text = "alpha beta gamma " * 100
    file_text = build_file_text(_rows(text), WINDOW_SHAPE, original="something else entirely")
    assert file_text.verbatim is False
    assert file_text.text == text.strip()
