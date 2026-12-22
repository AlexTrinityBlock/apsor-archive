"""Inline images in the agent's HTML mail (archive-tools-v48, v49).

The model writes ``archive:file/<id>``, ``archive:avatar``, or
``archive:user-avatar`` as an img src; the backend reads the person's own
picture (the speaker's portrait, or the person's profile picture), compresses
it, attaches it by Content-ID, and the send card lists it. A person without a
profile picture gets their name as text instead. Google is ``FakeWorkspace``;
nothing reaches the network.
"""

import base64
import json
from collections.abc import Callable
from email import message_from_bytes, policy
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, text

from app.infrastructure.cache.agent_run_bus import InMemoryRunEventBus
from app.infrastructure.config.settings import REPOSITORY_ROOT
from app.module.agent.domain.mail_image_domain import (
    AVATAR_BACKGROUND,
    AVATAR_EDGE,
    LIGHT_COLOR_SCHEME,
    LIGHT_FRAME_END,
    LIGHT_FRAME_START,
    MAX_EDGE,
    MAX_INLINE_IMAGES,
    ImageRef,
    MailImageError,
    attachment_name,
    compress_avatar,
    compress_image,
    count_sources,
    distinct_copy,
    find_placeholders,
    light_color_scheme,
    name_fallback,
    replace_image_elements,
    rewrite_sources,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.connector.domain.gmail_domain import build_raw_message
from app.module.connector.schema.google_agent_schema import GmailInlineImage
from tests.conftest import UserClient
from tests.google_fake import FakeWorkspace
from tests.test_agent_schedules import _entries, _execute, _fired, _results, _row
from tests.test_google_agent_tools import connect, resolve
from tests.test_user_avatar import UPLOAD as AVATAR_UPLOAD

PREFERENCE = "/api/v1/companions/preference"
PUBLIC = REPOSITORY_ROOT / "frontend" / "public"


def _png(width: int, height: int, *, mode: str = "RGB", alpha: int = 255) -> bytes:
    color: tuple[int, ...] = (200, 40, 40) if mode == "RGB" else (200, 40, 40, alpha)
    image = Image.new(mode, (width, height), color)
    # A gradient so the encoder has real detail to keep.
    for x in range(0, width, max(1, width // 64)):
        for y in range(0, height, max(1, height // 64)):
            pixel = (x % 256, y % 256, (x + y) % 256)
            image.putpixel((x, y), pixel if mode == "RGB" else (*pixel, alpha))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _jpeg_with_exif(width: int, height: int) -> bytes:
    image = Image.new("RGB", (width, height), (10, 120, 200))
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
    exif[0x010F] = "CameraMaker"
    exif[0x8825] = {1: "N", 2: (25.0, 2.0, 0.0), 3: "E", 4: (121.0, 30.0, 0.0)}
    output = BytesIO()
    image.save(output, format="JPEG", exif=exif.tobytes(), quality=95)
    return output.getvalue()


def _parse(raw: str) -> EmailMessage:
    message = message_from_bytes(base64.urlsafe_b64decode(raw + "=="), policy=policy.default)
    assert isinstance(message, EmailMessage)
    return message


def _images_of(message: EmailMessage) -> tuple[str, list[EmailMessage]]:
    """The HTML and the inline image parts of an alternative/related message."""
    assert message.get_content_type() == "multipart/alternative"
    plain, related = list(message.iter_parts())
    assert plain.get_content_type() == "text/plain"
    assert related.get_content_type() == "multipart/related"
    html, *images = list(related.iter_parts())
    assert html.get_content_type() == "text/html"
    return str(html.get_content()), [part for part in images if isinstance(part, EmailMessage)]


def _upload(client: TestClient, path: str, data: bytes, mime: str = "image/png") -> int:
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, mime)},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _turn(client: TestClient, scripted: list[Any], conversation_id: int | None = None) -> Any:
    client.app.state.agent_chat_generator = FakeChatGenerator(scripted)  # type: ignore[attr-defined]
    if conversation_id is None:
        conversation_id = int(
            client.post("/api/v1/agent/conversations", json={"title": "Mail"}).json()["id"]
        )
    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Write the mail."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _results_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]


def _send(body: str, **extra: Any) -> dict[str, Any]:
    return {"to": ["bob@example.com"], "subject": "Photos", "body": body, "html": True, **extra}


def _draft_avatar(client: TestClient, workspace: FakeWorkspace) -> bytes:
    """Save a draft that embeds archive:avatar and return the embedded bytes."""
    body = _turn(
        client,
        [
            tool_call_result(
                "gmail_draft", _send('<p>Hi</p><img src="archive:avatar" alt="me">'), call_id="d1"
            ),
            text_result("Drafted."),
        ],
    )
    (result,) = _results_of(body)
    assert result["data"]["status"] == "ok", result["data"]
    name, saved = workspace.calls[-1]
    assert name == "gmail_save_draft"
    html, images = _images_of(_parse(saved["raw"]))
    (image,) = images
    assert f'src="cid:{str(image["Content-ID"]).strip("<>")}"' in html
    payload = image.get_content()
    assert isinstance(payload, bytes)
    return payload


# -- placeholders --------------------------------------------------------------------


def test_placeholders_are_listed_once_in_order_and_rewritten_to_cid() -> None:
    body = (
        "<img src=\"archive:file/7\"><p>x</p><img src='archive:avatar'>"
        '<img alt="again" src="archive:file/7"><img src="https://example.com/a.png">'
    )
    refs = find_placeholders(body, html=True)
    assert refs == [ImageRef("file", 7), ImageRef("avatar")]
    assert count_sources(body, "archive:file/7") == 2
    ids = {"archive:file/7": ["aa@apsor", "cc@apsor"], "archive:avatar": ["bb@apsor"]}
    rewritten = rewrite_sources(body, ids)
    # Each use gets its own Content-ID, in document order.
    assert rewritten.index('src="cid:aa@apsor"') < rewritten.index('src="cid:cc@apsor"')
    assert "src='cid:bb@apsor'" in rewritten and "archive:" not in rewritten
    assert find_placeholders("<p>No pictures.</p>", html=True) == []
    assert find_placeholders("Plain text.", html=False) == []


@pytest.mark.parametrize(
    ("body", "html", "says"),
    [
        ('<img src="data:image/png;base64,AAAA">', True, "archive:file/<file_id>"),
        ('<img src="cid:abc@x">', True, "archive:file/<file_id>"),
        ('<img src="archive:avatar"> see archive:file/3', True, "outside an img"),
        ('<img src="x" alt="archive:avatar">', True, "outside an img"),
        ('<img src="archive:file/abc">', True, "not an image placeholder"),
        ("Hello archive:avatar", False, "html to true"),
    ],
)
def test_bad_sources_are_refused_with_an_explanation(body: str, html: bool, says: str) -> None:
    with pytest.raises(MailImageError) as caught:
        find_placeholders(body, html=html)
    assert says in str(caught.value)


def test_at_most_ten_distinct_images() -> None:
    body = "".join(f'<img src="archive:file/{n}">' for n in range(1, MAX_INLINE_IMAGES + 1))
    assert len(find_placeholders(body + '<img src="archive:file/1">', html=True)) == 10
    with pytest.raises(MailImageError, match="at most 10"):
        find_placeholders(body + '<img src="archive:file/99">', html=True)


# -- compression ---------------------------------------------------------------------


def test_a_big_png_photo_becomes_a_jpeg_within_the_long_edge() -> None:
    source = _png(4000, 2500)
    compressed = compress_image(source)
    assert compressed.mime_type == "image/jpeg"
    assert (compressed.width, compressed.height) == (MAX_EDGE, 1000)
    assert len(compressed.data) < len(source)
    with Image.open(BytesIO(compressed.data)) as decoded:
        assert decoded.format == "JPEG" and decoded.info.get("progressive") == 1


def test_a_small_image_is_never_upscaled() -> None:
    compressed = compress_image(_png(120, 80))
    assert (compressed.width, compressed.height) == (120, 80)


def test_exif_orientation_is_applied_and_every_tag_is_dropped() -> None:
    source = _jpeg_with_exif(3200, 1800)
    with Image.open(BytesIO(source)) as original:
        assert original.getexif().get(0x8825)  # the source carries GPS
    compressed = compress_image(source)
    assert compressed.mime_type == "image/jpeg"
    # Orientation 6 turns the landscape source upright (portrait), then 1600 long edge.
    assert (compressed.width, compressed.height) == (900, MAX_EDGE)
    with Image.open(BytesIO(compressed.data)) as decoded:
        assert len(decoded.getexif()) == 0
        assert "exif" not in decoded.info and "icc_profile" not in decoded.info
    assert b"CameraMaker" not in compressed.data


def test_real_transparency_stays_png_and_opaque_alpha_becomes_jpeg() -> None:
    transparent = compress_image(_png(2000, 1000, mode="RGBA", alpha=120))
    assert transparent.mime_type == "image/png"
    assert (transparent.width, transparent.height) == (MAX_EDGE, 800)
    with Image.open(BytesIO(transparent.data)) as decoded:
        assert decoded.mode == "RGBA"
    opaque = compress_image(_png(300, 200, mode="RGBA", alpha=255))
    assert opaque.mime_type == "image/jpeg"


def test_the_portrait_is_a_small_opaque_jpeg_on_parchment() -> None:
    source = (PUBLIC / "companions/quill/portrait.avif").read_bytes()
    avatar = compress_avatar(source)
    assert avatar.mime_type == "image/jpeg"
    assert max(avatar.width, avatar.height) <= AVATAR_EDGE
    assert len(avatar.data) < len(compress_image(source).data)
    with Image.open(BytesIO(avatar.data)) as decoded:
        # No alpha at all: mobile clients show a transparent PNG colour-inverted.
        assert decoded.mode == "RGB"
        # The transparent corner became the parchment backdrop: not black, and
        # not white (the Gmail app inverts a mostly white picture in dark mode).
        corner = decoded.getpixel((0, 0))
        assert all(abs(a - b) <= 6 for a, b in zip(corner, AVATAR_BACKGROUND, strict=True))
    big = compress_avatar((PUBLIC / "icon-512.png").read_bytes())
    assert max(big.width, big.height) == AVATAR_EDGE
    opaque = compress_avatar(_png(600, 400))
    assert (opaque.mime_type, opaque.width) == ("image/jpeg", AVATAR_EDGE)


def test_a_file_that_is_not_a_picture_is_refused() -> None:
    with pytest.raises(MailImageError, match="could not be read"):
        compress_image(b"%PDF-1.7 not a picture")


# -- MIME ----------------------------------------------------------------------------


def test_the_message_is_alternative_text_then_related_html_and_images() -> None:
    image = compress_image(_png(64, 64))
    raw = build_raw_message(
        to=["a@example.com"],
        subject="Hello",
        body='<p>Look</p><img src="cid:1f2e@apsor" alt="view">',
        html=True,
        inline_images=[
            GmailInlineImage(
                content_id="1f2e@apsor",
                data=image.data,
                mime_type=image.mime_type,
                filename="v.jpg",
            )
        ],
        in_reply_to="<m2@mail.example.com>",
        references="<m2@mail.example.com>",
    )
    message = _parse(raw)
    assert message["In-Reply-To"] == "<m2@mail.example.com>"
    html, (part,) = _images_of(message)
    assert 'src="cid:1f2e@apsor"' in html
    assert part["Content-ID"] == "<1f2e@apsor>"
    assert part["X-Attachment-Id"] == "ii_1f2e"
    assert part.get_content_disposition() == "inline"
    assert part.get_filename() == "v.jpg" and part.get_content_type() == "image/jpeg"
    assert part.get_content() == image.data
    text_part = next(message.iter_parts())
    assert "Look" in str(text_part.get_content()) and "cid:" not in str(text_part.get_content())


# -- through the agent ---------------------------------------------------------------


def test_send_attaches_each_use_and_the_card_shows_metadata(
    client: TestClient,
) -> None:
    workspace = connect(client)
    photo = _upload(client, "/photos/harbour.png", _png(3000, 2000))
    body = _turn(
        client,
        [
            tool_call_result(
                "gmail_send",
                _send(
                    f'<p>Hi</p><img src="archive:file/{photo}" alt="harbour">'
                    f'<img src="archive:file/{photo}"><img src="archive:avatar" alt="me">'
                ),
                call_id="s1",
            ),
            text_result("Sent."),
        ],
    )
    assert body["run"]["status"] == "waiting", body
    approval = body["pending_approvals"][0]
    cards = approval["preview"]["inline_images"]
    assert [card["kind"] for card in cards] == ["file", "avatar"]
    assert cards[0]["file_id"] == photo and cards[0]["file_name"] == "harbour.png"
    assert cards[0]["mime_type"] == "image/jpeg" and cards[0]["width"] == MAX_EDGE
    assert cards[1]["source"] == "preset" and cards[1]["preset_id"] == "vellum"
    # The photo is used twice, so it is attached twice (the copy a few bytes
    # longer for its comment).
    photo_bytes = cards[0]["size_bytes"]
    assert 2 * photo_bytes + cards[1]["size_bytes"] < approval["preview"]["inline_bytes"]
    assert approval["preview"]["inline_bytes"] < 2 * photo_bytes + cards[1]["size_bytes"] + 40
    # Only ids and metadata are stored: no bytes or data URLs.
    stored = json.dumps(approval["preview"])
    assert "base64" not in stored and len(stored) < 20_000
    assert "gmail_send" not in workspace.names()

    approved = resolve(client, approval, "approve")
    assert approved["run"]["status"] == "completed"
    name, sent = workspace.calls[-1]
    assert name == "gmail_send"
    html, images = _images_of(_parse(sent["raw"]))
    assert len(images) == 3
    content_ids = [str(part["Content-ID"]).strip("<>") for part in images]
    assert len(set(content_ids)) == 3 and all(cid.endswith("@apsor") for cid in content_ids)
    # The Gmail app shows a second reference to one part as a broken image.
    assert all(html.count(f'src="cid:{cid}"') == 1 for cid in content_ids)
    attachment_ids = [str(part["X-Attachment-Id"]) for part in images]
    assert len(set(attachment_ids)) == 3 and all(a.startswith("ii_") for a in attachment_ids)
    assert "archive:" not in html
    assert LIGHT_COLOR_SCHEME in html
    assert images[0].get_filename() == "harbour.jpg"
    first, second = images[0].get_content(), images[1].get_content()
    # Distinct bytes and names: the Gmail app breaks an identical later part.
    assert len(first) == photo_bytes and first != second
    assert images[1].get_filename() == "harbour-2.jpg"
    with Image.open(BytesIO(first)) as a, Image.open(BytesIO(second)) as b:
        assert a.tobytes() == b.tobytes()


def test_another_accounts_file_a_non_image_and_a_data_source_never_ask(
    client: TestClient, user_client_factory: Callable[..., UserClient]
) -> None:
    workspace = connect(client)
    other = user_client_factory()
    theirs = _upload(other.client, "/private/secret.png", _png(50, 50))
    note = _upload(client, "/notes/list.txt", b"milk, eggs", "text/plain")
    body = _turn(
        client,
        [
            tool_call_result(
                "gmail_send", _send(f'<img src="archive:file/{theirs}">'), call_id="a"
            ),
            tool_call_result("gmail_send", _send(f'<img src="archive:file/{note}">'), call_id="b"),
            tool_call_result(
                "gmail_send", _send('<img src="data:image/png;base64,AA">'), call_id="c"
            ),
            text_result("Could not send."),
        ],
    )
    assert body["pending_approvals"] == []
    first, second, third = _results_of(body)
    for result in (first, second, third):
        assert result["data"]["error_code"] == "mail_image_invalid"
    assert "not in the person's File Library" in str(first["model"][0]["content"])
    assert "only image files" in str(second["model"][0]["content"])
    assert "archive:avatar for your portrait" in str(third["model"][0]["content"])
    assert "gmail_send" not in workspace.names()


def test_each_librarian_embeds_her_own_portrait_and_the_plain_assistant_the_default(
    client: TestClient,
) -> None:
    workspace = connect(client)
    expected = {
        "quill": compress_avatar((PUBLIC / "companions/quill/portrait.avif").read_bytes()).data,
        "atlas": compress_avatar((PUBLIC / "companions/atlas/portrait.avif").read_bytes()).data,
        "default": compress_avatar((PUBLIC / "icon-512.png").read_bytes()).data,
    }
    assert len(set(expected.values())) == 3
    for preset in ("quill", "atlas"):
        assert client.patch(PREFERENCE, json={"selected": f"preset:{preset}"}).status_code == 200
        assert _draft_avatar(client, workspace) == expected[preset]
    assert client.patch(PREFERENCE, json={"enabled": False}).status_code == 200
    assert _draft_avatar(client, workspace) == expected["default"]


def test_an_opted_in_schedule_sends_images_without_a_card(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    del bus
    workspace = connect(client)
    photo = _upload(client, "/photos/garden.png", _png(800, 600))
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [
            tool_call_result(
                "gmail_send", _send(f'<img src="archive:file/{photo}">'), call_id="g1"
            ),
            text_result("Done."),
        ],
        auto_approve=["gmail_send"],
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "completed"
    [result] = [
        entry
        for entry in _results(_entries(client, outcome.conversation_id))
        if entry["data"]["tool"] == "gmail_send"
    ]
    assert result["data"]["status"] == "ok" and result["data"]["auto_approved"] == "schedule"
    assert result["data"]["inline_image_count"] == 1
    _, sent = workspace.calls[-1]
    _, images = _images_of(_parse(sent["raw"]))
    assert len(images) == 1 and images[0].get_content_type() == "image/jpeg"


@pytest.fixture
def bus(client: TestClient) -> InMemoryRunEventBus:
    live = InMemoryRunEventBus()
    client.app.state.agent_run_bus = live  # type: ignore[attr-defined]
    return live


def test_the_default_avatar_asset_exists() -> None:
    assert Path(PUBLIC / "icon-512.png").is_file()


# -- the person's own avatar (archive-tools-v49) ---------------------------------------


def test_the_user_avatar_placeholder_is_listed_and_does_not_count_toward_the_cap() -> None:
    body = '<img src="archive:user-avatar"><img src="archive:avatar">'
    assert find_placeholders(body, html=True) == [ImageRef("user_avatar"), ImageRef("avatar")]
    full = "".join(f'<img src="archive:file/{n}">' for n in range(1, MAX_INLINE_IMAGES + 1))
    assert len(find_placeholders(full + '<img src="archive:user-avatar">', html=True)) == 11
    with pytest.raises(MailImageError, match="html to true"):
        find_placeholders("Hi archive:user-avatar", html=False)


def test_a_missing_avatar_becomes_the_escaped_name() -> None:
    assert name_fallback("<script>&\"x'") == (
        '<span style="font-weight:600">&lt;script&gt;&amp;&quot;x&#x27;</span>'
    )
    body = (
        '<p>Hi</p><img alt="a > b" src="archive:user-avatar"><IMG src=archive:user-avatar />'
        '<img src="archive:file/3">'
    )
    replaced = replace_image_elements(body, "archive:user-avatar", "[N]")
    assert replaced == '<p>Hi</p>[N][N]<img src="archive:file/3">'


def _set_display_name(owner_engine: Engine, user_id: int, name: str) -> None:
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE app_user SET display_name = :name WHERE id = :id"),
            {"name": name, "id": user_id},
        )


def test_without_a_profile_picture_the_persons_name_is_sent_as_text(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    workspace = connect(client)
    name = 'Ann <script>alert(1)</script> & "Bo"'
    _set_display_name(owner_engine, root_account.user_id, name)
    body = _turn(
        client,
        [
            tool_call_result(
                "gmail_send",
                _send('<p>Regards,</p><img src="archive:user-avatar" alt="me">'),
                call_id="u1",
            ),
            text_result("Sent."),
        ],
    )
    approval = body["pending_approvals"][0]
    (card,) = approval["preview"]["inline_images"]
    assert card == {
        "kind": "user_avatar",
        "user_id": root_account.user_id,
        "placeholder": "archive:user-avatar",
        "fallback": "name",
        "name": name,
    }
    assert approval["preview"].get("inline_bytes", 0) == 0
    assert resolve(client, approval, "approve")["run"]["status"] == "completed"
    _, sent = workspace.calls[-1]
    message = _parse(sent["raw"])
    # No picture is attached: an ordinary alternative of text and HTML.
    assert message.get_content_type() == "multipart/alternative"
    plain, rich = list(message.iter_parts())
    html = str(rich.get_content())
    assert rich.get_content_type() == "text/html"
    assert "<script>" not in html and "archive:" not in html and "<img" not in html
    assert (
        '<span style="font-weight:600">Ann &lt;script&gt;alert(1)&lt;/script&gt; '
        "&amp; &quot;Bo&quot;</span>"
    ) in html
    assert "Ann" in str(plain.get_content()) and "Bo" in str(plain.get_content())


def test_the_persons_profile_picture_is_embedded_small(
    client: TestClient, root_account: UserClient
) -> None:
    workspace = connect(client)
    uploaded = client.put(AVATAR_UPLOAD, files={"file": ("me.png", _png(600, 600), "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    version = uploaded.json()["avatar_version"]
    stored = client.get(f"/api/v1/users/{root_account.user_id}/avatar")
    assert stored.status_code == 200
    body = _turn(
        client,
        [
            tool_call_result(
                "gmail_draft", _send('<p>Hi</p><img src="archive:user-avatar">'), call_id="u2"
            ),
            text_result("Drafted."),
        ],
    )
    (result,) = _results_of(body)
    assert result["data"]["status"] == "ok", result["data"]
    _, saved = workspace.calls[-1]
    html, (image,) = _images_of(_parse(saved["raw"]))
    assert f'src="cid:{str(image["Content-ID"]).strip("<>")}"' in html
    assert image.get_content() == compress_avatar(stored.content).data
    assert max(Image.open(BytesIO(image.get_content())).size) <= AVATAR_EDGE
    # The card names the account and the cache version, never the bytes.
    send = _turn(
        client,
        [
            tool_call_result("gmail_send", _send('<img src="archive:user-avatar">'), call_id="u3"),
            text_result("Sent."),
        ],
    )
    (card,) = send["pending_approvals"][0]["preview"]["inline_images"]
    assert card["kind"] == "user_avatar" and "fallback" not in card
    assert card["user_id"] == root_account.user_id and card["version"] == version
    assert card["size_bytes"] == len(image.get_content())


S, F, E = LIGHT_COLOR_SCHEME, LIGHT_FRAME_START, LIGHT_FRAME_END


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            '<html lang="en"><HEAD><title>t</title></HEAD><body>x</body></html>',
            f'<html lang="en"><HEAD>{S}<title>t</title></HEAD><body>{F}x{E}</body></html>',
        ),
        (
            "<!DOCTYPE html><html><BODY class='m'>x</BODY></html>",
            f"<!DOCTYPE html><html><head>{S}</head><BODY class='m'>{F}x{E}</BODY></html>",
        ),
        ("<p>x</p>", f"{F}{S}<p>x</p>{E}"),
        ("<header>x</header>", f"{F}{S}<header>x</header>{E}"),
        (
            '<head><meta name="color-scheme" content="light dark"></head>'
            '<body style="background-color:#111">x</body>',
            '<head><meta name="color-scheme" content="light dark"></head>'
            '<body style="background-color:#111">x</body>',
        ),
        ('<body bgcolor="#f5f2ec">x', f'{S}<body bgcolor="#f5f2ec">x'),
        ("<body>x", f"{S}<body>{F}x{E}"),
    ],
)
def test_an_html_mail_is_kept_light(body: str, expected: str) -> None:
    # The Gmail app ignores color-scheme and turns a mail with no background
    # dark, inverting a mostly white portrait with it.
    assert light_color_scheme(body) == expected


def test_a_later_copy_differs_in_bytes_but_not_in_pixels() -> None:
    jpeg = compress_image(_png(300, 200))
    png = compress_image(_png(300, 200, mode="RGBA", alpha=120))
    for picture in (jpeg, png):
        assert distinct_copy(picture.data, picture.mime_type, 0) == picture.data
        copies = [distinct_copy(picture.data, picture.mime_type, n) for n in (1, 2)]
        assert len({picture.data, *copies}) == 3
        with Image.open(BytesIO(picture.data)) as original:
            for copy in copies:
                with Image.open(BytesIO(copy)) as decoded:
                    decoded.load()
                    assert decoded.tobytes() == original.tobytes()
    assert attachment_name("a/Vellum", ".jpg", 2) == "Vellum-3.jpg"
