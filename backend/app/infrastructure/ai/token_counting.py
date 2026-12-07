"""Official input-token counting helpers shared by the chat adapters.

Two official counters exist for the archive's chat providers:

* Anthropic: the Messages API's token counting endpoint, called through the
  official SDK's ``client.messages.count_tokens(...)`` in ``anthropic_client``
  (https://platform.claude.com/docs/en/build-with-claude/token-counting).
* DeepSeek: the ``tokenizer.json`` DeepSeek publishes with its open model
  weights, loaded with Hugging Face's official ``tokenizers`` library
  (``Tokenizer.from_file``, https://huggingface.co/docs/tokenizers). The file
  is downloaded at image build from a pinned revision and verified by SHA-256
  (see the root ``Dockerfile``); it is never committed and never fetched at
  runtime.

Which file: DeepSeek's API maps ``deepseek-flash`` (and the retired
``deepseek-v4-flash`` name) to DeepSeek-V4.1-Flash-1017 and ``deepseek-v4-pro``
to DeepSeek-V4-Pro-0813 (https://api-docs.deepseek.com/quick_start/pricing).
The image pins ``tokenizer.json`` from
https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017 (MIT). The
DeepSeek-V4-Pro-0813 file has the identical 128,000-entry BPE vocabulary and
merges and differs only in the names of a few reserved special tokens, so one
file counts text identically for every current ``deepseek-*`` model.

A request is rendered to text that approximates how DeepSeek-V4.1's published
encoding frames a conversation (``encoding/README.md`` in the same
repository): the BOS token, then the system prompt as raw text with no turn
token (``<｜System｜>`` is only the thinking-mode prefix, which the API adds
itself and this rendering does not count), then each later message in order
behind ``<｜User｜>`` or ``<｜Assistant｜>``, each assistant turn closed by the
EOS token. A system message later in the conversation is counted the same
way, as raw text. Tool definitions, tool calls, and tool results are
counted as their JSON and text; the provider's own tool framing adds a few
tokens per call that this rendering does not reproduce. The rendering is used
only for counting and never changes what is sent.
"""

import asyncio
import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tokenizers import Tokenizer

# Where the root Dockerfile places the pinned DeepSeek tokenizer. A run outside
# the image has no file there; counting then fails and the caller falls back to
# the character estimate.
DEEPSEEK_TOKENIZER_PATH = Path("/opt/apsor/tokenizers/deepseek-v4/tokenizer.json")

DEEPSEEK_BOS = "<｜begin▁of▁sentence｜>"
DEEPSEEK_EOS = "<｜end▁of▁sentence｜>"
DEEPSEEK_USER = "<｜User｜>"
DEEPSEEK_ASSISTANT = "<｜Assistant｜>"

# Long requests are encoded in pieces that end at a line break, which keeps the
# encoder's peak memory bounded: one 1,000,000-character call peaked at about
# 240 MB of process memory, the same text in pieces at about 90 MB (the loaded
# tokenizer itself is about 60 MB). The pre-tokenizer already splits at line
# breaks, so the pieces add up to the same count (measured equal). Encoding
# runs at roughly 0.5 ms per 1,000 characters, so it runs off the event loop.
_ENCODE_PIECE_CHARS = 64_000

_TOKENIZERS: dict[Path, Tokenizer] = {}
_TOKENIZER_LOCK = threading.Lock()


def is_deepseek_tokenizer_model(model: str) -> bool:
    """Return whether the pinned DeepSeek tokenizer describes ``model``."""
    return model.strip().lower().startswith("deepseek-")


def _tokenizer(path: Path) -> Tokenizer:
    """Load ``path`` once per process; later calls reuse the parsed tokenizer."""
    with _TOKENIZER_LOCK:
        cached = _TOKENIZERS.get(path)
        if cached is None:
            # https://huggingface.co/docs/tokenizers/api/tokenizer#tokenizers.Tokenizer.from_file
            cached = Tokenizer.from_file(str(path))
            _TOKENIZERS[path] = cached
        return cached


