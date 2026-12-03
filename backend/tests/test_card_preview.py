"""Live text and table previews for chat file cards (read_file show_user_file).

The pure tests cover the bounds and truncation flags of the preview builders
for text, CSV/TSV, and workbooks. The integration tests run real agent turns
against the disposable database and prove the card carries the preview as
UI-only data while the model-facing tool result stays unchanged.
"""

import io
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.module.agent.domain.agent_domain import KIND_TOOL_RESULT
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.domain.card_preview_domain import (
    CARD_TABLE_CELL_CHARS,
    CARD_TABLE_COLUMNS,
    CARD_TABLE_ROWS,
    CARD_TEXT_MAX_CHARS,
    CARD_TEXT_MAX_LINES,
    LIBRARY_TEXT_MAX_CHARS,
    LIBRARY_TEXT_MAX_LINES,
    TextPreview,
    bound_preview_text,
    bound_table,
    card_preview_kind,
    delimited_table,
    safe_cut,
)
from app.module.knowledge.service.card_preview import (
    delimited_card_preview,
    spreadsheet_card_preview,
    text_card_preview,
)
from tests.conftest import UserClient

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(rows: list[list[Any]], *, title: str = "Budget") -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = title
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Pure builders
# ---------------------------------------------------------------------------


def test_preview_kind_by_extension() -> None:
    for ext in (".md", ".MARKDOWN", ".txt", ".json", ".jsonl", ".toml", ".ini", ".log", ".env"):
        assert card_preview_kind(ext) == "text", ext
    assert card_preview_kind(".csv") == "delimited"
    assert card_preview_kind(".tsv") == "delimited"
    for ext in (".xlsx", ".xls", ".xlsm", ".ods"):
        assert card_preview_kind(ext) == "spreadsheet", ext
    # Layout is the information: image cards.
    for ext in (".docx", ".pptx", ".pdf", ".png", ""):
        assert card_preview_kind(ext) is None, ext


def test_preview_text_keeps_lines_and_stays_bounded() -> None:
    text = "\n\n# Title\n\n- one\n\t- two  \n\n"
    assert bound_preview_text(text) == TextPreview("# Title\n\n- one\n    - two", False)
    assert bound_preview_text("  \n\n ") is None

    many = "\n".join(f"line {index}" for index in range(200))
    lines = bound_preview_text(many)
    assert lines is not None and lines.truncated
    assert len(lines.text.splitlines()) == CARD_TEXT_MAX_LINES

    # A line that does not fit ends the preview on the previous line boundary.
    wide = "short first line\n" + "\n".join("x" * 2_000 for _ in range(10))
    clipped = bound_preview_text(wide)
    assert clipped == TextPreview("short first line", True)

    # Only blank lines left out: nothing visible was cut.
    assert bound_preview_text("a\nb\n\n\n", max_lines=2) == TextPreview("a\nb", False)
    # The source itself was only a head of the file.
    assert bound_preview_text("a", more=True) == TextPreview("a", True)


def test_library_bounds_are_shorter() -> None:
    source = "\n".join(f"Paragraph {index}" + " word" * 10 for index in range(100))
    preview = bound_preview_text(
        source, max_chars=LIBRARY_TEXT_MAX_CHARS, max_lines=LIBRARY_TEXT_MAX_LINES
    )
    assert preview is not None and preview.truncated
    assert len(preview.text) <= LIBRARY_TEXT_MAX_CHARS
    assert len(preview.text.splitlines()) <= LIBRARY_TEXT_MAX_LINES
    assert source.startswith(preview.text)
    assert source[len(preview.text)] == "\n"  # cut on a line boundary


