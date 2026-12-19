"""Tests proving zero stale data, stampede coalescing, targeted invalidation, and audit immutability."""

from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from textile_cache.app import create_app
from textile_cache.cache import CacheManager, InMemoryLRUCache
from textile_cache.config import Settings
from textile_cache.db import connect_db
from textile_cache.seed import seed_database


@pytest.fixture
def mill_client(tmp_path: Path) -> TestClient:
    cfg = Settings(
        db_path=str(tmp_path / "mill_test.db"),
        cache_enabled=True,
        cache_backend="memory",
        cache_max_entries=100,
        cache_default_ttl=60.0,
    )
    seed_database(cfg, looms_count=12, logs_count=300, batches_count=30, orders_count=20)
    return TestClient(create_app(cfg))


def test_no_stale_data_on_loom_batch_and_order_mutations(mill_client: TestClient) -> None:
    # Prime dashboard + looms + orders caches
    d1 = mill_client.get("/api/v1/dashboard/summary")
    assert d1.headers["X-Cache"] == "MISS"
    d2 = mill_client.get("/api/v1/dashboard/summary")
    assert d2.headers["X-Cache"] == "HIT"

    l1 = mill_client.get("/api/v1/looms")
    assert l1.headers["X-Cache"] == "MISS"
    assert mill_client.get("/api/v1/looms").headers["X-Cache"] == "HIT"

    o1 = mill_client.get("/api/v1/orders/summary")
    assert o1.headers["X-Cache"] == "MISS"
    assert mill_client.get("/api/v1/orders/summary").headers["X-Cache"] == "HIT"

    # Mutate loom #1 -> invalidates `looms` & `dashboard`, MUST NOT evict unrelated `orders`
    target_loom = l1.json()["items"][0]
    new_status = "maintenance" if target_loom["status"] != "maintenance" else "running"
    patch_resp = mill_client.patch(
        f"/api/v1/looms/{target_loom['id']}",
        json={"status": new_status, "rpm": 0 if new_status == "maintenance" else 720},
        headers={"X-Actor": "ramesh_supervisor", "X-Role": "supervisor"},
    )
    assert patch_resp.status_code == 200

    # Immediate read MUST be MISS and return fresh state (never stale!)
    l_after = mill_client.get("/api/v1/looms")
    assert l_after.headers["X-Cache"] == "MISS"
    updated_loom = next(x for x in l_after.json()["items"] if x["id"] == target_loom["id"])
    assert updated_loom["status"] == new_status

    d_after = mill_client.get("/api/v1/dashboard/summary")
    assert d_after.headers["X-Cache"] == "MISS"
    assert d_after.json()["looms"]["maintenance_looms"] != d1.json()["looms"]["maintenance_looms"]

    # Unrelated orders screen stays warm (targeted tag invalidation!)
    o_after = mill_client.get("/api/v1/orders/summary")
    assert o_after.headers["X-Cache"] == "HIT"

    # Verify batch create immediately invalidates batches + dashboard
    mill_client.get("/api/v1/inventory/batches")
    assert mill_client.get("/api/v1/inventory/batches").headers["X-Cache"] == "HIT"
    create_resp = mill_client.post(
        "/api/v1/inventory/batches",
        json={
            "batch_code": "BT-FRESH-99999",
            "fabric_type": "georgette",
            "stage": "dyeing",
            "warehouse_zone": "Z2-DyeHouse",
            "metres_qty": 1250.5,
            "defect_rate_pct": 0.9,
        },
        headers={"X-Actor": "dye_master_kiran", "X-Role": "operator"},
    )
    assert create_resp.status_code == 201
    b_after = mill_client.get("/api/v1/inventory/batches")
    assert b_after.headers["X-Cache"] == "MISS"
    assert any(b["batch_code"] == "BT-FRESH-99999" for b in b_after.json()["items"])

    # Verify order status change immediately updates orders summary
    o_patch = mill_client.patch(
        "/api/v1/orders/1",
        json={"status": "dispatched"},
        headers={"X-Actor": "dispatch_mgr", "X-Role": "manager"},
    )
    assert o_patch.status_code == 200
    assert mill_client.get("/api/v1/orders/summary").headers["X-Cache"] == "MISS"


