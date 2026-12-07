"""HTTP adapters for root's vector search settings and their live status.

Root-only: the mode (exact or HNSW), pgvector's HNSW parameters, the automatic
re-embed progress, and the index state. Responses carry settings and counts,
never archive content.
"""

from fastapi import APIRouter, Depends

from app.dependency.auth import require_root
from app.module.knowledge.dependencies import get_vector_search_settings_service
from app.module.knowledge.schema.vector_search_schema import (
    VectorSearchSettingsReadSchema,
    VectorSearchSettingsUpdateSchema,
)
from app.module.knowledge.service.vector_search_service import VectorSearchSettingsService

router = APIRouter(tags=["vector-search"], dependencies=[Depends(require_root)])


@router.get(
    "/settings/vector-search",
    response_model=VectorSearchSettingsReadSchema,
    operation_id="getVectorSearchSettings",
)
async def get_vector_search_settings(
    service: VectorSearchSettingsService = Depends(get_vector_search_settings_service),
) -> VectorSearchSettingsReadSchema:
    """Return the settings, their defaults, and the re-embed and index status."""
    return await service.get_settings()


@router.put(
    "/settings/vector-search",
    response_model=VectorSearchSettingsReadSchema,
    operation_id="updateVectorSearchSettings",
)
async def update_vector_search_settings(
    payload: VectorSearchSettingsUpdateSchema,
    service: VectorSearchSettingsService = Depends(get_vector_search_settings_service),
) -> VectorSearchSettingsReadSchema:
    """Replace the settings; the next search uses them, the worker rebuilds the index."""
    return await service.update_settings(payload)


@router.post(
    "/settings/vector-search/reset",
    response_model=VectorSearchSettingsReadSchema,
    operation_id="resetVectorSearchSettings",
)
async def reset_vector_search_settings(
    service: VectorSearchSettingsService = Depends(get_vector_search_settings_service),
) -> VectorSearchSettingsReadSchema:
    """Restore the default settings."""
    return await service.reset_settings()
