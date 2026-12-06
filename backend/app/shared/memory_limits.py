"""The longest memory text, shared by every memory writer and reader.

The knowledge slice validates it on every write (archive, agent, and story
memories); the agent slice states it in the ``save_memory`` schema and renders
a memory it reads in full up to it. One definition keeps them equal.
"""

MEMORY_CONTENT_MAX_CHARS = 8_000

__all__ = ["MEMORY_CONTENT_MAX_CHARS"]
