"""Configuration for SuratWeave Mills caching layer and API."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    db_path: str = os.getenv("TEXTILE_DB_PATH", str(PROJECT_ROOT / "data" / "surat_textile.db"))
    cache_enabled: bool = _env_bool("CACHE_ENABLED", True)
    cache_backend: str = os.getenv("CACHE_BACKEND", "memory").strip().lower()
    redis_url: str = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    cache_max_entries: int = int(os.getenv("CACHE_MAX_ENTRIES", "1024"))
    cache_default_ttl: float = float(os.getenv("CACHE_DEFAULT_TTL", "60"))
    cache_jitter_ratio: float = float(os.getenv("CACHE_JITTER_RATIO", "0.15"))
