"""FastAPI service for SuratWeave Mills with tag-invalidated caching and immutable audits."""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from .cache import build_cache_manager
from .config import Settings
from .db import connect_db, init_schema, record_audit, utc_now_iso

FabricType = Literal["polyester", "georgette", "chiffon", "silk", "cotton"]
LoomStatus = Literal["running", "idle", "maintenance"]
BatchStage = Literal["grey", "dyeing", "printing", "finishing", "ready"]
OrderStatus = Literal["pending", "in_production", "dispatched", "cancelled"]


class LoomUpdatePayload(BaseModel):
    status: LoomStatus | None = None
    rpm: int | None = Field(default=None, ge=0, le=1500)
    efficiency_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    operator_name: str | None = Field(default=None, min_length=2, max_length=100)


class BatchCreatePayload(BaseModel):
    batch_code: str = Field(min_length=3, max_length=40)
    fabric_type: FabricType
    stage: BatchStage = "grey"
    warehouse_zone: str = Field(min_length=2, max_length=40)
    metres_qty: float = Field(gt=0)
    defect_rate_pct: float = Field(default=0.0, ge=0.0, le=100.0)


class BatchUpdatePayload(BaseModel):
    stage: BatchStage | None = None
    warehouse_zone: str | None = Field(default=None, min_length=2, max_length=40)
    metres_qty: float | None = Field(default=None, ge=0.0)
    defect_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)


