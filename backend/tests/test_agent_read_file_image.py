"""read_file on images and grep: multimodal recall, provider shapes, capability, replay.

Every provider is an injected fake. The pure tests cover argument parsing,
rendition limits, the Anthropic tool_result block, the OpenAI-compatible
follow-up user message, capability detection, and image token accounting. The
integration tests run real turns against the disposable database to prove the
append-only replay, non-vision degradation, and owner-only access.
"""

import asyncio
import base64
import io
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from app.infrastructure.ai.anthropic_client import _translate_request
from app.infrastructure.ai.deepseek_client import (
    TOOL_IMAGES_INTRO,
    openai_tool_image_messages,
)
from app.infrastructure.ai.model_catalog import model_supports_vision
from app.module.agent.domain.agent_domain import (
    KIND_TOOL_RESULT,
    ProviderContext,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import estimate_provider_context_tokens
from app.module.agent.domain.image_tokens_domain import (
    UNKNOWN_IMAGE_TOKENS,
    data_url_image_size,
    data_url_image_tokens,
    estimate_image_tokens,
)
from app.module.agent.domain.tool_args import ReadFileArgs
from app.module.agent.domain.tool_catalog import TOOLS_VERSION, tool_definitions
from app.module.agent.domain.tool_image_domain import (
    IMAGE_THUMBNAIL_MAX_EDGE,
    READ_IMAGE_MAX_EDGE,
    RENDITIONS,
    TOOL_IMAGE_NO_VISION_TEXT,
    TOOL_IMAGE_UNAVAILABLE_TEXT,
    RenditionSpec,
    ToolImageRef,
    apply_tool_images,
    image_data_url,
)
from app.module.agent.service.agent_service import _fit_provider_context
from app.module.agent.service.tool_image_service import (
    SHARED_TOOL_IMAGE_CACHE,
    render_tool_image,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument
from tests.conftest import UserClient
from tests.helpers import create_memory, create_text
from tests.test_agent_model_routing import (
    FakeProviderProbe,
    RecordingBuilder,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _image_bytes(
    width: int,
    height: int,
    *,
    image_format: str = "PNG",
    mode: str = "RGB",
    noise: bool = False,
) -> bytes:
    if noise:
        image = Image.effect_noise((width, height), 90).convert(mode)
    else:
        image = Image.linear_gradient("L").resize((width, height)).convert(mode)
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return buffer.getvalue()


def _decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


class _FakeVisionExtractor:
    """Offline vision stand-in so an image upload indexes searchable text."""

    configured = True
    model_name = "fake-vision"

    async def extract(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        mode: Literal["image", "document"] = "image",
    ) -> VisionDocument:
        del data, mime_type, system_prompt, mode
        return VisionDocument(
            text="A red lighthouse on a rocky shore.",
            caption="Lighthouse",
            ocr_text="NORTH POINT",
            title="Lighthouse",
            summary="A photo of a lighthouse.",
            document_type="photo",
            tags=["photo", "lighthouse"],
            language="en",
            description="A red lighthouse on a rocky shore at dusk.",
            tables=[],
        )


def _upload_image(client: TestClient, path: str, data: bytes) -> dict[str, Any]:
    client.app.state.vision_extractor = _FakeVisionExtractor()
    response = client.post(
        "/api/v1/files",
        data={"path": path},
        files={"file": (path.rsplit("/", 1)[-1], data, "image/png")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _conversation(client: TestClient) -> int:
    response = client.post("/api/v1/agent/conversations", json={"title": "Images"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _send(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _tool_message(messages: list[dict[str, Any]], call_id: str) -> dict[str, Any]:
    return next(
        message
        for message in messages
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id
    )


def _tool_entry(body: dict[str, Any]) -> dict[str, Any]:
    return next(entry for entry in body["entries"] if entry["kind"] == KIND_TOOL_RESULT)


def _view_turn(
    client: TestClient,
    conversation_id: int,
    arguments: dict[str, Any],
    *,
    answer: str = "I looked at it.",
) -> tuple[FakeChatGenerator, dict[str, Any]]:
    fake = FakeChatGenerator(
        [tool_call_result("read_file", arguments, call_id="call_img"), text_result(answer)]
    )
    client.app.state.agent_chat_generator = fake
    return fake, _send(client, conversation_id, "Look at the lighthouse photo.")


@pytest.fixture(autouse=True)
def _fresh_rendition_cache() -> None:
    SHARED_TOOL_IMAGE_CACHE.clear()


# ---------------------------------------------------------------------------
# Tool arguments and catalog
# ---------------------------------------------------------------------------


def test_read_file_new_arguments_validate() -> None:
    parsed = ReadFileArgs.model_validate({"file_id": 3})
    assert parsed.read_image is False
    assert parsed.grep is None
    assert ReadFileArgs.model_validate({"file_id": 3, "read_image": True}).read_image
    assert ReadFileArgs.model_validate({"file_id": 3, "grep": "50% off"}).grep == "50% off"
    for bad in (
        {"file_id": 3, "grep": "a"},
        {"file_id": 3, "grep": "  x  "},
        {"file_id": 3, "grep": "x" * 201},
        {"file_id": 3, "view": "image"},
        {"file_id": 3, "read_image": "maybe"},
    ):
        with pytest.raises(ValidationError):
            ReadFileArgs.model_validate(bad)


def test_read_file_schema_is_extended_only_in_the_new_tools_version() -> None:
    assert TOOLS_VERSION == "archive-tools-v32"
    names = [item["function"]["name"] for item in tool_definitions()]
    assert "view_image" not in names
    function = next(
        item["function"] for item in tool_definitions() if item["function"]["name"] == "read_file"
    )
    properties = function["parameters"]["properties"]
    assert properties["read_image"]["default"] is False
    assert '"maxLength": 200' in json.dumps(properties["grep"])
    assert function["parameters"]["required"] == ["file_id"]
    description = function["description"]
    assert "grep" in description
    assert "read_image=true" in description
    assert "cannot see images" in description


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def test_full_rendition_is_resized_capped_and_deterministic() -> None:
    source = _image_bytes(4000, 3000)
    first = render_tool_image(source, RENDITIONS["full"])
    second = render_tool_image(source, RENDITIONS["full"])
    assert first == second
    assert first.mime_type == "image/jpeg"
    assert max(first.width, first.height) == READ_IMAGE_MAX_EDGE
    assert len(first.data) <= RENDITIONS["full"].max_bytes
    decoded = _decode(first.data)
    assert decoded.format == "JPEG"
    assert decoded.size == (first.width, first.height)


def test_thumbnail_rendition_is_small_and_flattens_transparency() -> None:
    source = _image_bytes(900, 600, mode="RGBA")
    rendered = render_tool_image(source, RENDITIONS["thumbnail"])
    assert max(rendered.width, rendered.height) <= IMAGE_THUMBNAIL_MAX_EDGE
    assert len(rendered.data) <= RENDITIONS["thumbnail"].max_bytes
    assert _decode(rendered.data).mode == "RGB"


def test_byte_cap_steps_quality_then_size_down() -> None:
    source = _image_bytes(1200, 1200, noise=True)
    spec = RenditionSpec(max_edge=1200, max_bytes=40_000)
    rendered = render_tool_image(source, spec)
    assert len(rendered.data) <= spec.max_bytes
    assert max(rendered.width, rendered.height) < 1200


def test_small_images_are_not_upscaled() -> None:
    rendered = render_tool_image(_image_bytes(120, 80), RENDITIONS["full"])
    assert (rendered.width, rendered.height) == (120, 80)


# ---------------------------------------------------------------------------
# Image token accounting
# ---------------------------------------------------------------------------


def test_image_size_is_read_from_png_jpeg_and_webp_headers() -> None:
    for image_format, mime in (
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("WEBP", "image/webp"),
    ):
        url = image_data_url(mime, _image_bytes(640, 480, image_format=image_format))
        assert data_url_image_size(url) == (640, 480), image_format
    assert data_url_image_size("data:image/png;base64,AAAA") is None
    assert data_url_image_tokens("data:image/png;base64,AAAA") == UNKNOWN_IMAGE_TOKENS


def test_image_tokens_follow_area_not_base64_length() -> None:
    assert estimate_image_tokens(750, 1) == 85  # the floor
    assert estimate_image_tokens(1000, 750) == 1000
    # Larger images are charged as if fitted to the provider's long edge.
    assert estimate_image_tokens(3136, 3136) == estimate_image_tokens(1568, 1568)
    big = image_data_url("image/png", _image_bytes(1568, 1176, noise=True))
    context = ProviderContext(
        system_message={"role": "system", "content": ""},
        tools=[],
        messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": big}}]}],
        source_entry_ids=[],
        cache_prefix_hash="",
    )
    stripped = estimate_provider_context_tokens(context, strip_image_data=True)
    assert stripped < 3_000
    assert stripped >= estimate_image_tokens(1568, 1176)
    assert estimate_provider_context_tokens(context) > 100_000


def test_budget_ladder_drops_tool_images_before_the_user_message() -> None:
    image = image_data_url(
        "image/jpeg", render_tool_image(_image_bytes(1500, 1500), RENDITIONS["full"]).data
    )
    tool_text = '<tool_result name="read_file" call_id="c1"><file id="1"/></tool_result>'
    context = ProviderContext(
        system_message={"role": "system", "content": ""},
        tools=[],
        messages=[
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": [
                    {"type": "text", "text": tool_text},
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            },
            {"role": "user", "content": "what colour is it?"},
        ],
        source_entry_ids=[],
        cache_prefix_hash="",
    )
    fitted, stats = _fit_provider_context(context, budget_tokens=500, chars_per_token=2.3)
    assert stats.truncated_attachments == 1
    assert stats.truncated_user_chars == 0
    tool = fitted.messages[2]["content"]
    assert tool[0]["text"] == tool_text
    assert tool[1] == {"type": "text", "text": "[image omitted: context budget]"}
    assert fitted.messages[3]["content"] == "what colour is it?"


# ---------------------------------------------------------------------------
# Capability detection
# ---------------------------------------------------------------------------


def test_model_supports_vision_uses_override_then_catalog_then_provider() -> None:
    assert model_supports_vision("anthropic", "claude-haiku-5-5")
    assert model_supports_vision("anthropic", "claude-unknown-model")
    assert not model_supports_vision("deepseek", "deepseek-chat")
    assert not model_supports_vision("openai-compatible", "gpt-unknown")
    assert model_supports_vision("openai-compatible", "gpt-unknown", True)
    assert not model_supports_vision("anthropic", "claude-haiku-5-5", False)
    assert model_supports_vision("deepseek", "deepseek-flash")
    assert not model_supports_vision("none", "claude-haiku-5-5", True)
    assert not model_supports_vision("anthropic", "")


# ---------------------------------------------------------------------------
# Provider message shapes
# ---------------------------------------------------------------------------

_PIXEL = image_data_url(
    "image/jpeg", render_tool_image(_image_bytes(8, 8), RENDITIONS["thumbnail"]).data
)


def _image_tool_messages() -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": "frozen"},
        {"role": "user", "content": "show me"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_a",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"file_id":1}'},
                },
                {
                    "id": "call_b",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"file_id":2}'},
                },
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_a",
            "content": [
                {"type": "text", "text": "<tool_result>a</tool_result>"},
                {"type": "image_url", "image_url": {"url": _PIXEL}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_b", "content": "<tool_result>b</tool_result>"},
        {"role": "assistant", "content": "It is red."},
        {"role": "user", "content": "thanks"},
    ]


def test_anthropic_tool_result_carries_the_image_block() -> None:
    _system, messages, _tools = _translate_request(_image_tool_messages(), [])
    results = next(
        message
        for message in messages
        if message["role"] == "user"
        and any(block.get("type") == "tool_result" for block in message["content"])
    )
    first = results["content"][0]
    assert first["type"] == "tool_result"
    assert first["tool_use_id"] == "call_a"
    assert first["content"][0] == {"type": "text", "text": "<tool_result>a</tool_result>"}
    image = first["content"][1]
    assert image["type"] == "image"
    assert image["source"]["type"] == "base64"
    assert image["source"]["media_type"] == "image/jpeg"
    assert image["source"]["data"] == _PIXEL.split(",", 1)[1]
    assert results["content"][1] == {
        "type": "tool_result",
        "tool_use_id": "call_b",
        "content": "<tool_result>b</tool_result>",
    }


def test_openai_compatible_moves_images_into_one_following_user_message() -> None:
    original = _image_tool_messages()
    snapshot = json.dumps(original)
    rewritten = openai_tool_image_messages(original)
    assert json.dumps(original) == snapshot  # input not mutated
    assert [message["role"] for message in rewritten] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "user",
        "assistant",
        "user",
    ]
    assert rewritten[3] == {
        "role": "tool",
        "tool_call_id": "call_a",
        "content": "<tool_result>a</tool_result>",
    }
    assert rewritten[4] is original[4]
    assert rewritten[5] == {
        "role": "user",
        "content": [
            {"type": "text", "text": TOOL_IMAGES_INTRO},
            {"type": "text", "text": '<tool_image call_id="call_a" />'},
            {"type": "image_url", "image_url": {"url": _PIXEL}},
        ],
    }
    # Pure and deterministic: the same transcript always gives the same request.
    assert json.dumps(openai_tool_image_messages(_image_tool_messages())) == json.dumps(rewritten)


def test_openai_compatible_leaves_text_only_requests_untouched() -> None:
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "tool_call_id": "x", "content": "<tool_result/>"},
    ]
    assert openai_tool_image_messages(messages) is messages
    noted = [
        {
            "role": "tool",
            "tool_call_id": "x",
            "content": [
                {"type": "text", "text": "<tool_result/>"},
                {"type": "text", "text": TOOL_IMAGE_NO_VISION_TEXT},
            ],
        }
    ]
    assert openai_tool_image_messages(noted) == [
        {
            "role": "tool",
            "tool_call_id": "x",
            "content": f"<tool_result/>\n\n{TOOL_IMAGE_NO_VISION_TEXT}",
        }
    ]


def test_apply_tool_images_keeps_the_text_part_and_degrades_without_vision() -> None:
    ref = ToolImageRef(
        file_id=5,
        variant="full",
        source="original",
        source_sha256="a" * 64,
        mime_type="image/jpeg",
        width=8,
        height=8,
        size_bytes=10,
        sha256="b" * 64,
    )
    entry = TranscriptEntry(
        id=11,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "c", "content": "<tool_result/>"},),
        data={"image_ref": ref.to_data()},
    )
    other = replace(entry, id=12, data={})
    seen = apply_tool_images([entry, other], {11: b"jpeg"}, vision_enabled=True)
    assert seen[0].messages[0]["content"] == [
        {"type": "text", "text": "<tool_result/>"},
        {"type": "image_url", "image_url": {"url": image_data_url("image/jpeg", b"jpeg")}},
    ]
    assert seen[1] is other
    blind = apply_tool_images([entry], {11: b"jpeg"}, vision_enabled=False)
    assert blind[0].messages[0]["content"][1] == {"type": "text", "text": TOOL_IMAGE_NO_VISION_TEXT}
    missing = apply_tool_images([entry], {11: None}, vision_enabled=True)
    assert missing[0].messages[0]["content"][1] == {
        "type": "text",
        "text": TOOL_IMAGE_UNAVAILABLE_TEXT,
    }
    assert entry.messages[0]["content"] == "<tool_result/>"
    assert ToolImageRef.from_data(ref.to_data()) == ref
    assert ToolImageRef.from_data({"file_id": "5"}) is None


# ---------------------------------------------------------------------------
# Integration: real turns, fake provider
# ---------------------------------------------------------------------------


def test_read_image_attaches_the_picture_and_replays_it_byte_identically(
    client: TestClient,
) -> None:
    file = _upload_image(client, "/photos/lighthouse.png", _image_bytes(2400, 1600))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    assert body["answer"] == "I looked at it."

    entry = _tool_entry(body)
    assert entry["data"]["status"] == "ok"
    assert entry["data"]["image_attached"] is True
    assert entry["data"]["image_status"] == "attached"
    ref = entry["data"]["image_ref"]
    assert ref["file_id"] == file["id"]
    assert ref["variant"] == "full"
    assert ref["source"] == "original"
    assert max(ref["width"], ref["height"]) == READ_IMAGE_MAX_EDGE
    assert entry["data"]["thumbnail"] == file["thumbnail"]
    # The stored provider message is text only; no bytes in the transcript.
    stored = entry["messages"] if "messages" in entry else entry.get("model")
    assert "base64" not in json.dumps(stored or [])
    assert "base64" not in json.dumps(entry["data"])

    tool = _tool_message(fake.requests[1].messages, "call_img")
    text_part, image_part = tool["content"]
    assert text_part["type"] == "text"
    assert text_part["text"].startswith('<tool_result name="read_file"')
    assert 'status="attached"' in text_part["text"]
    assert "<image_file_text" in text_part["text"]
    assert "NORTH POINT" in text_part["text"] or "lighthouse" in text_part["text"]
    url = image_part["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    data = base64.b64decode(url.split(",", 1)[1])
    assert len(data) == ref["size_bytes"]
    assert _decode(data).size == (ref["width"], ref["height"])

    # A later turn replays the same prefix byte for byte, even after the
    # process-wide cache is gone and the image is rendered again from storage.
    SHARED_TOOL_IMAGE_CACHE.clear()
    follow = FakeChatGenerator.from_texts("Still red.")
    client.app.state.agent_chat_generator = follow
    _send(client, conversation_id, "And the colour?")
    earlier = fake.requests[1].messages[:-1]  # drop the per-request status block
    later = follow.requests[0].messages[: len(earlier)]
    assert json.dumps(later, sort_keys=True) == json.dumps(earlier, sort_keys=True)


def test_default_read_attaches_only_the_stored_thumbnail(client: TestClient) -> None:
    file = _upload_image(client, "/photos/coast.png", _image_bytes(1600, 1200))
    assert file["thumbnail"] is not None
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"]})
    ref = _tool_entry(body)["data"]["image_ref"]
    assert ref["variant"] == "thumbnail"
    assert ref["source"] == "stored_thumbnail"
    tool = _tool_message(fake.requests[1].messages, "call_img")
    url = tool["content"][1]["image_url"]["url"]
    decoded = _decode(base64.b64decode(url.split(",", 1)[1]))
    assert max(decoded.size) <= IMAGE_THUMBNAIL_MAX_EDGE
    assert tool["content"][0]["text"].count("<chunk ") >= 1
    assert 'status="thumbnail_attached"' in tool["content"][0]["text"]


def test_non_vision_model_gets_text_with_a_note(client: TestClient) -> None:
    client.app.state.agent_vision_override = False
    file = _upload_image(client, "/photos/blind.png", _image_bytes(400, 300))
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    data = _tool_entry(body)["data"]
    assert data["image_attached"] is False
    assert data["image_status"] == "no_vision"
    assert "image_ref" not in data
    tool = _tool_message(fake.requests[1].messages, "call_img")
    assert isinstance(tool["content"], str)
    assert "cannot see images" in tool["content"]
    assert 'status="no_vision"' in tool["content"]
    assert all("image_url" not in json.dumps(m) for m in fake.requests[1].messages)


def test_switching_to_a_non_vision_model_replays_a_note_instead_of_the_image(
    client: TestClient,
) -> None:
    file = _upload_image(client, "/photos/switch.png", _image_bytes(300, 300))
    conversation_id = _conversation(client)
    _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    client.app.state.agent_vision_override = False
    follow = FakeChatGenerator.from_texts("Text only now.")
    client.app.state.agent_chat_generator = follow
    _send(client, conversation_id, "Again?")
    tool = _tool_message(follow.requests[0].messages, "call_img")
    assert tool["content"][1] == {"type": "text", "text": TOOL_IMAGE_NO_VISION_TEXT}
    assert "image_url" not in json.dumps(follow.requests[0].messages)


def test_a_deleted_image_replays_as_a_fixed_note(client: TestClient) -> None:
    file = _upload_image(client, "/photos/gone.png", _image_bytes(300, 300))
    conversation_id = _conversation(client)
    _view_turn(client, conversation_id, {"file_id": file["id"], "read_image": True})
    deleted = client.delete(f"/api/v1/files/{file['id']}")
    assert deleted.status_code in (200, 204), deleted.text
    SHARED_TOOL_IMAGE_CACHE.clear()
    follow = FakeChatGenerator.from_texts("It is gone.")
    client.app.state.agent_chat_generator = follow
    _send(client, conversation_id, "Show it again.")
    tool = _tool_message(follow.requests[0].messages, "call_img")
    # Deleting is a soft delete of the current row; whether the bytes still
    # load or not, the turn continues and only the second part may change.
    assert tool["content"][0]["type"] == "text"
    assert tool["content"][1]["type"] in ("image_url", "text")
    if tool["content"][1]["type"] == "text":
        assert tool["content"][1]["text"] == TOOL_IMAGE_UNAVAILABLE_TEXT


def test_read_image_on_a_non_image_file_returns_text_with_a_note(client: TestClient) -> None:
    created = create_text(client, "/notes/plain.md", "Just words.")
    conversation_id = _conversation(client)
    fake, body = _view_turn(client, conversation_id, {"file_id": created["id"], "read_image": True})
    entry = _tool_entry(body)
    assert entry["data"]["status"] == "ok"
    assert entry["data"]["image_status"] == "not_an_image"
    assert "image_ref" not in entry["data"]
    content = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert isinstance(content, str)
    assert "Just words." in content
    assert 'status="not_an_image"' in content


def test_read_file_image_never_reads_another_account_or_a_shared_file(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file = _upload_image(alice.client, "/photos/private.png", _image_bytes(320, 240))
    share = alice.client.post(
        "/api/v1/shares",
        json={"file_id": file["id"], "recipient_user_id": bob.user_id},
    )
    assert share.status_code == 201, share.text

    conversation_id = _conversation(bob.client)
    fake, body = _view_turn(
        bob.client, conversation_id, {"file_id": file["id"], "read_image": True}
    )
    entry = _tool_entry(body)
    assert entry["data"]["status"] == "error"
    assert entry["data"]["error_code"] == "file_record_not_found_error"
    assert "image_ref" not in entry["data"]
    assert "image_url" not in json.dumps(fake.requests[1].messages)


def test_a_replayed_ref_to_another_accounts_file_is_never_loaded(
    user_client_factory: Callable[..., UserClient],
) -> None:
    """Materialization reads through the owner's RLS session, not the ref."""
    from app.module.agent.dependencies import _ToolImageReaderScope
    from app.module.agent.service.tool_image_service import ToolImageService

    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    file = _upload_image(alice.client, "/photos/secret.png", _image_bytes(200, 200))
    ref = ToolImageRef(
        file_id=int(file["id"]),
        variant="full",
        source="original",
        source_sha256="c" * 64,
        mime_type="image/jpeg",
        width=200,
        height=200,
        size_bytes=1,
        sha256="d" * 64,
    )
    entry = TranscriptEntry(
        id=1,
        kind=KIND_TOOL_RESULT,
        messages=({"role": "tool", "tool_call_id": "c", "content": "<tool_result/>"},),
        data={"image_ref": ref.to_data()},
    )

    class _Request:
        def __init__(self, app: Any) -> None:
            self.app = app

    service = ToolImageService(
        user_id=bob.user_id,
        reader_scope=_ToolImageReaderScope(
            _Request(bob.client.app),  # type: ignore[arg-type]
            user_id=bob.user_id,
            role="user",
        ),
    )

    async def run() -> list[TranscriptEntry]:
        return await service.enrich_transcript([entry], vision_enabled=True)

    enriched = bob.client.portal.call(run)
    assert enriched[0].messages[0]["content"][1] == {
        "type": "text",
        "text": TOOL_IMAGE_UNAVAILABLE_TEXT,
    }


class _ChatBuilder(RecordingBuilder):
    """Scripted chat clients; every other capability uses the real builder."""

    def __init__(self, original: Any, generators: dict[str, FakeChatGenerator]) -> None:
        super().__init__(generators)
        self._original = original

    def __getattr__(self, name: str) -> Any:
        return getattr(self._original, name)


def test_endpoint_vision_override_is_saved_and_read_back(
    client: TestClient,
    root_account: UserClient,
) -> None:
    client.app.state.provider_probe = FakeProviderProbe()
    created = client.post(
        "/api/v1/settings/providers/chat",
        json={
            "provider": "openai-compatible",
            "label": "vision-endpoint",
            "model": "my-vision-model",
            "base_url": "https://llm.example.com/v1",
            "api_key": "sk-vision-key-1234",
            "supports_vision": True,
            "activate": True,
        },
    )
    assert created.status_code == 200, created.text
    chat = next(g for g in created.json()["capabilities"] if g["capability"] == "chat")
    row = next(item for item in chat["providers"] if item["label"] == "vision-endpoint")
    assert row["supports_vision"] is True

    rejected = client.post(
        "/api/v1/settings/providers/web_search",
        json={"provider": "tavily", "api_key": "tv-key-12345678", "supports_vision": True},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"] == "invalid_provider_config"

    # The assigned unknown model can see images only because of the override.
    response = client.put(
        f"/api/v1/model-assignments/{root_account.user_id}",
        json={
            "chat_provider_config_id": row["id"],
            "chat_model": "my-vision-model",
            "chat_reasoning_effort": None,
            "aux_provider_config_id": row["id"],
            "aux_model": "my-vision-model",
            "aux_reasoning_effort": None,
            "context_window_tokens": None,
            "compaction_threshold_tokens": None,
        },
    )
    assert response.status_code == 200, response.text
    file = _upload_image(client, "/photos/override.png", _image_bytes(300, 200))
    generator = FakeChatGenerator(
        [
            tool_call_result(
                "read_file", {"file_id": file["id"], "read_image": True}, call_id="call_img"
            ),
            text_result("Seen."),
        ]
    )
    runtime = client.app.state.ai_runtime
    original_builder = runtime.builder
    runtime.builder = _ChatBuilder(original_builder, {"my-vision-model": generator})
    client.app.state.agent_chat_generator = None
    conversation_id = _conversation(client)
    _send(client, conversation_id, "Look.")
    tool = _tool_message(generator.requests[1].messages, "call_img")
    assert tool["content"][1]["type"] == "image_url"

    updated = client.put(
        f"/api/v1/settings/providers/chat/{row['id']}",
        json={
            "provider": "openai-compatible",
            "label": "vision-endpoint",
            "model": "my-vision-model",
            "base_url": "https://llm.example.com/v1",
            "supports_vision": False,
        },
    )
    assert updated.status_code == 200, updated.text
    chat = next(g for g in updated.json()["capabilities"] if g["capability"] == "chat")
    row = next(item for item in chat["providers"] if item["label"] == "vision-endpoint")
    assert row["supports_vision"] is False
    later = FakeChatGenerator.from_texts("Text only.")
    runtime.builder = _ChatBuilder(original_builder, {"my-vision-model": later})
    _send(client, conversation_id, "Again.")
    tool = _tool_message(later.requests[0].messages, "call_img")
    assert tool["content"][1] == {"type": "text", "text": TOOL_IMAGE_NO_VISION_TEXT}


def test_originals_are_spooled_to_a_temp_file_and_removed() -> None:
    """render_new streams the original to disk, renders by path, then deletes it."""
    import hashlib
    from collections.abc import AsyncIterator
    from contextlib import asynccontextmanager

    from app.module.agent.protocol.tool_image_protocol import StoredThumbnail
    from app.module.agent.service.tool_image_service import ToolImageCache, ToolImageService
    from app.shared.spooled_file import SpooledFile, spool_stream

    source = _image_bytes(600, 400)
    paths: list[Any] = []

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(source), 1024):
            yield source[start : start + 1024]

    class _Reader:
        @asynccontextmanager
        async def spool_original(
            self, file_id: int, *, max_bytes: int
        ) -> AsyncIterator[SpooledFile]:
            assert file_id == 9
            assert max_bytes > len(source)
            async with spool_stream(chunks(), suffix=".png", limit=max_bytes) as spooled:
                paths.append(spooled.path)
                yield spooled

        async def read_thumbnail(self, file_id: int) -> StoredThumbnail | None:
            return None

    service = ToolImageService(user_id=1, cache=ToolImageCache())
    ref = asyncio.run(service.render_new(_Reader(), file_id=9, variant="full", source="original"))
    assert (ref.width, ref.height) == (600, 400)
    assert ref.mime_type == "image/jpeg"
    assert ref.source_sha256 == hashlib.sha256(source).hexdigest()
    assert paths and not paths[0].exists()


def test_render_accepts_a_spooled_path(tmp_path: Any) -> None:
    path = tmp_path / "photo.png"
    path.write_bytes(_image_bytes(900, 300))
    assert render_tool_image(path, RENDITIONS["full"]) == render_tool_image(
        path.read_bytes(), RENDITIONS["full"]
    )


# ---------------------------------------------------------------------------
# Version gating: conversations frozen before archive-tools-v26
# ---------------------------------------------------------------------------


def _read_file_outcome(
    file_name: str,
    tools_version: str | None,
    arguments: dict[str, Any] | None = None,
) -> Any:
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.module.agent.service.tool_registry import AgentToolRegistry
    from app.module.knowledge.schema.file_schema import ChunkSchema, FileChunksSchema

    class _Files:
        async def read_chunks(self, file_id: int, *, chunk: int, chunk_range: int) -> Any:
            return FileChunksSchema(
                file_id=file_id,
                raw_file_path=f"/photos/{file_name}",
                file_name=file_name,
                update_time=datetime(2026, 1, 1, tzinfo=UTC),
                total_chunks=1,
                chunk_start=1,
                chunk_end=1,
                chunks=[
                    ChunkSchema(
                        chunk=1,
                        content="A red lighthouse.",
                        char_count=17,
                        token_count=5,
                        is_current=True,
                    )
                ],
            )

        async def get_file(self, file_id: int) -> Any:
            return SimpleNamespace(
                id=file_id,
                thumbnail=None,
                has_original=True,
                ai_summary="A photo.",
                ai_tags=["photo"],
            )

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(file_service=_Files())

    registry = AgentToolRegistry(scope)
    return asyncio.run(
        registry.execute(
            "read_file",
            {"file_id": 4, **(arguments or {})},
            call_id="call-1",
            max_chars=8000,
            tools_version=tools_version,
        )
    )


def test_frozen_conversations_keep_the_text_only_read_file_result() -> None:
    for arguments in ({}, {"read_image": True}):
        frozen = _read_file_outcome("lighthouse.png", "archive-tools-v25", arguments)
        current = _read_file_outcome("lighthouse.png", "archive-tools-v26", arguments)
        assert frozen.status == current.status == "ok"
        assert frozen.content.endswith("</file>")
        assert "image_note" not in frozen.content
        assert "image_status" not in frozen.data
        # The current version starts with the very same window bytes.
        assert current.content.startswith(frozen.content)
        assert 'status="no_vision"' in current.content
    text = _read_file_outcome("notes.md", "archive-tools-v26")
    assert text.content.endswith("</file>")
    assert "image_status" not in text.data


# ---------------------------------------------------------------------------
# grep: literal, case-insensitive substring search inside one file
# ---------------------------------------------------------------------------


def _grep_turn(client: TestClient, file_id: int, grep: str) -> tuple[FakeChatGenerator, Any]:
    fake, body = _view_turn(client, _conversation(client), {"file_id": file_id, "grep": grep})
    return fake, _tool_entry(body)


def test_grep_is_literal_and_case_insensitive(client: TestClient) -> None:
    filler = "lorem ipsum dolor sit amet " * 200
    content = (
        "Opening: the Harbour Light was 100% restored.\n\n"
        + filler
        + "\n\nThe file a_b.txt is here and so is axb.\n\n"
        + filler
        + "\n\nA closing backslash path C:\\temp\\harbour."
    )
    created = create_text(client, "/notes/harbour.md", content)
    file_id = int(created["id"])
    assert int(created["total_chunks"]) >= 3

    fake, entry = _grep_turn(client, file_id, "harbour")
    data = entry["data"]
    assert data["status"] == "ok"
    chunks = [match["chunk"] for match in data["matches"]]
    assert chunks == sorted(chunks)
    assert chunks[0] == 1 and len(chunks) >= 2
    assert data["has_more"] is False
    assert "harbour" in data["matches"][0]["excerpt"].lower()
    text = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert "<file_grep" in text and 'query="harbour"' in text
    assert "[file:id#chunk]" in text

    _, entry = _grep_turn(client, file_id, '"0% re"')
    assert entry["data"]["matches"]
    assert all("0% re" in m["excerpt"] for m in entry["data"]["matches"])
    # % and _ are literal: as wildcards these would match "100% restored" and "axb".
    _, entry = _grep_turn(client, file_id, "0%e")
    assert entry["data"]["matches"] == []
    _, entry = _grep_turn(client, file_id, "ax_")
    assert entry["data"]["matches"] == []
    _, entry = _grep_turn(client, file_id, "a_b")
    assert entry["data"]["matches"]
    assert all("a_b.txt" in m["excerpt"] for m in entry["data"]["matches"])
    _, entry = _grep_turn(client, file_id, "%%")
    assert entry["data"]["matches"] == []
    _, entry = _grep_turn(client, file_id, "C:\\temp")
    assert entry["data"]["matches"]
    _, entry = _grep_turn(client, file_id, "\\t")
    assert entry["data"]["matches"]
    _, entry = _grep_turn(client, file_id, "nowhere-to-be-found")
    assert entry["data"]["matches"] == []


def test_grep_is_bounded_and_says_when_more_chunks_match(client: TestClient) -> None:
    content = "\n\n".join(f"Section {index}: beacon notes. " + "x " * 1900 for index in range(30))
    created = create_text(client, "/notes/many.md", content)
    assert int(created["total_chunks"]) > 20
    fake, entry = _grep_turn(client, int(created["id"]), "BEACON")
    assert len(entry["data"]["matches"]) == 20
    assert entry["data"]["has_more"] is True
    text = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert 'has_more="true"' in text
    assert "More chunks match" in text


def test_grep_validation_errors_are_tool_errors(client: TestClient) -> None:
    created = create_text(client, "/notes/short.md", "Tiny text.")
    for grep in ("a", "y" * 201):
        _, entry = _grep_turn(client, int(created["id"]), grep)
        assert entry["data"]["status"] == "error"
        assert entry["data"]["error_code"] == "invalid_tool_arguments"


def test_grep_never_reads_another_account_or_a_shared_file(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    created = create_text(alice.client, "/notes/secret.md", "The vault code is swordfish.")
    share = alice.client.post(
        "/api/v1/shares",
        json={"file_id": created["id"], "recipient_user_id": bob.user_id},
    )
    assert share.status_code == 201, share.text
    fake, entry = _grep_turn(bob.client, int(created["id"]), "swordfish")
    assert entry["data"]["status"] == "error"
    assert entry["data"]["error_code"] == "file_record_not_found_error"
    tool = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert "vault code" not in tool


# ---------------------------------------------------------------------------
# show_user_file / show_user_memory replace the retired present_resource
# ---------------------------------------------------------------------------


def test_present_resource_is_retired_but_still_runs_for_frozen_conversations() -> None:
    from app.module.agent.domain.tool_catalog import TOOL_SPECS

    names = [item["function"]["name"] for item in tool_definitions()]
    assert "present_resource" not in names
    spec = next(spec for spec in TOOL_SPECS if spec.name == "present_resource")
    assert spec.retired
    read_memory = next(
        item["function"] for item in tool_definitions() if item["function"]["name"] == "read_memory"
    )
    assert read_memory["parameters"]["properties"]["show_user_memory"]["default"] is False
    read_file = next(
        item["function"] for item in tool_definitions() if item["function"]["name"] == "read_file"
    )
    assert sorted(read_file["parameters"]["properties"]) == [
        "chunk",
        "chunk_range",
        "file_id",
        "grep",
        "page",
        "read_image",
        "show_user_file",
    ]


def test_show_user_file_emits_the_viewer_card(client: TestClient) -> None:
    file = _upload_image(client, "/photos/card.png", _image_bytes(320, 240))
    conversation_id = _conversation(client)
    fake, body = _view_turn(
        client, conversation_id, {"file_id": file["id"], "show_user_file": True}
    )
    entry = _tool_entry(body)
    resource = entry["data"]["resource"]
    assert resource["resource_type"] == "file"
    assert resource["resource_id"] == file["id"]
    assert resource["viewer_url"] == f"/viewer/file/{file['id']}?chunk=1"
    assert resource["thumbnail"] == file["thumbnail"]
    tool = _tool_message(fake.requests[1].messages, "call_img")
    text = tool["content"][0]["text"] if isinstance(tool["content"], list) else tool["content"]
    assert '<shown_to_user type="file"' in text
    assert file["thumbnail"]["version"] not in text

    # Without the flag there is no card.
    _, plain = _view_turn(client, _conversation(client), {"file_id": file["id"]})
    assert _tool_entry(plain)["data"].get("resource") is None


def test_show_user_file_card_carries_the_text_it_read(client: TestClient) -> None:
    created = create_text(
        client,
        "/notes/plum.md",
        "# Plum tree\n\nWe planted the plum tree by the gate in March.",
    )
    file_id = int(str(created["id"]))
    fake, body = _view_turn(
        client, _conversation(client), {"file_id": file_id, "show_user_file": True}
    )
    resource = _tool_entry(body)["data"]["resource"]
    assert resource["excerpt"] == "# Plum tree We planted the plum tree by the gate in March."
    # Markdown has a drawn snapshot, so the card can paint a picture too.
    assert resource["thumbnail"] is not None
    tool = _tool_message(fake.requests[1].messages, "call_img")
    text = tool["content"][0]["text"] if isinstance(tool["content"], list) else tool["content"]
    shown = text[text.index("<shown_to_user") :]
    assert "excerpt" not in shown and "plum tree by the gate" not in shown

    # A grep card previews its first matching snippet.
    _, grep_body = _view_turn(
        client,
        _conversation(client),
        {"file_id": file_id, "grep": "gate", "show_user_file": True},
    )
    grep_resource = _tool_entry(grep_body)["data"]["resource"]
    assert "gate" in grep_resource["excerpt"]
    assert grep_resource["chunk"] is None


def test_show_user_memory_emits_the_memory_card(client: TestClient) -> None:
    memory = create_memory(client, "We planted the plum tree.", "2025-03-01T10:00:00+00:00")
    memory_id = int(memory["memory"]["memory_id"] if "memory" in memory else memory["memory_id"])
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "read_memory",
                {"memory_id": memory_id, "show_user_memory": True},
                call_id="call_mem",
            ),
            text_result("Here it is."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    body = _send(client, _conversation(client), "Show me the plum tree memory.")
    resource = _tool_entry(body)["data"]["resource"]
    assert resource["resource_type"] == "memory"
    assert resource["resource_id"] == memory_id
    assert resource["viewer_url"] == f"/viewer/memory/{memory_id}"
    tool = _tool_message(fake.requests[1].messages, "call_mem")
    assert '<shown_to_user type="memory"' in tool["content"]


def test_parse_grep_terms_splits_quotes_dedupes_and_caps() -> None:
    from app.shared.file_grep import GREP_MAX_TERMS, parse_grep_terms

    assert parse_grep_terms('plum "plum tree"  Plum x orchard') == [
        "plum",
        "plum tree",
        "orchard",
    ]
    assert parse_grep_terms('"a"  b') == []
    assert parse_grep_terms('"unclosed phrase') == ['"unclosed', "phrase"]
    many = " ".join(f"term{index}" for index in range(20))
    assert len(parse_grep_terms(many)) == GREP_MAX_TERMS
    assert parse_grep_terms("100% a_b") == ["100%", "a_b"]


def test_grep_terms_are_ored_and_report_which_terms_hit(client: TestClient) -> None:
    filler = "lorem ipsum dolor sit amet " * 200
    content = (
        "The plum tree stood by the gate.\n\n"
        + filler
        + "\n\nAn orchard of apples, no plums here? Plum tree again.\n\n"
        + filler
        + "\n\nOnly 50% of the pears_ripe were picked."
    )
    created = create_text(client, "/notes/orchard.md", content)
    file_id = int(created["id"])

    fake, entry = _grep_turn(client, file_id, 'apples "plum tree" 50%')
    data = entry["data"]
    assert data["terms"] == ["apples", "plum tree", "50%"]
    hit_terms = {match["chunk"]: match["terms"] for match in data["matches"]}
    assert ["plum tree"] in hit_terms.values()
    assert any(set(terms) == {"apples", "plum tree"} for terms in hit_terms.values())
    assert any(terms == ["50%"] for terms in hit_terms.values())
    assert list(hit_terms) == sorted(hit_terms)
    text = _tool_message(fake.requests[1].messages, "call_img")["content"]
    assert "<term>plum tree</term>" in text and "<snippet>" in text

    # A quoted phrase is not split: "tree stood" exists only as a phrase.
    _, phrase = _grep_turn(client, file_id, '"gate tree"')
    assert phrase["data"]["matches"] == []
    # Every term is escaped: as wildcards these would match "pears" / "50% of".
    _, escaped = _grep_turn(client, file_id, "pear_ 5%f")
    assert escaped["data"]["matches"] == []
    _, literal = _grep_turn(client, file_id, "x pears_ripe")
    assert literal["data"]["terms"] == ["pears_ripe"]
    assert len(literal["data"]["matches"]) == 1


def test_prompt_migration_matches_the_code_seed() -> None:
    """The in-place seed update writes exactly the text new databases get."""
    import importlib.util
    from pathlib import Path

    from app.module.agent.domain.system_entry_domain import default_sections
    from app.module.agent.domain.tool_catalog import PROMPT_VERSION
    from tests.test_prompt_tools_v31 import seed_at_v30

    assert PROMPT_VERSION == "archive-agent-v34"
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/versions/b8e4d2a6c9f1_chat_endpoint_supports_vision.py"
    )
    spec = importlib.util.spec_from_file_location("seed_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # archive-agent-v31 rewrote these lines again (a6c2e8f4d1b7); compare with
    # the seed as it stood before that.
    assert default_sections()
    bodies = seed_at_v30()
    for title, old, new in module._REPLACEMENTS:
        assert new in bodies[title]
        assert old not in bodies[title]
    instructions = bodies["Instructions"]
    assert "present_resource" not in instructions
    assert "message_range" in instructions and "chunk_range" in instructions
    assert "do not stop at the first hit" in instructions