def test_one_long_line_is_cut_between_words_or_characters_safely() -> None:
    words = bound_preview_text("lorem ipsum " * 400)
    assert words is not None and words.truncated
    assert len(words.text) <= CARD_TEXT_MAX_CHARS
    assert words.text.endswith("ipsum") or words.text.endswith("lorem")

    # CJK without spaces is cut by code point.
    cjk = bound_preview_text("祖母的梅子果醬" * 400, max_chars=100)
    assert cjk is not None and cjk.truncated
    assert len(cjk.text) == 100

    # An emoji ZWJ sequence or modifier is never split from its base.
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    for offset in range(1, len(family)):
        cut = safe_cut("a" * (10 - offset) + family + "tail", 10)
        assert not cut.endswith("\u200d")
        assert cut == "a" * (10 - offset) or cut.endswith("\U0001f467")
    waved = safe_cut("abcd\U0001f44b\U0001f3fdxyz", 5)
    assert waved == "abcd"
    accented = safe_cut("abcde\u0301fgh", 5)
    assert accented == "abcd"
    # A flag's regional-indicator pair stays together.
    flag = "\U0001f1f9\U0001f1fc"
    assert safe_cut("abc" + flag + flag + "z", 6) == "abc" + flag
    assert safe_cut("abc" + flag + flag + "z", 5) == "abc" + flag


def test_cut_inside_a_code_fence_still_ends_on_a_line() -> None:
    source = "# Notes\n```python\n" + "\n".join(f"x = {index}" for index in range(100))
    preview = bound_preview_text(source, markdown=True, max_lines=10)
    assert preview is not None and preview.truncated
    assert preview.text.splitlines()[-1] == "x = 7"


def test_markdown_preview_drops_front_matter_only_for_markdown() -> None:
    source = "---\ntitle: secret meta\n---\n# Plum tree\nBody."
    assert bound_preview_text(source, markdown=True) == TextPreview("# Plum tree\nBody.", False)
    plain = bound_preview_text(source)
    assert plain is not None and plain.text.startswith("---")


def test_text_card_preview_decodes_pretty_prints_masks_and_rejects_binary() -> None:
    assert text_card_preview("# 食譜\n\n- flour".encode(), ".md") == TextPreview(
        "# 食譜\n\n- flour", False
    )
    pretty = text_card_preview(b'{"name":"apsor","items":[1]}', ".json")
    assert pretty is not None and pretty.text.splitlines()[1] == '  "name": "apsor",'
    env = text_card_preview(b"# keys\nAPI_KEY=very-secret\nEMPTY=\n", ".env")
    assert env is not None and "very-secret" not in env.text
    assert env.text.splitlines() == [
        "# keys",
        "API_KEY=\u2022\u2022\u2022\u2022\u2022\u2022",
        "EMPTY=",
    ]
    assert text_card_preview(b"\x00\x01binary", ".txt") is None
    assert text_card_preview(b"a", ".txt", more=True) == TextPreview("a", True)


def test_bound_table_clips_cells_and_reports_truncation() -> None:
    long_cell = "word " * 40
    rows = [[f"c{col}" for col in range(9)] for _ in range(10)]
    rows[1][0] = long_cell
    table = bound_table(rows, sheet="Sheet1")
    assert table is not None
    assert table.sheet == "Sheet1"
    assert len(table.rows) == CARD_TABLE_ROWS
    assert all(len(row) == CARD_TABLE_COLUMNS for row in table.rows)
    assert table.truncated_rows and table.truncated_cols
    assert len(table.rows[1][0]) == CARD_TABLE_CELL_CHARS
    assert table.rows[1][0].endswith("…")
    assert all(len(cell) <= CARD_TABLE_CELL_CHARS for row in table.rows for cell in row)

    small = bound_table([["a", "b"], ["1"]])
    assert small is not None
    assert small.rows == (("a", "b"), ("1", ""))
    assert not small.truncated_rows and not small.truncated_cols
    assert bound_table([["", " "], []]) is None


def test_delimited_table_csv_and_tsv() -> None:
    csv_text = '\n\nname,age,city\nAda,36,London\n"Lovelace, A",36,"multi\nline"\n'
    table = delimited_table(csv_text, delimiter=",")
    assert table is not None
    assert table.sheet is None
    assert table.rows[0] == ("name", "age", "city")
    assert table.rows[2] == ("Lovelace, A", "36", "multi line")
    assert not table.truncated_rows and not table.truncated_cols

    tsv = delimited_table("a\tb\n1\t2\n", delimiter="\t")
    assert tsv is not None and tsv.rows == (("a", "b"), ("1", "2"))

    head_cut = delimited_table("a,b\n1,2\n", delimiter=",", more_rows=True)
    assert head_cut is not None and head_cut.truncated_rows


