# k6 Before / After Load-Test Results

**Tool:** Official Grafana `k6 v2.4.0` (`loadtest/loadtest.js`)  
**Profile:** Ramp 0 → 20 VUs (4s), hold 20 VUs (10s), ramp down (2s); mix of 45% dashboard, 23% looms, 18% dyeing batches, 12% orders summary, **2% live loom mutations** (triggering post-commit tag invalidation + immutable audit log writes).  
**Dataset:** 120 looms, **60,000 production logs**, 2,500 fabric dyeing batches, 1,200 buyer orders.

## Side-by-Side Comparison

| Metric | Before (Uncached) | After (Cached) | Improvement |
| :--- | ---: | ---: | :--- |
| Total Requests | 250 | 1980 | **+1730** |
| Throughput (req/s) | 14.99 | 122.98 | **8.20x** |
| Avg Latency (ms) | 1087.77 | 82.79 | **13.14x faster** |
| Median Latency (ms) | 17.09 | 13.03 | **1.31x faster** |
| p90 Latency (ms) | 3457.07 | 318.56 | **10.85x faster** |
| **p95 Latency (ms)** | **3776.39** | **346.90** | **10.89x faster** |
| Max Latency (ms) | 5494.75 | 483.53 | - |
| Error Rate | 0.00% | 0.00% | - |

## Cache Telemetry (After Phase)

```json
{
  "backend": "memory",
  "entries": 4,
  "max_entries": 1024,
  "hits": 1331,
  "misses": 612,
  "hit_ratio": 0.685,
  "evictions": 0,
  "invalidations": 41,
  "stale_fills_prevented": 21,
  "tracked_tags": 4,
  "enabled": true,
  "coalesced_requests": 546,
  "bypasses": 0
}
```

![k6 Before vs After Comparison](load-test-comparison.png)

## Raw Files

- [k6-before.json](k6-before.json) / [k6-before.txt](k6-before.txt)
- [k6-after.json](k6-after.json) / [k6-after.txt](k6-after.txt)
