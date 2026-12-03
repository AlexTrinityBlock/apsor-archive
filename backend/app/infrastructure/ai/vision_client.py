"""OpenAI-compatible vision requests used by document extraction."""

import asyncio
import base64
import json
from dataclasses import dataclass
from typing import Any

import httpx

from app.infrastructure.ai.http_deadline import is_success_status, non_stream_deadline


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
    """One HTTP call surface for image OCR and document vision extraction."""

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
        payload = {
            "model": self.model_name,
            "messages": [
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
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                httpx.AsyncClient(timeout=self.timeout_seconds) as client,
            ):
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise VisionProviderError(f"network error: {exc}") from exc
        except TimeoutError as exc:
            raise VisionProviderError("network error: total request deadline exceeded") from exc
        if not is_success_status(response.status_code):
            raise VisionProviderError(f"HTTP {response.status_code}")
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise VisionProviderError("malformed vision response") from exc
        if not isinstance(parsed, dict):
            raise VisionProviderError("vision response is not a JSON object")
        return VisionAnalysis(parsed=parsed, usage=_normalize_usage(body.get("usage")))
