"""In-memory cache used as a fallback when Valkey is unavailable."""

import asyncio
import json
import time
from collections import OrderedDict

from app.module.knowledge.protocol.cache_protocol import JsonValue

DEFAULT_INDEX_SCOPE = "index"
# The fallback holds every value written through ``ResilientCache``, so it is
# bounded like Valkey is: least recently used entries go first once the JSON
# size of all live values passes this budget.
DEFAULT_MAX_BYTES = 64 * 1024 * 1024


def _json_size(value: JsonValue) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


class MemoryCache:
    """A small TTL and size-bounded LRU cache scoped to one process."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.max_bytes = max_bytes
        self._values: OrderedDict[str, tuple[float, JsonValue, int]] = OrderedDict()
        self._bytes = 0
        # One monotonic version per scope (index, providers, prompts, ...).
        self._versions: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def get_json(self, key: str) -> JsonValue | None:
        entry = self._values.get(key)
        if entry is None:
            return None
        expires_at, value, _size = entry
        if expires_at < time.monotonic():
            self._drop(key)
            return None
        self._values.move_to_end(key)
        return value

    async def set_json(self, key: str, value: JsonValue, ttl_seconds: int) -> None:
        size = _json_size(value)
        self._drop(key)
        if size > self.max_bytes:
            return
        self._values[key] = (time.monotonic() + ttl_seconds, value, size)
        self._bytes += size
        if self._bytes > self.max_bytes:
            self._evict()

    def _drop(self, key: str) -> None:
        entry = self._values.pop(key, None)
        if entry is not None:
            self._bytes -= entry[2]

    def _evict(self) -> None:
        now = time.monotonic()
        for key in [key for key, entry in self._values.items() if entry[0] < now]:
            self._drop(key)
        while self._bytes > self.max_bytes and self._values:
            _key, entry = self._values.popitem(last=False)
            self._bytes -= entry[2]

    async def get_version(self, scope: str = DEFAULT_INDEX_SCOPE) -> int:
        return self._versions.get(scope, 1)

    async def bump_version(self, scope: str = DEFAULT_INDEX_SCOPE) -> int:
        async with self._lock:
            version = self._versions.get(scope, 1) + 1
            self._versions[scope] = version
            return version

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        self._values.clear()
        self._bytes = 0
