"""Consumer-owned ports of the agent's tool search.

The composition root wires the runtime embedder (the same one archive search
uses) and the account's embedding allowance.
"""

from typing import Protocol


class ToolSearchEmbedderProtocol(Protocol):
    """Turn text batches into vectors; ``dimension`` 0 means no embedder."""

    dimension: int
    model_name: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class ToolSearchEmbeddingQuotaProtocol(Protocol):
    """The account's embedding allowance, counted in characters."""

    async def embedding_allowed(self, characters: int) -> bool: ...

    async def record_embedding(self, characters: int) -> None: ...


__all__ = ["ToolSearchEmbedderProtocol", "ToolSearchEmbeddingQuotaProtocol"]