def _pieces(text: str) -> list[str]:
    """Split ``text`` after line breaks into pieces of bounded length."""
    if len(text) <= _ENCODE_PIECE_CHARS:
        return [text]
    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = start + _ENCODE_PIECE_CHARS
        if end < len(text):
            cut = text.rfind("\n", start, end)
            if cut > start:
                end = cut + 1
        pieces.append(text[start:end])
        start = end
    return pieces


def _encode_length(path: Path, text: str) -> int:
    tokenizer = _tokenizer(path)
    # ``add_special_tokens=False``: the rendering already carries the BOS and
    # turn markers, which the tokenizer matches as its added special tokens.
    # ``encode_batch`` with one piece returns exactly what ``encode`` returns,
    # but the binding releases the GIL while the Rust encoder runs
    # (``py.allow_threads``); ``encode`` holds it, so a 64,000-character piece
    # stalled the event loop for about 40 ms even from a worker thread
    # (measured: 30-44 ms loop lag with ``encode``, 3-4 ms with this). One
    # piece per call keeps the bounded peak memory described above. The
    # shared ``Tokenizer`` is safe to call from several threads at once: its
    # Rust methods take ``&self`` and never mutate it (``encode_batch`` itself
    # runs pieces in parallel on the same instance), and no padding or
    # truncation is ever set on it here.
    return sum(
        len(tokenizer.encode_batch([piece], add_special_tokens=False)[0].ids)
        for piece in _pieces(text)
    )


async def count_tokenizer_tokens(path: Path, text: str) -> int:
    """Count ``text`` with the tokenizer at ``path`` off the event loop."""
    if not text:
        return 0
    return await asyncio.to_thread(_encode_length, path, text)


def _content_text(content: object) -> str:
    """Return the text parts of a string or content-part list; images are skipped."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    return "\n".join(parts)


def _tool_calls_text(raw_calls: object) -> list[str]:
    if not isinstance(raw_calls, list):
        return []
    rendered: list[str] = []
    for call in raw_calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function")
        source = function if isinstance(function, dict) else call
        name = source.get("name")
        arguments = source.get("arguments")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        rendered.append(f"{name if isinstance(name, str) else ''}{arguments}")
    return rendered


def message_text(message: dict[str, Any]) -> str:
    """Return everything a provider reads from one OpenAI-shaped message."""
    parts: list[str] = []
    text = _content_text(message.get("content"))
    if text:
        parts.append(text)
    parts.extend(_tool_calls_text(message.get("tool_calls")))
    return "\n".join(parts)


def plain_messages_text(messages: Sequence[dict[str, Any]]) -> str:
    """Join the readable content of ``messages`` without any role framing."""
    texts = (message_text(message) for message in messages if isinstance(message, dict))
    return "\n\n".join(text for text in texts if text)


def tools_text(tools: Sequence[dict[str, Any]]) -> str:
    """Serialize tool definitions compactly, as a provider reads their schema."""
    if not tools:
        return ""
    return json.dumps(list(tools), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def deepseek_request_text(
    messages: Sequence[dict[str, Any]],
    tools: Sequence[dict[str, Any]] = (),
    *,
    whole_request: bool,
) -> str:
    """Render messages with DeepSeek-V4.1's turn tokens for counting.

    ``whole_request`` adds the BOS token and the tool definitions, which an
    appended slice of an already-counted request does not repeat.
    """
    out: list[str] = []
    if whole_request:
        out.append(DEEPSEEK_BOS)
        rendered_tools = tools_text(tools)
        if rendered_tools:
            out.append(rendered_tools)
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        text = message_text(message)
        if role == "system":
            # The system prompt follows BOS as raw text, with no turn token.
            out.append(text)
        elif role == "assistant":
            out.append(f"{DEEPSEEK_ASSISTANT}{text}{DEEPSEEK_EOS}")
        else:
            # User turns and tool results both reach the model as user input.
            out.append(f"{DEEPSEEK_USER}{text}")
    return "".join(out)


__all__ = [
    "DEEPSEEK_TOKENIZER_PATH",
    "count_tokenizer_tokens",
    "deepseek_request_text",
    "is_deepseek_tokenizer_model",
    "message_text",
    "plain_messages_text",
    "tools_text",
]
