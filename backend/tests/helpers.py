"""Small API helpers shared by integration tests."""

import base64
import io

from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.util import Inches

from app.module.knowledge.domain.chunking_domain import chunk_text
from app.module.knowledge.domain.file_text_domain import ChunkSpan, FileText
from app.module.knowledge.schema.file_schema import FileTextReadSchema
from app.module.knowledge.service.file_service import file_text_read

# A 1x1 blue PNG used to give a synthetic deck an embedded media part.
BLUE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def create_text(
    client: TestClient,
    path: str,
    content: str,
    occurred_at: str | None = None,
) -> dict[str, object]:
    """Create a text file through the public API."""
    payload: dict[str, object] = {"path": path, "content": content}
    if occurred_at is not None:
        payload["occurred_at"] = occurred_at
    response = client.post("/api/v1/files/text", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def build_pptx_deck() -> bytes:
    """Build a two-slide deck with text, a table, notes, and embedded media."""
    presentation = Presentation()
    blank = presentation.slide_layouts[6]

    first = presentation.slides.add_slide(blank)
    textbox = first.shapes.add_textbox(
        Inches(0.5),
        Inches(0.5),
        Inches(8),
        Inches(2),
    )
    textbox.text_frame.text = "Quarterly review of the workshop budget"
    first.notes_slide.notes_text_frame.text = "Mention the bearing replacement timeline."

    second = presentation.slides.add_slide(blank)
    table = second.shapes.add_table(
        2,
        2,
        Inches(0.5),
        Inches(0.5),
        Inches(8),
        Inches(2),
    ).table
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Qty"
    table.cell(1, 0).text = "Bearing"
    table.cell(1, 1).text = "12"
    second.shapes.add_picture(
        io.BytesIO(BLUE_PNG),
        Inches(5),
        Inches(3),
        Inches(1),
        Inches(1),
    )

    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def create_memory(
    client: TestClient,
    content: str,
    occurred_at: str,
    supersedes: list[int] | None = None,
) -> dict[str, object]:
    """Create a memory through the public API."""
    response = client.post(
        "/api/v1/memories",
        json={
            "content": content,
            "occurred_at": occurred_at,
            "supersedes": supersedes or [],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def add_story_memories(
    client: TestClient,
    items: list[tuple[str, str, str]],
) -> list[int]:
    """Insert global story memories ``(locale, title, content)`` as root would.

    Runs in a root system session through the knowledge slice's story memory
    service, so each row gets its chunk and an embedding from the app's current
    embedder. Returns the new memory ids in order.
    """
    from app.module.knowledge.dependencies import build_story_memory_service

    state = client.app.state

    async def run() -> list[int]:
        ids: list[int] = []
        async with state.db.system_session() as session:
            service = build_story_memory_service(state, session)
            for locale, title, content in items:
                created = await service.create(locale=locale, title=title, content=content)
                ids.append(created.memory_id)
        return ids

    return client.portal.call(run)


class KeywordEmbedder:
    """A deterministic semantic stand-in: one axis per keyword, plus a constant."""

    model_name = "fake-semantic"
    dimension = 5
    words = ("rain", "clock", "seed", "star")

    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        vectors = []
        for value in texts:
            lowered = value.lower()
            vectors.append([1.0 if word in lowered else 0.0 for word in self.words] + [0.05])
        return vectors


def use_keyword_embedder(client: TestClient) -> KeywordEmbedder:
    """Make the app's runtime embedder the keyword stand-in (archive and pool)."""
    embedder = KeywordEmbedder()
    client.app.state.ai_runtime.embedder = embedder
    return embedder


def build_text_pdf(pages: list[list[str]]) -> bytes:
    """A minimal text PDF: one page per entry, one Helvetica line per string.

    Written by hand (no PDF writer dependency) so pypdf's text layer is exact.
    An empty list makes a page without text.
    """
    objects: list[bytes] = []
    page_count = len(pages)
    kids = " ".join(f"{3 + index * 2} 0 R" for index in range(page_count))
    font_id = 3 + page_count * 2
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode())
    for index, lines in enumerate(pages):
        content_id = 4 + index * 2
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode()
        )
        commands = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
        for line in lines:
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({escaped}) Tj T*")
        commands.append("ET")
        stream = "\n".join(commands).encode("latin-1")
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(output.tell())
        output.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        output.write(f"{offset:010d} 00000 n \n".encode())
    output.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return output.getvalue()


def fake_text_read(
    file_id: int,
    raw_file_path: str,
    text: str,
    *,
    offset: int | None = None,
    chunk: int | None = None,
    length: int,
    page: int | None = None,
    verbatim: bool = False,
) -> FileTextReadSchema:
    """What ``FileService.read_text`` returns for ``text`` cut into its windows.

    For fake file services: the read goes through the real slicing
    (``file_text_read``); every window carries ``page`` when given.
    """
    spans = tuple(
        ChunkSpan(draft.index, draft.char_start or 0, draft.char_end or 0, page, page)
        for draft in chunk_text(text)
    )
    return file_text_read(
        file_id=file_id,
        raw_file_path=raw_file_path,
        file_name=raw_file_path.rsplit("/", 1)[-1],
        file_text=FileText(text, spans, verbatim=verbatim),
        total_chunks=len(spans),
        indexed=True,
        offset=offset,
        chunk=chunk,
        length=length,
    )
