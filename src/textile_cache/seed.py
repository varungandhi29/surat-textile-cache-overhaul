"""Seed realistic Surat textile manufacturing unit data."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from .config import Settings
from .db import connect_db, init_schema, utc_now_iso

FABRICS = ("polyester", "georgette", "chiffon", "silk", "cotton")
STAGES = ("grey", "dyeing", "printing", "finishing", "ready")
SHEDS = ("Shed-A (Pandesara)", "Shed-B (Sachin)", "Shed-C (Hazira)", "Shed-D (Kadodara)")
ZONES = ("Z1-Grey", "Z2-DyeHouse", "Z3-PrintFloor", "Z4-Dispatch")
BUYERS = (
    "Surat Textile House",
    "Ring Road Silks",
    "Patel Saree Exports",
    "Shree Ganesh Fabrics",
    "Navsari Weave Co.",
    "Kashiwala Fashion Hub",
    "Daman Garments Ltd.",
    "Bharuch Apparel Mart",
)
OPERATORS = (
    "Ramesh Patel",
    "Mahesh Solanki",
    "Dinesh Chauhan",
    "Kiran Parmar",
    "Suresh Gohil",
    "Vijay Rathod",
    "Bharat Makwana",
    "Ashok Jadeja",
)


def seed_database(
    settings: Settings | None = None,
    *,
    looms_count: int = 120,
    logs_count: int = 60_000,
    batches_count: int = 2_500,
    orders_count: int = 1_200,
) -> None:
    cfg = settings or Settings()
    init_schema(cfg)
    conn = connect_db(cfg)
    try:
        existing = int(conn.execute("SELECT COUNT(*) FROM looms").fetchone()[0])
        if existing >= looms_count:
            print(f"Database already seeded ({existing} looms); skipping.")
            return

        rng = random.Random(2027)
        now_iso = utc_now_iso()
        base_dt = datetime(2026, 12, 18, 22, 0, 0, tzinfo=timezone.utc)

        conn.execute("BEGIN")
        looms = []
        for i in range(1, looms_count + 1):
            status = rng.choices(["running", "idle", "maintenance"], weights=[0.78, 0.14, 0.08])[0]
            rpm = rng.randint(520, 860) if status == "running" else 0
            eff = round(rng.uniform(76.0, 96.5), 1) if status == "running" else 0.0
            looms.append(
                (
                    f"LM-{i:03d}",
                    SHEDS[i % len(SHEDS)],
                    FABRICS[i % len(FABRICS)],
                    status,
                    rpm,
                    eff,
                    OPERATORS[i % len(OPERATORS)],
                    now_iso,
                    0,
                )
            )
        conn.executemany(
            """
            INSERT INTO looms (code, shed, fabric_type, status, rpm, efficiency_pct, operator_name, updated_at, version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            looms,
        )

        # Heavy production log table so uncached dashboard aggregations perform real CPU/IO work.
        shifts = ("morning", "evening", "night")
        logs_batch = []
        for i in range(logs_count):
            loom_id = (i % looms_count) + 1
            fabric = FABRICS[loom_id % len(FABRICS)]
            metres = round(rng.uniform(45.0, 210.0), 2)
            defects = round(metres * rng.uniform(0.005, 0.038), 2)
            rec_iso = (base_dt - timedelta(minutes=rng.randint(0, 60 * 24 * 60))).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
            logs_batch.append((loom_id, shifts[i % 3], fabric, metres, defects, rec_iso))
            if len(logs_batch) >= 10_000:
                conn.executemany(
                    """
                    INSERT INTO production_logs (loom_id, shift, fabric_type, metres_woven, defect_metres, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    logs_batch,
                )
                logs_batch.clear()
        if logs_batch:
            conn.executemany(
                """
                INSERT INTO production_logs (loom_id, shift, fabric_type, metres_woven, defect_metres, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                logs_batch,
            )

        batches = []
        for i in range(1, batches_count + 1):
            batches.append(
                (
                    f"BT-{i:05d}",
                    FABRICS[i % len(FABRICS)],
                    STAGES[i % len(STAGES)],
                    ZONES[i % len(ZONES)],
                    round(rng.uniform(250.0, 4800.0), 1),
                    round(rng.uniform(0.4, 3.9), 2),
                    now_iso,
                    0,
                )
            )
        conn.executemany(
            """
            INSERT INTO fabric_batches (batch_code, fabric_type, stage, warehouse_zone, metres_qty, defect_rate_pct, updated_at, version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            batches,
        )

        orders = []
        order_statuses = ("pending", "in_production", "dispatched", "cancelled")
        for i in range(1, orders_count + 1):
            orders.append(
                (
                    f"PO-{i:05d}",
                    BUYERS[i % len(BUYERS)],
                    FABRICS[i % len(FABRICS)],
                    round(rng.uniform(600.0, 12000.0), 1),
                    rng.choices(order_statuses, weights=[0.28, 0.36, 0.30, 0.06])[0],
                    now_iso,
                    0,
                )
            )
        conn.executemany(
            """
            INSERT INTO buyer_orders (order_code, buyer_name, fabric_type, metres_ordered, status, updated_at, version)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            orders,
        )
        conn.execute("COMMIT")
        conn.execute("ANALYZE;")
        print(
            f"Seeded SuratWeave Mills DB: {looms_count} looms, {logs_count:,} production logs, "
            f"{batches_count:,} batches, {orders_count:,} buyer orders."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    seed_database()
