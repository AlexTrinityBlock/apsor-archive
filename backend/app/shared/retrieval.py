"""Cross-slice retrieval constants for the conversation-history flat index.

The knowledge search service and the agent history tools must agree on the
result count and fusion constant (the window shape itself is
``app.shared.text.windows``). Keeping them here avoids a
knowledge-to-agent module dependency while leaving the source of truth in one
place.
"""

HISTORY_RESULT_LIMIT = 16
HISTORY_RRF_K = 60.0


__all__ = [
    "HISTORY_RESULT_LIMIT",
    "HISTORY_RRF_K",
]
