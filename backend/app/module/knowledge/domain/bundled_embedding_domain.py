"""The embedding row seeded for the bundled local model service.

Models are chosen only on provider rows, never from the environment. So that a
fresh Compose install can search at once, startup adds one active row for the
``embedding`` service that ``docker-compose.yml`` runs by default. The model
name and dimension are the ones that service serves (and that the Compose file
used to pass as ``APSOR_EMBEDDING_MODEL`` / ``APSOR_EMBEDDING_DIMENSION``), so a
deployment that embedded with them keeps its vectors: the active space is
``(model, dimension)`` and stays the same.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class BundledEmbedding:
    """The values of the seeded embedding row."""

    provider: str
    label: str
    base_url: str
    model: str
    dimension: int


BUNDLED_EMBEDDING = BundledEmbedding(
    provider="openai-compatible",
    label="Bundled local model",
    base_url="http://embedding:8000/v1",
    model="blink-multilingual-64M",
    dimension=256,
)

# A fixed 64-bit key for pg_advisory_xact_lock: the API and the worker may both
# start at once, and only one of them may add the row.
EMBEDDING_SEED_LOCK_KEY = 0x41505352_454D4244  # "APSR" "EMBD"

__all__ = ["BUNDLED_EMBEDDING", "EMBEDDING_SEED_LOCK_KEY", "BundledEmbedding"]