def test_delimited_card_preview_flags_rows_and_columns() -> None:
    header = ",".join(f"h{col}" for col in range(8))
    body = "\n".join(",".join(str(row * col) for col in range(8)) for row in range(20))
    table = delimited_card_preview(f"{header}\n{body}\n".encode(), ".csv", truncated=False)
    assert table is not None
    assert len(table.rows) == CARD_TABLE_ROWS
    assert table.rows[0] == tuple(f"h{col}" for col in range(CARD_TABLE_COLUMNS))
    assert table.truncated_rows and table.truncated_cols
    assert delimited_card_preview(b"a,b\n", ".txt", truncated=False) is None


def test_spreadsheet_card_preview_reads_the_sheet_name_and_flags() -> None:
    rows: list[list[Any]] = [["Month", "Income", "Spend", "Note", "Tag", "Extra"]]
    rows += [
        [f"2026-{month:02d}", 1000 * month, 400 * month, "x", "y", "z"] for month in range(1, 13)
    ]
    table = spreadsheet_card_preview(_xlsx(rows, title="Household"), ".xlsx")
    assert table is not None
    assert table.sheet == "Household"
    assert table.rows[0] == ("Month", "Income", "Spend", "Note", "Tag")
    assert table.rows[1][1] == "1000"
    assert len(table.rows) == CARD_TABLE_ROWS
    assert table.truncated_rows and table.truncated_cols

    exact = spreadsheet_card_preview(_xlsx([["a", "b"], [1, 2]]), ".xlsx")
    assert exact is not None
    assert exact.rows == (("a", "b"), ("1", "2"))
    assert not exact.truncated_rows and not exact.truncated_cols

    assert spreadsheet_card_preview(_xlsx([]), ".xlsx") is None
    assert spreadsheet_card_preview(b"not a workbook", ".xlsx") is None


# ---------------------------------------------------------------------------
# Agent turns: the card carries the preview, the model never sees it
# ---------------------------------------------------------------------------


