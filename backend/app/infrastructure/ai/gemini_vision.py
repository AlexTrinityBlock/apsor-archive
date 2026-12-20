"""Gemini vision extraction for images and scanned PDF pages.

This extractor mirrors ``AnthropicVisionExtractor``: it receives the rendered
system prompt from ``FileService`` and returns the same ``VisionDocument``
shape. The image bytes travel as one ``image`` content item of the
interaction's ``user_input`` step next to the short extraction instruction,
in JSON mode (``response_mime_type``), and the
answer is read by the shared ``vision_document_from_json``.

The output caps are the same as the other vision paths: 4,096 tokens for one
image and 2,400 for a scanned document page. Gemini counts thinking against
them; the endpoint's own effort applies, as on the Anthropic path.
"""

import json
from typing import Literal

from app.infrastructure.ai.gemini_client import GeminiClient
from app.infrastructure.ai.vision_extractor import (
    VISION_DOCUMENT_MAX_TOKENS,
    VISION_DOCUMENT_USER_PROMPT,
    VISION_IMAGE_MAX_TOKENS,
    VISION_IMAGE_USER_PROMPT,
    vision_document_from_json,
)
from app.module.knowledge.exception.domain_error import (
    AiProviderError,
    VisionExtractionError,
)
from app.module.knowledge.protocol.vision_extractor_protocol import VisionDocument


class GeminiVisionExtractor:
    """Use a Gemini model for OCR and page metadata."""

    configured = True

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float,
        reasoning_effort: str | None = None,
    ) -> None:
        self._client = GeminiClient(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout_seconds=timeout_seconds,
            max_tokens=VISION_IMAGE_MAX_TOKENS,
            reasoning_effort=reasoning_effort,
        )
        self.model_name = model

    async def extract(
        self,
        data: bytes,
        mime_type: str,
        *,
        system_prompt: str,
        mode: Literal["image", "document"] = "image",
    ) -> VisionDocument:
        try:
            analysis = await self._client.complete_image_json(
                system_prompt,
                VISION_DOCUMENT_USER_PROMPT if mode == "document" else VISION_IMAGE_USER_PROMPT,
                data=data,
                mime_type=mime_type,
                max_tokens=(
                    VISION_DOCUMENT_MAX_TOKENS if mode == "document" else VISION_IMAGE_MAX_TOKENS
                ),
            )
            parsed = json.loads(analysis.text)
        except AiProviderError as exc:
            raise VisionExtractionError(str(exc)) from exc
        except json.JSONDecodeError as exc:
            raise VisionExtractionError("malformed vision response") from exc
        if not isinstance(parsed, dict):
            raise VisionExtractionError("vision response is not a JSON object")
        return vision_document_from_json(parsed, analysis.usage)


__all__ = ["GeminiVisionExtractor"]
