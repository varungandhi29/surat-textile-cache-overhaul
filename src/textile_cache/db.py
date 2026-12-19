"""SQLite schema, connections, and immutable audit trail for SuratWeave Mills."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS looms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    shed TEXT NOT NULL,
    fabric_type TEXT NOT NULL CHECK (fabric_type IN ('polyester', 'georgette', 'chiffon', 'silk', 'cotton')),
    status TEXT NOT NULL CHECK (status IN ('running', 'idle', 'maintenance')),
    rpm INTEGER NOT NULL CHECK (rpm >= 0),
    efficiency_pct REAL NOT NULL CHECK (efficiency_pct >= 0 AND efficiency_pct <= 100),
    operator_name TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS production_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loom_id INTEGER NOT NULL,
    shift TEXT NOT NULL CHECK (shift IN ('morning', 'evening', 'night')),
    fabric_type TEXT NOT NULL,
    metres_woven REAL NOT NULL CHECK (metres_woven >= 0),
    defect_metres REAL NOT NULL CHECK (defect_metres >= 0),
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (loom_id) REFERENCES looms (id)
);

CREATE TABLE IF NOT EXISTS fabric_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_code TEXT NOT NULL UNIQUE,
    fabric_type TEXT NOT NULL CHECK (fabric_type IN ('polyester', 'georgette', 'chiffon', 'silk', 'cotton')),
    stage TEXT NOT NULL CHECK (stage IN ('grey', 'dyeing', 'printing', 'finishing', 'ready')),
    warehouse_zone TEXT NOT NULL,
    metres_qty REAL NOT NULL CHECK (metres_qty >= 0),
    defect_rate_pct REAL NOT NULL CHECK (defect_rate_pct >= 0 AND defect_rate_pct <= 100),
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS buyer_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_code TEXT NOT NULL UNIQUE,
    buyer_name TEXT NOT NULL,
    fabric_type TEXT NOT NULL,
    metres_ordered REAL NOT NULL CHECK (metres_ordered > 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_production', 'dispatched', 'cancelled')),
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor_username TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    previous_value TEXT NULL,
    new_value TEXT NULL,
    changed_fields TEXT NOT NULL,
    invalidated_tags TEXT NOT NULL,
    request_id TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_production_logs_loom_shift ON production_logs (loom_id, shift);
CREATE INDEX IF NOT EXISTS idx_fabric_batches_fabric_stage ON fabric_batches (fabric_type, stage);
CREATE INDEX IF NOT EXISTS idx_buyer_orders_status ON buyer_orders (status);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_logs (entity_type, entity_id, changed_at DESC);

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'audit_logs is append-only and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'audit_logs is append-only and cannot be deleted');
END;
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def connect_db(settings: Settings) -> sqlite3.Connection:
    if settings.db_path != ":memory:":
        Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=10.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    if settings.db_path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def init_schema(settings: Settings) -> None:
    conn = connect_db(settings)
    try:
        conn.executescript(SCHEMA_SQL)
    finally:
        conn.close()


def record_audit(
    conn: sqlite3.Connection,
    *,
    entity_type: str,
    entity_id: str | int,
    action: str,
    actor_username: str,
    actor_role: str,
    previous_value: dict[str, Any] | None,
    new_value: dict[str, Any] | None,
    invalidated_tags: list[str],
    request_id: str | None = None,
) -> int:
    if previous_value is None and new_value is not None:
        changed = sorted(new_value.keys())
    elif previous_value is not None and new_value is not None:
        changed = sorted(k for k in set(previous_value) | set(new_value) if previous_value.get(k) != new_value.get(k))
    else:
        changed = []

    cur = conn.execute(
        """
        INSERT INTO audit_logs (
            entity_type, entity_id, action,
            actor_username, actor_role, changed_at,
            previous_value, new_value, changed_fields,
            invalidated_tags, request_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_type,
            str(entity_id),
            action,
            actor_username,
            actor_role,
            utc_now_iso(),
            json.dumps(previous_value) if previous_value is not None else None,
            json.dumps(new_value) if new_value is not None else None,
            json.dumps(changed),
            json.dumps(invalidated_tags),
            request_id,
        ),
    )
    return int(cur.lastrowid)
