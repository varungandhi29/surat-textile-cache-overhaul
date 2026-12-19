# SuratWeave Mills — Caching Layer Overhaul

Caching layer overhaul for a **textile manufacturing unit in Surat (Gujarat)** designed to speed up its four most-used operational screens (Production Floor Dashboard, Loom Utilization Grid, Fabric Roll & Dyeing Batches, Buyer Dispatch Queue) with **zero stale data**, **stampede protection**, a **pluggable Redis adapter**, and **tamper-evident audit logging** on every state change.

- **Design Document (Markdown):** [DESIGN.md](DESIGN.md)
- **Design Document (PDF):** [docs/DESIGN.pdf](docs/DESIGN.pdf)
- **k6 Load-Test Report:** [docs/load-test-results.md](docs/load-test-results.md)
- **Before/After Chart:** [docs/load-test-comparison.png](docs/load-test-comparison.png)

---

## Architecture Highlights

- **Cache-Aside + Post-Commit Tag Invalidation:** Invalidates affected screen tags (`dashboard`, `looms`, `batches`, `orders`) strictly *after* DB `COMMIT` so no concurrent reader ever caches uncommitted/old data.
- **Generation-Guarded Writes (`set_if_current`):** Each tag carries a monotonic generation counter. Slow in-flight reads started before a mutation return data to their caller but refuse to repopulate the cache with stale payloads.
- **Singleflight Request Coalescing:** When a hot dashboard key expires during a shift change, 25+ concurrent requests coalesce into **1 DB query** instead of causing a thundering herd.
- **Pluggable Backend:** Thread-safe `InMemoryLRUCache` (LRU + jittered TTL) by default, plus a drop-in `RedisCacheBackend` (`CACHE_BACKEND=redis` + `REDIS_URL`) with graceful fallback.
- **Immutable Audit Trail:** Every mutation atomically writes `actor` (`username`, `role`), `changed_at` (UTC), `previous_value`, `new_value`, `changed_fields`, `invalidated_tags`, and `request_id` into `audit_logs`, protected by SQLite `BEFORE UPDATE` / `BEFORE DELETE` abort triggers.

---

## Setup & Run

```bash
# 1. Clone repository
git clone https://github.com/varungandhi29/surat-textile-cache-overhaul.git
cd surat-textile-cache-overhaul

# 2. Install dependencies
python -m pip install -e ".[dev]"

# 3. Seed realistic Surat textile unit data (120 looms, 60k prod logs, 2.5k batches, 1.2k orders)
PYTHONPATH=src python -m textile_cache.seed

# 4. Run API with caching enabled (default)
PYTHONPATH=src uvicorn textile_cache.app:app --reload --port 8000
# Or run uncached baseline for comparison:
CACHE_ENABLED=false PYTHONPATH=src uvicorn textile_cache.app:app --port 8000
```

Interactive OpenAPI docs: `http://127.0.0.1:8000/docs`

### Key Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/dashboard/summary` | Production floor KPIs & 60k-log shift/fabric aggregation (`X-Cache`) |
| `GET` | `/api/v1/looms` | Loom utilization grid (`?status=&fabric_type=`) |
| `PATCH` | `/api/v1/looms/{id}` | Update loom status/RPM/operator (audited + invalidates `looms`, `dashboard`) |
| `GET` | `/api/v1/inventory/batches` | Fabric roll & dyeing batch list (`?fabric_type=&stage=`) |
| `POST` | `/api/v1/inventory/batches` | Create batch (audited + invalidates `batches`, `dashboard`) |
| `PATCH` | `/api/v1/inventory/batches/{id}` | Update batch stage/metres (audited + invalidates `batches`, `dashboard`) |
| `GET` | `/api/v1/orders/summary` | Buyer dispatch & order queue summary |
| `PATCH` | `/api/v1/orders/{id}` | Update order status/dispatch (audited + invalidates `orders`, `dashboard`) |
| `GET` | `/api/v1/cache/stats` | Live hit/miss/ratio/coalesced/invalidation/eviction metrics |
| `GET` | `/api/v1/audit-logs` | Query tamper-evident state-change audit history |

---

## Testing & k6 Load Testing

```bash
# Run tests proving zero stale data, singleflight coalescing, generation guard, LRU/TTL & audit immutability
python -m pytest -v --tb=short

# Run official k6 BEFORE vs AFTER load test (requires k6 on PATH or edit scripts/run_k6_compare.py)
k6 run -e BASE_URL=http://127.0.0.1:8000 loadtest/loadtest.js
```

See [docs/load-test-results.md](docs/load-test-results.md) for full before/after numbers and raw `k6` JSON exports.