def test_singleflight_prevents_cache_stampede() -> None:
    backend = InMemoryLRUCache(max_entries=16, jitter_ratio=0.0)
    mgr = CacheManager(backend, enabled=True, default_ttl=30.0)
    db_calls = 0
    counter_lock = threading.Lock()
    barrier = threading.Barrier(25)

    def slow_db_query() -> dict[str, int]:
        nonlocal db_calls
        with counter_lock:
            db_calls += 1
        time.sleep(0.08)
        return {"total_metres": 98765}

    def reader(_: int) -> tuple[dict[str, int], str]:
        barrier.wait()
        return mgr.get_or_load("dashboard:summary", slow_db_query, tags=("dashboard",))

    with ThreadPoolExecutor(max_workers=25) as pool:
        results = list(pool.map(reader, range(25)))

    assert db_calls == 1
    assert all(val == {"total_metres": 98765} for val, _ in results)
    statuses = [st for _, st in results]
    assert statuses.count("MISS") == 1
    assert statuses.count("COALESCE") == 24
    assert mgr.stats()["coalesced_requests"] == 24


def test_generation_guard_blocks_stale_in_flight_cache_fill() -> None:
    backend = InMemoryLRUCache(max_entries=16, jitter_ratio=0.0)
    # Reader captures generation BEFORE writer mutates
    captured_gen = backend.current_generations(("looms", "dashboard"))
    # Writer commits and invalidates tags while reader query was still in flight
    backend.invalidate_tags(("looms", "dashboard"))
    # Slow reader tries to write pre-mutation stale payload -> MUST be rejected!
    stored = backend.set_if_current(
        "looms:all",
        {"stale": True},
        ttl_seconds=60.0,
        tags=("looms", "dashboard"),
        captured_generations=captured_gen,
    )
    assert stored is False
    hit, _ = backend.get("looms:all")
    assert hit is False
    assert backend.stats()["stale_fills_prevented"] == 1


def test_lru_eviction_and_ttl_expiry() -> None:
    backend = InMemoryLRUCache(max_entries=2, jitter_ratio=0.0)
    g = backend.current_generations(("t",))
    backend.set_if_current("k1", 1, ttl_seconds=10.0, tags=("t",), captured_generations=g)
    backend.set_if_current("k2", 2, ttl_seconds=10.0, tags=("t",), captured_generations=g)
    # Access k1 so k2 becomes least-recently-used
    assert backend.get("k1") == (True, 1)
    backend.set_if_current("k3", 3, ttl_seconds=0.05, tags=("t",), captured_generations=g)
    assert backend.get("k2") == (False, None)
    assert backend.get("k1") == (True, 1)
    time.sleep(0.08)
    assert backend.get("k3") == (False, None)


def test_every_state_change_is_audited_and_tamper_evident(mill_client: TestClient) -> None:
    mill_client.patch(
        "/api/v1/looms/2",
        json={"operator_name": "Sunil Parmar"},
        headers={"X-Actor": "floor_head_amit", "X-Role": "admin"},
    )
    audit_resp = mill_client.get("/api/v1/audit-logs", params={"entity_type": "loom", "entity_id": "2"})
    assert audit_resp.status_code == 200
    items = audit_resp.json()["items"]
    assert len(items) == 1
    ev = items[0]
    assert ev["actor"]["username"] == "floor_head_amit"
    assert ev["actor"]["role"] == "admin"
    assert ev["changed_at"]
    assert ev["previous_value"]["operator_name"] != "Sunil Parmar"
    assert ev["new_value"]["operator_name"] == "Sunil Parmar"
    assert "operator_name" in ev["changed_fields"]
    assert "dashboard" in ev["invalidated_tags"]

    # Confirm DB trigger blocks UPDATE and DELETE on audit_logs
    conn = connect_db(mill_client.app.state.settings)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_logs SET actor_username = 'spoofed' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_logs WHERE id = 1")
    finally:
        conn.close()
