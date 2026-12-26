"""Add the bundled local embedding row when nothing else embeds.

Models are chosen only on provider rows. A fresh Compose install has no row, so
startup (the API and the worker alike) seeds one active row for the bundled
``embedding`` service; root changes or replaces it in Settings like any other.

The rule is "no active embedding row, and no row of any state already points at
the bundled service":

* a fresh install, or one that embedded with the old environment default and
  only keeps inactive rows, gets the bundled row and keeps its vectors (the
  seeded model and dimension are the old Compose defaults);
* an install with an active row keeps it untouched;
* a person who deactivated the bundled row to turn embeddings off is not
  overruled at the next start.

The check and the insert run under one transaction-level advisory lock, so two
processes starting together add at most one row.
"""

import logging
from typing import Any, cast

from app.module.knowledge.domain.bundled_embedding_domain import (
    BUNDLED_EMBEDDING,
    EMBEDDING_SEED_LOCK_KEY,
    BundledEmbedding,
)
from app.module.knowledge.domain.provider_config_domain import EMBEDDING_TABLE_SPEC
from app.module.knowledge.protocol.provider_config_repository_protocol import (
    ProviderConfigRepositoryProtocol,
)

logger = logging.getLogger(__name__)


class EmbeddingSeedService:
    """Seed the bundled embedding row once, in a root system session."""

    def __init__(
        self,
        repository: ProviderConfigRepositoryProtocol,
        *,
        seed: BundledEmbedding = BUNDLED_EMBEDDING,
    ) -> None:
        self.repository = repository
        self.seed = seed

    async def seed_if_unconfigured(self) -> bool:
        """Insert the bundled row when the rule above allows; report whether it did."""
        spec = EMBEDDING_TABLE_SPEC
        await self.repository.lock_seed(EMBEDDING_SEED_LOCK_KEY)
        if await self.repository.has_active(spec):
            return False
        if await self.repository.has_base_url(spec, self.seed.base_url):
            return False
        # The mixin has no typed __init__; the concrete declarative class
        # accepts these mapped-column keywords.
        model_factory = cast(type[Any], spec.model)
        await self.repository.save(
            model_factory(
                provider=self.seed.provider,
                label=self.seed.label,
                model=self.seed.model,
                base_url=self.seed.base_url,
                dimension=self.seed.dimension,
                # No key: the bundled service needs none.
                api_key_ciphertext=None,
                api_key_hint=None,
                is_active=True,
                priority=0,
            )
        )
        logger.info(
            "seeded the bundled embedding row model=%s dimension=%d base_url=%s",
            self.seed.model,
            self.seed.dimension,
            self.seed.base_url,
        )
        return True


__all__ = ["EmbeddingSeedService"]
