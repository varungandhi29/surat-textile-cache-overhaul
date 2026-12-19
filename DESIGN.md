# Design Document — SuratWeave Mills Caching Layer Overhaul

**Client:** Textile Manufacturing Unit, Surat (Gujarat)  
**Stage:** 3 · System Design & Performance  
**Objective:** Eliminate latency spikes and database saturation on the manufacturing unit's most-used screens (Production Floor Dashboard, Loom Utilization Grid, Fabric Roll & Dyeing Batch Inventory, and Buyer Dispatch Queue) with **strict cache invalidation (zero stale data)**, **stampede protection**, and **100% immutable auditability** on every state change.

---

## 1. Problem Analysis

Shop-floor supervisors, dyeing masters, and dispatch managers hit 4 read-heavy screens (~92% reads, ~8% writes) throughout each shift change:

1. **Production Floor Dashboard** (`GET /api/v1/dashboard/summary`): Scans production logs across 120 looms, aggregates metres woven by shift/fabric, calculates defect rate, active dyeing count, and pending dispatch backlog.
2. **Loom Utilization Grid** (`GET /api/v1/looms`): Real-time status, RPM, efficiency, and operator view across all looms with filter combinations.
3. **Fabric Roll & Dyeing Batch Inventory** (`GET /api/v1/inventory/batches`): Multi-filter queries across thousands of fabric batches (`polyester`, `georgette`, `chiffon`, `silk`, `cotton`) and processing stages (`grey`, `dyeing`, `printing`, `finishing`, `ready`).
4. **Buyer Dispatch & Order Queue** (`GET /api/v1/orders/summary`): Aggregated metres committed, pending, and dispatched across Surat wholesale buyers.

Without caching, every page reload forces repetitive SQL aggregations and table scans, causing tail latency (`p95`) to explode when shift supervisors refresh simultaneously.

---

## 2. Architecture Diagram

```mermaid
flowchart LR
    Client["Shop Floor UI / Dispatch / QA"] --> API["FastAPI Gateway\n(X-Cache: HIT | MISS | BYPASS)"]
    API --> Cache["Cache Layer (CacheManager)\n• Cache-Aside + Read-Through\n• Singleflight Coalescing\n• Tag-Versioned Invalidation\n• Jittered TTL + LRU Eviction"]
    Cache --> Mem["In-Memory Backend\n(Default: OrderedDict LRU + RLock)"]
    Cache -. "Pluggable adapter" .-> Redis["Redis Backend\n(Optional: REDIS_URL + fallback)"]
    API --> Write["Mutation Service\n(Loom / Batch / Order updates)"]
    Write --> DB[("SQLite (WAL Mode)\nDomain Tables + Immutable audit_logs")]
    Cache -- "On MISS (singleflight winner)" --> DB
    Write -- "After DB COMMIT:\ninvalidate_tags(...) +\nwrite audit_logs" --> Cache
```

### Request Flow
- **Read (`GET`):**
  1. Build deterministic canonical key (e.g., `batches:fabric=georgette:stage=dyeing:limit=50`).
  2. Check cache. On `HIT` (unexpired), return immediately with `X-Cache: HIT`.
  3. On `MISS`, acquire a **per-key singleflight lock** so if 50 supervisors request an expired dashboard key simultaneously, **only 1 request queries the database** while the remaining 49 wait briefly and share the freshly computed result (`coalesced_requests`).
  4. Store payload with **jittered TTL** (`base_ttl ± 15%`) and bind it to semantic **tags** (`dashboard`, `looms`, `batches`, `orders`).
- **Write (`POST` / `PATCH` / `DELETE`):**
  1. Execute `BEGIN IMMEDIATE` transaction in SQLite.
  2. Capture `previous_value` JSON snapshot, apply mutation (with optimistic `version` check), capture `new_value` JSON snapshot.
  3. Compute affected `invalidated_tags` and insert immutable row into `audit_logs` (`actor`, `changed_at`, `previous_value`, `new_value`, `changed_fields`, `invalidated_tags`, `request_id`).
  4. `COMMIT` database transaction.
  5. **Post-commit invalidation:** Delete all cached entries carrying any affected tag (or bump tag version in Redis/distributed mode) so no concurrent reader ever caches pre-commit stale data.

---

## 3. Cache Invalidation Strategy

We use **deterministic event-driven tag invalidation** combined with **jittered safety TTLs** (belt-and-suspenders):