def _upload(client: TestClient, path: str, data: bytes, mime_type: str) -> int:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, mime_type)},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _show(client: TestClient, file_id: int) -> tuple[dict[str, Any], str]:
    """Run one show_user_file turn; return the card and the model's tool text."""
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "read_file",
                {"file_id": file_id, "show_user_file": True},
                call_id="call_card",
            ),
            text_result("Here it is."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    created = client.post("/api/v1/agent/conversations", json={"title": "Cards"})
    assert created.status_code == 201, created.text
    response = client.post(
        f"/api/v1/agent/conversations/{created.json()['id']}/messages",
        json={"content": "Show me the file."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    entry = next(item for item in response.json()["entries"] if item["kind"] == KIND_TOOL_RESULT)
    tool = next(
        message
        for message in fake.requests[1].messages
        if message.get("role") == "tool" and message.get("tool_call_id") == "call_card"
    )
    content = tool["content"]
    text = content[0]["text"] if isinstance(content, list) else content
    return entry["data"]["resource"], text


def test_markdown_card_carries_live_text_outside_the_model_context(client: TestClient) -> None:
    source = "# Plum tree\n\n- planted in March\n- by the **gate**\n\n[map](https://example.com)"
    file_id = _upload(client, "/notes/plum.md", source.encode(), "text/markdown")
    resource, text = _show(client, file_id)
    assert resource["preview_text"] == source
    assert resource["preview_text_truncated"] is False
    assert resource["live_preview"] is True
    assert "preview_table" not in resource
    # The thumbnail stays as the fallback for older clients.
    assert resource["thumbnail"] is not None
    shown = text[text.index("<shown_to_user") :]
    assert "preview" not in shown and "planted in March" not in shown


def test_csv_and_xlsx_cards_carry_a_bounded_table(client: TestClient) -> None:
    csv_rows = "\n".join(f"{row},{row * 2},{row * 3}" for row in range(10))
    csv_id = _upload(client, "/data/table.csv", f"a,b,c\n{csv_rows}\n".encode(), "text/csv")
    resource, text = _show(client, csv_id)
    table = resource["preview_table"]
    assert table["sheet"] is None
    assert table["rows"][0] == ["a", "b", "c"]
    assert len(table["rows"]) == CARD_TABLE_ROWS
    assert table["truncated_rows"] is True and table["truncated_cols"] is False
    assert "preview_text" not in resource
    assert "truncated_rows" not in text

    workbook = _xlsx([["Month", "Income"], ["2026-01", 1000]], title="Household")
    xlsx_id = _upload(client, "/data/budget.xlsx", workbook, XLSX_MIME)
    resource, _ = _show(client, xlsx_id)
    assert resource["preview_table"] == {
        "sheet": "Household",
        "rows": [["Month", "Income"], ["2026-01", "1000"]],
        "truncated_rows": False,
        "truncated_cols": False,
    }


def test_env_card_shows_masked_text(client: TestClient) -> None:
    env_id = _upload(client, "/config/app.env", b"API_KEY=very-secret\n", "text/plain")
    resource, _ = _show(client, env_id)
    assert resource["preview_text"] == "API_KEY=\u2022\u2022\u2022\u2022\u2022\u2022"


def test_long_text_card_reports_truncation(client: TestClient) -> None:
    source = "\n".join(f"Line {index} of the diary." for index in range(500))
    file_id = _upload(client, "/notes/diary.txt", source.encode(), "text/plain")
    resource, _ = _show(client, file_id)
    assert resource["preview_text_truncated"] is True
    assert source.startswith(resource["preview_text"])


# ---------------------------------------------------------------------------
# File Library tile text: GET /files/{id}/preview-text
# ---------------------------------------------------------------------------


def test_preview_text_endpoint_returns_bounded_text(client: TestClient) -> None:
    source = "# Plum tree\n\n" + "\n".join(f"- item {index}" for index in range(100))
    file_id = _upload(client, "/notes/plum.md", source.encode(), "text/markdown")
    response = client.get(f"/api/v1/files/{file_id}/preview-text")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-cache"
    body = response.json()
    assert body["file_id"] == file_id
    assert body["truncated"] is True
    assert source.startswith(body["text"])
    assert len(body["text"]) <= LIBRARY_TEXT_MAX_CHARS
    assert len(body["text"].splitlines()) <= LIBRARY_TEXT_MAX_LINES

    short_id = _upload(client, "/notes/short.txt", b"Just one line.", "text/plain")
    short = client.get(f"/api/v1/files/{short_id}/preview-text").json()
    assert short == {"file_id": short_id, "text": "Just one line.", "truncated": False}


def test_preview_text_is_null_for_non_text_formats(client: TestClient) -> None:
    csv_id = _upload(client, "/data/table.csv", b"a,b\n1,2\n", "text/csv")
    body = client.get(f"/api/v1/files/{csv_id}/preview-text").json()
    assert body == {"file_id": csv_id, "text": None, "truncated": False}
    workbook = _xlsx([["a"], [1]])
    xlsx_id = _upload(client, "/data/book.xlsx", workbook, XLSX_MIME)
    assert client.get(f"/api/v1/files/{xlsx_id}/preview-text").json()["text"] is None


def test_preview_text_never_reads_another_account_or_a_shared_file(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file_id = _upload(
        alice.client, "/notes/secret.md", b"The vault code is swordfish.", "text/markdown"
    )
    own = alice.client.get(f"/api/v1/files/{file_id}/preview-text")
    assert own.status_code == 200 and "swordfish" in own.json()["text"]

    denied = bob.client.get(f"/api/v1/files/{file_id}/preview-text")
    assert denied.status_code == 404
    assert denied.json()["error"] == "file_not_found"
    assert "swordfish" not in denied.text

    share = alice.client.post(
        "/api/v1/shares",
        json={"file_id": file_id, "recipient_user_id": bob.user_id},
    )
    assert share.status_code == 201, share.text
    shared = bob.client.get(f"/api/v1/files/{file_id}/preview-text")
    assert shared.status_code == 404
    assert "swordfish" not in shared.text
