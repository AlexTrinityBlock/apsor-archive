"""OpenAI-compatible embedding provider.

The request goes through the official SDK's ``embeddings.create``
(https://github.com/openai/openai-python), built by
``app.infrastructure.ai.openai_sdk``.
"""

import math

import openai
from openai.types import CreateEmbeddingResponse, Embedding

from app.infrastructure.ai.openai_sdk import OMIT_SDK_HEADERS, async_openai
from app.module.knowledge.exception.domain_error import EmbeddingProviderError

# pgvector ``vector`` limits: float32 values and at most 16000 dimensions.
_FLOAT32_MAX = 3.4028234663852886e38
_VECTOR_MAX_DIMENSION = 16000


class OpenAICompatibleEmbedder:
    """Call a hosted ``/embeddings`` endpoint and normalize its vectors."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        dimension: int,
        timeout_seconds: float,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model
        self.dimension = dimension
        self.timeout_seconds = timeout_seconds

    async def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            async with async_openai(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout_seconds=self.timeout_seconds,
            ) as client:
                # ``encoding_format="float"``: without it the SDK asks for
                # base64 and decodes the vectors itself; float lists are what
                # this adapter always requested and validates below. No
                # ``dimensions`` is sent, as before: the model's own size is used.
                response = await client.embeddings.create(
                    model=self.model_name,
                    input=texts,
                    encoding_format="float",
                    extra_headers=OMIT_SDK_HEADERS,
                )
        except openai.APIStatusError as exc:
            # Preserve the upstream status so the caller can distinguish an
            # authentication failure from a transient transport problem. The
            # response body is not repeated (it was never part of the message).
            raise EmbeddingProviderError(
                f"HTTP {exc.status_code}",
                status_code=exc.status_code,
            ) from exc
        except openai.APIConnectionError as exc:
            raise EmbeddingProviderError(str(exc.__cause__ or exc)) from exc
        except ValueError as exc:
            # A JSON content type whose body is not JSON.
            raise EmbeddingProviderError("The embedding response is not JSON.") from exc

        data = response.data if isinstance(response, CreateEmbeddingResponse) else None
        if not isinstance(data, list) or not data:
            raise EmbeddingProviderError("The embedding response has no data.")
        vectors: list[list[float]] = []
        for item in data:
            embedding = item.embedding if isinstance(item, Embedding) else None
            if not isinstance(embedding, list):
                raise EmbeddingProviderError("An embedding item has no vector.")
            try:
                vector = [float(value) for value in embedding]
            except (TypeError, ValueError) as exc:
                raise EmbeddingProviderError("An embedding is not a numeric vector.") from exc
            if not vector or len(vector) > _VECTOR_MAX_DIMENSION:
                raise EmbeddingProviderError("An embedding has an unsupported dimension.")
            if not all(math.isfinite(value) and abs(value) <= _FLOAT32_MAX for value in vector):
                raise EmbeddingProviderError("An embedding is not a finite float32 vector.")
            vectors.append(vector)
        return vectors


class DisabledEmbedder:
    """A no-op embedder used when vector recall is disabled."""

    dimension = 0
    model_name = "none"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise EmbeddingProviderError("Embeddings are disabled.")
