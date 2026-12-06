"""OpenAI-compatible vision requests used by document extraction.

The request goes through the official SDK's ``chat.completions.create``
(https://github.com/openai/openai-python), built by ``openai_sdk``.
"""

import asyncio
import base64
import json
from dataclasses import dataclass
from typing import Any

import openai
from openai.types.chat import ChatCompletion

from app.infrastructure.ai.http_deadline import non_stream_deadline
from app.infrastructure.ai.openai_sdk import OMIT_SDK_HEADERS, async_openai


class VisionProviderError(Exception):
    """Raised by the low-level vision client; callers translate it."""


@dataclass(frozen=True)
class VisionAnalysis:
    """One parsed vision response plus its provider usage counters."""

    parsed: dict[str, Any]
    usage: dict[str, int]


def _normalize_usage(raw: object) -> dict[str, int]:
    """Keep numeric provider counters; ignore anything else."""
    if not isinstance(raw, dict):
        return {}
    usage: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        usage[str(key)] = max(0, int(value))
    return usage


class DeepSeekVisionClient:
    """One SDK call surface for image OCR and document vision extraction."""

    configured = True

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds

    async def analyze(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 700,
    ) -> VisionAnalysis:
        encoded = base64.b64encode(data).decode("ascii")
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                async_openai(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    timeout_seconds=self.timeout_seconds,
                ) as client,
            ):
                completion = await client.chat.completions.create(
                    model=self.model_name,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": user_prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                                },
                            ],
                        },
                    ],
                    response_format={"type": "json_object"},
                    max_tokens=max_tokens,
                    stream=False,
                    # DeepSeek's thinking switch is not an OpenAI parameter; its
                    # documentation sends it through ``extra_body``
                    # (https://api-docs.deepseek.com/guides/thinking_mode).
                    extra_body={"thinking": {"type": "disabled"}},
                    extra_headers=OMIT_SDK_HEADERS,
                )
        except openai.APIStatusError as exc:
            raise VisionProviderError(f"HTTP {exc.status_code}") from exc
        except openai.APIConnectionError as exc:
            cause = exc.__cause__ or exc
            raise VisionProviderError(f"network error: {cause}") from exc
        except TimeoutError as exc:
            raise VisionProviderError("network error: total request deadline exceeded") from exc
        except ValueError as exc:
            # A JSON content type whose body is not JSON.
            raise VisionProviderError("malformed vision response") from exc
        try:
            if not isinstance(completion, ChatCompletion):
                raise TypeError("not a chat completion")
            content = completion.choices[0].message.content
            parsed = json.loads(content or "")
        except (AttributeError, IndexError, TypeError, ValueError) as exc:
            raise VisionProviderError("malformed vision response") from exc
        if not isinstance(parsed, dict):
            raise VisionProviderError("vision response is not a JSON object")
        usage = (
            completion.usage.to_dict(warnings=False)
            if isinstance(completion.usage, openai.BaseModel)
            else None
        )
        return VisionAnalysis(parsed=parsed, usage=_normalize_usage(usage))