| Mutation Event | Affected Entity | Tags Invalidated Immediately | Screens Refreshed | Safety TTL |
| :--- | :--- | :--- | :--- | :--- |
| Update loom status / RPM / efficiency | `looms` | `looms`, `loom:{id}`, `dashboard` | Loom Grid, Loom Detail, Production Dashboard | 60s (±15%) |
| Create dyeing/fabric batch | `fabric_batches` | `batches`, `dashboard` | Batch List, Production Dashboard | 60s (±15%) |
| Update batch stage / metres / defects | `fabric_batches` | `batches`, `batch:{id}`, `dashboard` | Batch List, Batch Detail, Production Dashboard | 60s (±15%) |
| Update buyer order status / dispatch | `buyer_orders` | `orders`, `order:{id}`, `dashboard` | Order Queue, Order Detail, Production Dashboard | 90s (±15%) |

### Why Post-Commit Invalidation (Never Pre-Commit)?
- If you invalidate *before* committing, a concurrent reader arriving during the commit window gets a cache miss, reads the **old** uncommitted/pre-commit row, and writes **stale data** back into the cache until TTL expires.
- Invalidating *after* `COMMIT` guarantees the DB already reflects the new state; even better, every entry records its **tag generation token** at fetch-start so an in-flight slow reader started *before* a mutation cannot repopulate the cache with stale data after the mutation invalidates the tag! (Generation-guarded `set_if_generation_current`.)

---

## 4. Trade-Offs Considered

| Decision | Option A | Option B | Choice & Rationale |
| :--- | :--- | :--- | :--- |
| **Cache Pattern** | **Cache-Aside + Post-Commit Invalidation** | Write-Through / Write-Behind | **Cache-Aside + Post-Commit Invalidation** — avoids caching cold/unqueried write paths, keeps DB as single source of truth, and prevents dirty data on failed commits. Write-behind risks data loss on crash (unacceptable for mill inventory & dispatch). |
| **Backend** | **In-Memory LRU (single node)** | **Redis (multi-node)** | **Protocol-based abstraction with In-Memory default + Redis adapter** — single Surat ERP node runs at sub-millisecond in-memory speed with zero external infra dependency, while scaling horizontally simply requires setting `CACHE_BACKEND=redis` and `REDIS_URL`. |
| **Invalidation** | **TTL-only** | **Event/Tag-based + Safety TTL** | **Tag-based + Safety TTL** — TTL-only serves stale loom/dispatch statuses (e.g., showing a stopped loom as running). Tag invalidation ensures immediate consistency while jittered TTL bounds memory and protects against missed external writes. |
| **Stampede Defense** | None (all misses hit DB) | **Singleflight + Jittered TTL** | **Singleflight + Jittered TTL** — prevents synchronized shift-change expiration spikes from saturating SQLite/PostgreSQL. |
| **Stale Fill Race** | Blind `cache.set(k, v)` | **Generation-guarded write** | **Generation-guarded write** — each tag holds a monotonic integer generation counter. A read captures generations before querying DB; if any tag mutated while the query ran, the result is returned to the caller but NOT cached, eliminating the classic read-write invalidation race. |

---

## 5. Immutable Auditability (Special Constraint)

Every state change (`CREATE`, `UPDATE`, `DISPATCH`, `STAGE_CHANGE`) writes inside the same DB transaction to `audit_logs`:
- **Who:** `actor_username` + `actor_role` (from `X-Actor` / auth context, required on mutations)
- **When:** `changed_at` (ISO-8601 UTC)
- **What changed:** `previous_value` (full JSON before mutation), `new_value` (full JSON after mutation), `changed_fields`
- **Cache impact:** `invalidated_tags` + `invalidated_keys_count` (recorded on audit trail & surfaced via `/api/v1/audit-logs`)
- **Tamper resistance:** SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers raise `ABORT` on any attempt to alter or delete audit records.

---

## 6. Verification & Measurement Plan

1. **Zero-Stale-Data Test Suite (`pytest`):**
   - `MISS → HIT → PATCH → MISS (fresh) → HIT` verification across all 4 screens.
   - Targeted tag isolation (updating a loom must NOT evict unrelated `orders` cache entries).
   - Generation-guard race test (slow read started before mutation cannot poison cache afterward).
   - Singleflight stampede test (25 concurrent threads on expired hot key invoke DB aggregator exactly once).
   - Immutable audit log verification (actor, timestamp, previous_value, DB trigger blocking UPDATE/DELETE).
2. **Before/After `k6` Load Test (`loadtest/loadtest.js`):**
   - Identical VU profile (20 concurrent VUs mixing dashboard, looms, batches, orders, and periodic live mutations) executed against `CACHE_ENABLED=false` (BEFORE) and `CACHE_ENABLED=true` (AFTER).
   - Full results saved to `docs/load-test-results.md`, `docs/k6-before.json`, `docs/k6-after.json`, and `docs/load-test-comparison.png`.