class OrderUpdatePayload(BaseModel):
    status: OrderStatus


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    init_schema(cfg)
    cache = build_cache_manager(
        enabled=cfg.cache_enabled,
        backend_name=cfg.cache_backend,
        redis_url=cfg.redis_url,
        max_entries=cfg.cache_max_entries,
        default_ttl=cfg.cache_default_ttl,
        jitter_ratio=cfg.cache_jitter_ratio,
    )

    app = FastAPI(
        title="SuratWeave Mills — Textile ERP Caching API",
        version="1.0.0",
        description=(
            "Tag-invalidated caching layer (in-memory LRU + optional Redis adapter) with "
            "singleflight stampede protection, generation-guarded writes, and immutable "
            "state-change audit logging."
        ),
    )
    app.state.settings = cfg
    app.state.cache = cache

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:10]}"
        request.state.request_id = req_id
        resp = await call_next(request)
        resp.headers["X-Request-ID"] = req_id
        return resp

    def _actor(x_actor: str | None, x_role: str | None) -> tuple[str, str]:
        actor = (x_actor or "system_operator").strip()
        role = (x_role or "supervisor").strip()
        return actor, role

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "cache_enabled": cache.enabled, "backend": cache.backend.backend_name}

    @app.get("/api/v1/cache/stats")
    def cache_stats() -> dict[str, Any]:
        return cache.stats()

    @app.post("/api/v1/cache/clear")
    def cache_clear() -> dict[str, str]:
        cache.backend.clear()
        return {"status": "cleared"}

    @app.get("/api/v1/dashboard/summary")
    def dashboard_summary(response: Response) -> dict[str, Any]:
        cache_key = "dashboard:summary"

        def _load() -> dict[str, Any]:
            conn = connect_db(cfg)
            try:
                loom_stats = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_looms,
                        SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running_looms,
                        SUM(CASE WHEN status = 'idle' THEN 1 ELSE 0 END) AS idle_looms,
                        SUM(CASE WHEN status = 'maintenance' THEN 1 ELSE 0 END) AS maintenance_looms,
                        ROUND(AVG(CASE WHEN status = 'running' THEN efficiency_pct END), 2) AS avg_efficiency_pct
                    FROM looms
                    """
                ).fetchone()
                # Heavy multi-table aggregation across 60,000 production logs.
                prod_by_fabric = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT
                            p.fabric_type,
                            COUNT(*) AS log_entries,
                            ROUND(SUM(p.metres_woven), 1) AS total_metres,
                            ROUND(SUM(p.defect_metres) * 100.0 / NULLIF(SUM(p.metres_woven), 0), 2) AS defect_pct
                        FROM production_logs p
                        JOIN looms l ON l.id = p.loom_id
                        GROUP BY p.fabric_type
                        ORDER BY total_metres DESC
                        """
                    ).fetchall()
                ]
                prod_by_shift = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT shift, ROUND(SUM(metres_woven), 1) AS total_metres
                        FROM production_logs
                        GROUP BY shift
                        ORDER BY total_metres DESC
                        """
                    ).fetchall()
                ]
                batch_stats = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_batches,
                        ROUND(SUM(metres_qty), 1) AS total_batch_metres,
                        SUM(CASE WHEN stage = 'dyeing' THEN 1 ELSE 0 END) AS active_dyeing
                    FROM fabric_batches
                    """
                ).fetchone()
                order_stats = conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_orders,
                        SUM(CASE WHEN status = 'in_production' THEN 1 ELSE 0 END) AS in_production_orders,
                        SUM(CASE WHEN status = 'dispatched' THEN 1 ELSE 0 END) AS dispatched_orders,
                        ROUND(SUM(CASE WHEN status IN ('pending', 'in_production') THEN metres_ordered ELSE 0 END), 1) AS backlog_metres
                    FROM buyer_orders
                    """
                ).fetchone()
                return {
                    "looms": dict(loom_stats),
                    "production_by_fabric": prod_by_fabric,
                    "production_by_shift": prod_by_shift,
                    "batches": dict(batch_stats),
                    "orders": dict(order_stats),
                }
            finally:
                conn.close()

        data, status = cache.get_or_load(cache_key, _load, tags=("dashboard", "looms", "batches", "orders"))
        response.headers["X-Cache"] = status
        response.headers["X-Cache-Key"] = cache_key
        return data

    @app.get("/api/v1/looms")
    def list_looms(
        response: Response,
        status: LoomStatus | None = Query(default=None),
        fabric_type: FabricType | None = Query(default=None),
    ) -> dict[str, Any]:
        cache_key = f"looms:status={status or '*'}:fabric={fabric_type or '*'}"

        def _load() -> dict[str, Any]:
            conn = connect_db(cfg)
            try:
                clauses, params = [], []
                if status:
                    clauses.append("status = ?")
                    params.append(status)
                if fabric_type:
                    clauses.append("fabric_type = ?")
                    params.append(fabric_type)
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = [
                    dict(r)
                    for r in conn.execute(f"SELECT * FROM looms {where} ORDER BY id ASC", tuple(params)).fetchall()
                ]
                return {"count": len(rows), "items": rows}
            finally:
                conn.close()

        data, cache_status = cache.get_or_load(cache_key, _load, tags=("looms",))
        response.headers["X-Cache"] = cache_status
        response.headers["X-Cache-Key"] = cache_key
        return data

    @app.patch("/api/v1/looms/{loom_id}")
    def update_loom(
        request: Request,
        loom_id: int,
        payload: LoomUpdatePayload,
        x_actor: str | None = Header(default=None),
        x_role: str | None = Header(default=None),
    ) -> dict[str, Any]:
        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            raise HTTPException(status_code=400, detail="No fields supplied for update.")
        actor, role = _actor(x_actor, x_role)
        tags = ["looms", f"loom:{loom_id}", "dashboard"]

        conn = connect_db(cfg)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM looms WHERE id = ?", (loom_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"Loom {loom_id} not found.")
            prev = dict(row)
            sets = ["updated_at = ?", "version = version + 1"]
            params: list[Any] = [utc_now_iso()]
            for k, v in updates.items():
                sets.append(f"{k} = ?")
                params.append(v)
            params.append(loom_id)
            conn.execute(f"UPDATE looms SET {', '.join(sets)} WHERE id = ?", tuple(params))
            fresh = dict(conn.execute("SELECT * FROM looms WHERE id = ?", (loom_id,)).fetchone())
            record_audit(
                conn,
                entity_type="loom",
                entity_id=loom_id,
                action="UPDATE",
                actor_username=actor,
                actor_role=role,
                previous_value=prev,
                new_value=fresh,
                invalidated_tags=tags,
                request_id=request.state.request_id,
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        # Post-commit invalidation guarantees readers never populate stale pre-commit state.
        evicted = cache.invalidate_tags(tags)
        return {"loom": fresh, "invalidated_tags": tags, "invalidated_entries": evicted}

    @app.get("/api/v1/inventory/batches")
    def list_batches(
        response: Response,
        fabric_type: FabricType | None = Query(default=None),
        stage: BatchStage | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        cache_key = f"batches:fabric={fabric_type or '*'}:stage={stage or '*'}:limit={limit}"

        def _load() -> dict[str, Any]:
            conn = connect_db(cfg)
            try:
                clauses, params = [], []
                if fabric_type:
                    clauses.append("fabric_type = ?")
                    params.append(fabric_type)
                if stage:
                    clauses.append("stage = ?")
                    params.append(stage)
                where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                agg = conn.execute(
                    f"""
                    SELECT COUNT(*) AS matching_count, ROUND(COALESCE(SUM(metres_qty), 0), 1) AS total_metres,
                           ROUND(COALESCE(AVG(defect_rate_pct), 0), 2) AS avg_defect_pct
                    FROM fabric_batches {where}
                    """,
                    tuple(params),
                ).fetchone()
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM fabric_batches {where} ORDER BY id DESC LIMIT ?",
                        tuple(params + [limit]),
                    ).fetchall()
                ]
                return {"summary": dict(agg), "items": rows}
            finally:
                conn.close()

        data, cache_status = cache.get_or_load(cache_key, _load, tags=("batches",))
        response.headers["X-Cache"] = cache_status
        response.headers["X-Cache-Key"] = cache_key
        return data

    @app.post("/api/v1/inventory/batches", status_code=201)
    def create_batch(
        request: Request,
        payload: BatchCreatePayload,
        x_actor: str | None = Header(default=None),
        x_role: str | None = Header(default=None),
    ) -> dict[str, Any]:
        actor, role = _actor(x_actor, x_role)
        tags = ["batches", "dashboard"]
        conn = connect_db(cfg)
        try:
            conn.execute("BEGIN IMMEDIATE")
            now = utc_now_iso()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO fabric_batches (
                        batch_code, fabric_type, stage, warehouse_zone,
                        metres_qty, defect_rate_pct, updated_at, version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        payload.batch_code,
                        payload.fabric_type,
                        payload.stage,
                        payload.warehouse_zone,
                        payload.metres_qty,
                        payload.defect_rate_pct,
                        now,
                    ),
                )
            except Exception as exc:
                if "UNIQUE" in str(exc).upper():
                    raise HTTPException(status_code=409, detail="Batch code already exists.") from exc
                raise
            batch_id = int(cur.lastrowid)
            fresh = dict(conn.execute("SELECT * FROM fabric_batches WHERE id = ?", (batch_id,)).fetchone())
            record_audit(
                conn,
                entity_type="fabric_batch",
                entity_id=batch_id,
                action="CREATE",
                actor_username=actor,
                actor_role=role,
                previous_value=None,
                new_value=fresh,
                invalidated_tags=tags,
                request_id=request.state.request_id,
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        evicted = cache.invalidate_tags(tags)
        return {"batch": fresh, "invalidated_tags": tags, "invalidated_entries": evicted}

    @app.patch("/api/v1/inventory/batches/{batch_id}")
    def update_batch(
        request: Request,
        batch_id: int,
        payload: BatchUpdatePayload,
        x_actor: str | None = Header(default=None),
        x_role: str | None = Header(default=None),
    ) -> dict[str, Any]:
        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            raise HTTPException(status_code=400, detail="No fields supplied for update.")
        actor, role = _actor(x_actor, x_role)
        tags = ["batches", f"batch:{batch_id}", "dashboard"]

        conn = connect_db(cfg)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM fabric_batches WHERE id = ?", (batch_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"Batch {batch_id} not found.")
            prev = dict(row)
            sets = ["updated_at = ?", "version = version + 1"]
            params: list[Any] = [utc_now_iso()]
            for k, v in updates.items():
                sets.append(f"{k} = ?")
                params.append(v)
            params.append(batch_id)
            conn.execute(f"UPDATE fabric_batches SET {', '.join(sets)} WHERE id = ?", tuple(params))
            fresh = dict(conn.execute("SELECT * FROM fabric_batches WHERE id = ?", (batch_id,)).fetchone())
            record_audit(
                conn,
                entity_type="fabric_batch",
                entity_id=batch_id,
                action="STAGE_CHANGE" if "stage" in updates else "UPDATE",
                actor_username=actor,
                actor_role=role,
                previous_value=prev,
                new_value=fresh,
                invalidated_tags=tags,
                request_id=request.state.request_id,
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        evicted = cache.invalidate_tags(tags)
        return {"batch": fresh, "invalidated_tags": tags, "invalidated_entries": evicted}

    @app.get("/api/v1/orders/summary")
    def orders_summary(response: Response) -> dict[str, Any]:
        cache_key = "orders:summary"

        def _load() -> dict[str, Any]:
            conn = connect_db(cfg)
            try:
                by_status = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT status, COUNT(*) AS order_count, ROUND(SUM(metres_ordered), 1) AS total_metres
                        FROM buyer_orders
                        GROUP BY status
                        ORDER BY total_metres DESC
                        """
                    ).fetchall()
                ]
                top_buyers = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT buyer_name, COUNT(*) AS order_count, ROUND(SUM(metres_ordered), 1) AS total_metres
                        FROM buyer_orders
                        GROUP BY buyer_name
                        ORDER BY total_metres DESC
                        LIMIT 10
                        """
                    ).fetchall()
                ]
                return {"by_status": by_status, "top_buyers": top_buyers}
            finally:
                conn.close()

        data, status = cache.get_or_load(cache_key, _load, tags=("orders",), ttl_seconds=90.0)
        response.headers["X-Cache"] = status
        response.headers["X-Cache-Key"] = cache_key
        return data

    @app.patch("/api/v1/orders/{order_id}")
    def update_order(
        request: Request,
        order_id: int,
        payload: OrderUpdatePayload,
        x_actor: str | None = Header(default=None),
        x_role: str | None = Header(default=None),
    ) -> dict[str, Any]:
        actor, role = _actor(x_actor, x_role)
        tags = ["orders", f"order:{order_id}", "dashboard"]
        conn = connect_db(cfg)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM buyer_orders WHERE id = ?", (order_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"Order {order_id} not found.")
            prev = dict(row)
            conn.execute(
                "UPDATE buyer_orders SET status = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (payload.status, utc_now_iso(), order_id),
            )
            fresh = dict(conn.execute("SELECT * FROM buyer_orders WHERE id = ?", (order_id,)).fetchone())
            record_audit(
                conn,
                entity_type="buyer_order",
                entity_id=order_id,
                action="DISPATCH" if payload.status == "dispatched" else "UPDATE",
                actor_username=actor,
                actor_role=role,
                previous_value=prev,
                new_value=fresh,
                invalidated_tags=tags,
                request_id=request.state.request_id,
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        evicted = cache.invalidate_tags(tags)
        return {"order": fresh, "invalidated_tags": tags, "invalidated_entries": evicted}

    @app.get("/api/v1/audit-logs")
    def list_audit_logs(
        entity_type: str | None = Query(default=None),
        entity_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        conn = connect_db(cfg)
        try:
            clauses, params = [], []
            if entity_type:
                clauses.append("entity_type = ?")
                params.append(entity_type)
            if entity_id:
                clauses.append("entity_id = ?")
                params.append(entity_id)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where} ORDER BY changed_at DESC, id DESC LIMIT ?",
                tuple(params + [limit]),
            ).fetchall()
            items = []
            for r in rows:
                items.append(
                    {
                        "id": int(r["id"]),
                        "entity_type": r["entity_type"],
                        "entity_id": r["entity_id"],
                        "action": r["action"],
                        "actor": {"username": r["actor_username"], "role": r["actor_role"]},
                        "changed_at": r["changed_at"],
                        "previous_value": json.loads(r["previous_value"]) if r["previous_value"] else None,
                        "new_value": json.loads(r["new_value"]) if r["new_value"] else None,
                        "changed_fields": json.loads(r["changed_fields"]),
                        "invalidated_tags": json.loads(r["invalidated_tags"]),
                        "request_id": r["request_id"],
                    }
                )
            return {"count": len(items), "items": items}
        finally:
            conn.close()

    return app


app = create_app()
