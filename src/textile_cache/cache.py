"""Tag-invalidated LRU+TTL cache with singleflight stampede defense and Redis adapter."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Protocol

logger = logging.getLogger(__name__)


@dataclass
class _Entry:
    value: Any
    expires_at: float
    tags: frozenset[str]


@dataclass
class _Flight:
    event: threading.Event
    value: Any = None
    error: BaseException | None = None


class CacheBackend(Protocol):
    """Pluggable backend interface implemented by InMemoryLRUCache and RedisCacheBackend."""

    backend_name: str

    def get(self, key: str) -> tuple[bool, Any]: ...
    def current_generations(self, tags: Iterable[str]) -> dict[str, int]: ...
    def set_if_current(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float,
        tags: Iterable[str],
        captured_generations: dict[str, int],
    ) -> bool: ...
    def invalidate_tags(self, tags: Iterable[str]) -> int: ...
    def clear(self) -> None: ...
    def stats(self) -> dict[str, Any]: ...


class InMemoryLRUCache:
    """Thread-safe LRU + jittered-TTL cache with generation-guarded tag invalidation."""

    backend_name = "memory"

    def __init__(self, *, max_entries: int = 1024, jitter_ratio: float = 0.15) -> None:
        self._max_entries = max(1, max_entries)
        self._jitter_ratio = max(0.0, min(0.5, jitter_ratio))
        self._lock = threading.RLock()
        self._store: OrderedDict[str, _Entry] = OrderedDict()
        self._tag_index: dict[str, set[str]] = {}
        self._tag_generations: dict[str, int] = {}
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._invalidations = 0
        self._stale_fills_prevented = 0

    def _compute_expiry(self, ttl_seconds: float) -> float:
        jitter = ttl_seconds * self._jitter_ratio
        effective = ttl_seconds + random.uniform(-jitter, jitter) if jitter > 0 else ttl_seconds
        return time.monotonic() + max(0.01, effective)

    def _remove_key(self, key: str) -> None:
        entry = self._store.pop(key, None)
        if entry is None:
            return
        for tag in entry.tags:
            members = self._tag_index.get(tag)
            if members is not None:
                members.discard(key)
                if not members:
                    del self._tag_index[tag]

    def get(self, key: str) -> tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return False, None
            if now >= entry.expires_at:
                self._remove_key(key)
                self._misses += 1
                return False, None
            self._store.move_to_end(key)
            self._hits += 1
            return True, entry.value

    def current_generations(self, tags: Iterable[str]) -> dict[str, int]:
        with self._lock:
            return {tag: self._tag_generations.get(tag, 0) for tag in tags}

    def set_if_current(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float,
        tags: Iterable[str],
        captured_generations: dict[str, int],
    ) -> bool:
        tag_set = frozenset(tags)
        with self._lock:
            # Generation guard prevents a slow read started BEFORE a mutation from writing stale data.
            for tag, gen in captured_generations.items():
                if self._tag_generations.get(tag, 0) != gen:
                    self._stale_fills_prevented += 1
                    return False

            if key in self._store:
                self._remove_key(key)
            elif len(self._store) >= self._max_entries:
                oldest_key, _ = self._store.popitem(last=False)
                self._evictions += 1
                # Clean tag index for evicted key
                for tag_members in list(self._tag_index.values()):
                    tag_members.discard(oldest_key)
                for tag in list(self._tag_index.keys()):
                    if not self._tag_index[tag]:
                        del self._tag_index[tag]

            self._store[key] = _Entry(
                value=value,
                expires_at=self._compute_expiry(ttl_seconds),
                tags=tag_set,
            )
            for tag in tag_set:
                self._tag_index.setdefault(tag, set()).add(key)
            return True

    def invalidate_tags(self, tags: Iterable[str]) -> int:
        keys_to_remove: set[str] = set()
        with self._lock:
            for tag in tags:
                # Always bump tag generation even if no key is currently cached (protects in-flight readers).
                self._tag_generations[tag] = self._tag_generations.get(tag, 0) + 1
                keys_to_remove.update(self._tag_index.get(tag, set()))
            for key in keys_to_remove:
                self._remove_key(key)
            self._invalidations += len(keys_to_remove)
        return len(keys_to_remove)

    def clear(self) -> None:
        with self._lock:
            for tag in list(self._tag_generations.keys()):
                self._tag_generations[tag] += 1
            self._store.clear()
            self._tag_index.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._hits + self._misses
            return {
                "backend": self.backend_name,
                "entries": len(self._store),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
                "hit_ratio": round(self._hits / total, 4) if total else 0.0,
                "evictions": self._evictions,
                "invalidations": self._invalidations,
                "stale_fills_prevented": self._stale_fills_prevented,
                "tracked_tags": len(self._tag_index),
            }


class RedisCacheBackend:
    """Drop-in Redis cache backend using tag version keys for O(1) distributed invalidation."""

    backend_name = "redis"

    def __init__(self, redis_url: str, *, prefix: str = "surat_mill:", jitter_ratio: float = 0.15) -> None:
        import redis  # optional dependency

        self._client = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=1.5)
        self._prefix = prefix
        self._jitter_ratio = jitter_ratio
        self._hits = 0
        self._misses = 0
        self._invalidations = 0
        self._stale_fills_prevented = 0
        self._lock = threading.Lock()

    def _k(self, key: str) -> str:
        return f"{self._prefix}val:{key}"

    def _tg(self, tag: str) -> str:
        return f"{self._prefix}taggen:{tag}"

    def get(self, key: str) -> tuple[bool, Any]:
        raw = self._client.get(self._k(key))
        if raw is None:
            with self._lock:
                self._misses += 1
            return False, None
        envelope = json.loads(raw)
        # Validate tag generations embedded in the entry against live Redis counters (O(tags) MGET).
        gens: dict[str, int] = envelope.get("gens", {})
        if gens:
            tag_keys = [self._tg(t) for t in gens.keys()]
            live = self._client.mget(tag_keys)
            for (tag, expected_gen), live_val in zip(gens.items(), live):
                current_gen = int(live_val) if live_val is not None else 0
                if current_gen != expected_gen:
                    self._client.delete(self._k(key))
                    with self._lock:
                        self._misses += 1
                    return False, None
        with self._lock:
            self._hits += 1
        return True, envelope["value"]

    def current_generations(self, tags: Iterable[str]) -> dict[str, int]:
        tag_list = list(tags)
        if not tag_list:
            return {}
        live = self._client.mget([self._tg(t) for t in tag_list])
        return {tag: (int(val) if val is not None else 0) for tag, val in zip(tag_list, live)}

    def set_if_current(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: float,
        tags: Iterable[str],
        captured_generations: dict[str, int],
    ) -> bool:
        live = self.current_generations(captured_generations.keys())
        for tag, expected in captured_generations.items():
            if live.get(tag, 0) != expected:
                with self._lock:
                    self._stale_fills_prevented += 1
                return False
        jitter = ttl_seconds * self._jitter_ratio
        effective_ttl = max(1, int(ttl_seconds + random.uniform(-jitter, jitter)))
        payload = json.dumps({"value": value, "gens": captured_generations}, ensure_ascii=False)
        self._client.setex(self._k(key), effective_ttl, payload)
        return True

    def invalidate_tags(self, tags: Iterable[str]) -> int:
        tag_list = list(tags)
        if not tag_list:
            return 0
        pipe = self._client.pipeline()
        for tag in tag_list:
            pipe.incr(self._tg(tag))
        pipe.execute()
        with self._lock:
            self._invalidations += len(tag_list)
        return len(tag_list)

    def clear(self) -> None:
        for key in self._client.scan_iter(match=f"{self._prefix}*"):
            self._client.delete(key)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._hits + self._misses
            return {
                "backend": self.backend_name,
                "hits": self._hits,
                "misses": self._misses,
                "hit_ratio": round(self._hits / total, 4) if total else 0.0,
                "invalidations": self._invalidations,
                "stale_fills_prevented": self._stale_fills_prevented,
            }


class CacheManager:
    """High-level Cache-Aside + Singleflight manager sitting between API and database."""

    def __init__(
        self,
        backend: CacheBackend,
        *,
        enabled: bool = True,
        default_ttl: float = 60.0,
    ) -> None:
        self.backend = backend
        self.enabled = enabled
        self.default_ttl = default_ttl
        self._flights_lock = threading.Lock()
        self._inflight: dict[str, _Flight] = {}
        self._coalesced = 0
        self._bypasses = 0

    def get_or_load(
        self,
        key: str,
        loader: Callable[[], Any],
        *,
        tags: Iterable[str],
        ttl_seconds: float | None = None,
    ) -> tuple[Any, str]:
        """Return (value, cache_status) where cache_status is HIT, MISS, COALESCE, or BYPASS."""
        if not self.enabled:
            with self._flights_lock:
                self._bypasses += 1
            return loader(), "BYPASS"

        hit, cached = self.backend.get(key)
        if hit:
            return cached, "HIT"

        # Singleflight coalescing prevents cache stampede / thundering herd.
        leader = False
        with self._flights_lock:
            flight = self._inflight.get(key)
            if flight is None:
                flight = _Flight(event=threading.Event())
                self._inflight[key] = flight
                leader = True
            else:
                self._coalesced += 1

        if not leader:
            flight.event.wait(timeout=15.0)
            if flight.error is not None:
                raise flight.error
            return flight.value, "COALESCE"

        try:
            tag_tuple = tuple(tags)
            captured = self.backend.current_generations(tag_tuple)
            value = loader()
            self.backend.set_if_current(
                key,
                value,
                ttl_seconds=self.default_ttl if ttl_seconds is None else ttl_seconds,
                tags=tag_tuple,
                captured_generations=captured,
            )
            flight.value = value
            return value, "MISS"
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._flights_lock:
                self._inflight.pop(key, None)
            flight.event.set()

    def invalidate_tags(self, tags: Iterable[str]) -> int:
        if not self.enabled:
            return 0
        return self.backend.invalidate_tags(tags)

    def stats(self) -> dict[str, Any]:
        base = self.backend.stats()
        with self._flights_lock:
            base.update(
                {
                    "enabled": self.enabled,
                    "coalesced_requests": self._coalesced,
                    "bypasses": self._bypasses,
                }
            )
        return base


def build_cache_manager(
    *,
    enabled: bool,
    backend_name: str,
    redis_url: str,
    max_entries: int,
    default_ttl: float,
    jitter_ratio: float,
) -> CacheManager:
    if backend_name == "redis":
        try:
            redis_backend = RedisCacheBackend(redis_url, jitter_ratio=jitter_ratio)
            redis_backend._client.ping()
            return CacheManager(redis_backend, enabled=enabled, default_ttl=default_ttl)
        except Exception:
            logger.warning("Redis unavailable at %s; falling back to InMemoryLRUCache", redis_url)
    mem_backend = InMemoryLRUCache(max_entries=max_entries, jitter_ratio=jitter_ratio)
    return CacheManager(mem_backend, enabled=enabled, default_ttl=default_ttl)
