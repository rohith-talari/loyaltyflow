"""Cache client factory: uses Redis when REDIS_URL is configured, or a thread-safe in-memory TTL store."""
from __future__ import annotations

import threading
import time
from typing import Any


class _InMemoryPipeline:
    def __init__(self, store: "InMemoryTTLCache") -> None:
        self._store = store
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def incr(self, key: str, amount: int = 1) -> "_InMemoryPipeline":
        self._ops.append(("incr", (key, amount), {}))
        return self

    def expire(self, key: str, seconds: int) -> "_InMemoryPipeline":
        self._ops.append(("expire", (key, seconds), {}))
        return self

    def get(self, key: str) -> "_InMemoryPipeline":
        self._ops.append(("get", (key,), {}))
        return self

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> "_InMemoryPipeline":
        self._ops.append(("set", (key, value), {"ex": ex, "nx": nx}))
        return self

    def delete(self, *keys: str) -> "_InMemoryPipeline":
        self._ops.append(("delete", keys, {}))
        return self

    def execute(self) -> list[Any]:
        results: list[Any] = []
        for name, args, kwargs in self._ops:
            results.append(getattr(self._store, name)(*args, **kwargs))
        self._ops.clear()
        return results


class InMemoryTTLCache:
    """Thread-safe subset of the redis-py interface for single-instance deployments without Redis."""

    is_in_memory = True

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._data: dict[str, tuple[str, float | None]] = {}

    def _evict_if_expired(self, key: str, now: float) -> tuple[str, float | None] | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        val, exp = entry
        if exp is not None and exp <= now:
            del self._data[key]
            return None
        return val, exp

    def ping(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        with self._lock:
            entry = self._evict_if_expired(key, time.monotonic())
            return entry[0] if entry is not None else None

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if nx and self._evict_if_expired(key, now) is not None:
                return False
            exp = (now + float(ex)) if ex is not None else None
            self._data[key] = (str(value), exp)
            return True

    def delete(self, *keys: str) -> int:
        removed = 0
        with self._lock:
            for key in keys:
                if key in self._data:
                    del self._data[key]
                    removed += 1
        return removed

    def incr(self, key: str, amount: int = 1) -> int:
        now = time.monotonic()
        with self._lock:
            entry = self._evict_if_expired(key, now)
            if entry is None:
                new_val = int(amount)
                self._data[key] = (str(new_val), None)
                return new_val
            val, exp = entry
            new_val = int(val) + int(amount)
            self._data[key] = (str(new_val), exp)
            return new_val

    def expire(self, key: str, seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            entry = self._evict_if_expired(key, now)
            if entry is None:
                return False
            val, _ = entry
            self._data[key] = (val, now + float(seconds))
            return True

    def ttl(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            entry = self._evict_if_expired(key, now)
            if entry is None:
                return -2
            _, exp = entry
            if exp is None:
                return -1
            return max(0, int(exp - now))

    def pipeline(self) -> _InMemoryPipeline:
        return _InMemoryPipeline(self)


def build_cache_client(redis_url: str | None):
    url = (redis_url or "").strip()
    if not url:
        return InMemoryTTLCache()
    from redis import Redis

    return Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
