"""Run genuine k6 BEFORE (uncached) vs AFTER (cached) load tests and plot comparison."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

PROJECT = Path(r"C:\Users\DELL\Desktop\Internship\surat-textile-cache-overhaul")
SCRATCH = Path(r"C:\Users\DELL\.gemini\antigravity\brain\6af449df-98f7-4bf9-baee-7775b9acaa07\scratch")
K6_EXE = SCRATCH / "k6" / "k6-v2.4.0-windows-amd64" / "k6.exe"
DOCS = PROJECT / "docs"
PORT = 8780
BASE = f"http://127.0.0.1:{PORT}"


def wait_for_server() -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"{BASE}/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("Server failed to become ready")


def run_phase(label: str, cache_enabled: bool) -> tuple[dict, dict]:
    db_copy = SCRATCH / f"k6_{label}.db"
    shutil.copy2(PROJECT / "data" / "surat_textile.db", db_copy)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT / "src")
    env["TEXTILE_DB_PATH"] = str(db_copy)
    env["CACHE_ENABLED"] = "true" if cache_enabled else "false"
    env["CACHE_BACKEND"] = "memory"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "textile_cache.app:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=str(PROJECT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for_server()
        summary_json = DOCS / f"k6-{label}.json"
        txt_out = DOCS / f"k6-{label}.txt"
        print(f"Running k6 phase: {label.upper()} (CACHE_ENABLED={env['CACHE_ENABLED']})...")
        res = subprocess.run(
            [
                str(K6_EXE),
                "run",
                "--summary-export",
                str(summary_json),
                "-e",
                f"BASE_URL={BASE}",
                str(PROJECT / "loadtest" / "loadtest.js"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        txt_out.write_text(res.stdout, encoding="utf-8")
        with urllib.request.urlopen(f"{BASE}/api/v1/cache/stats", timeout=5) as r:
            cache_stats = json.loads(r.read().decode("utf-8"))
        summary = json.loads(summary_json.read_text(encoding="utf-8"))
        return summary, cache_stats
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        time.sleep(0.5)


def extract_metrics(summary: dict) -> dict[str, float]:
    m = summary["metrics"]
    dur = m["http_req_duration"]
    reqs = m["http_reqs"]
    fails = m["http_req_failed"]
    return {
        "total_reqs": float(reqs["count"]),
        "rps": round(float(reqs["rate"]), 2),
        "avg_ms": round(float(dur["avg"]), 2),
        "med_ms": round(float(dur["med"]), 2),
        "p90_ms": round(float(dur["p(90)"]), 2),
        "p95_ms": round(float(dur["p(95)"]), 2),
        "max_ms": round(float(dur["max"]), 2),
        "fail_rate": round(float(fails["value"]) * 100.0, 2),
    }


def make_chart(before: dict[str, float], after: dict[str, float], stats_after: dict) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.6), dpi=180)
    fig.patch.set_facecolor("#0f172a")

    # Left: Latency comparison
    ax1 = axes[0]
    ax1.set_facecolor("#1e293b")
    labels = ["Avg", "Median", "p90", "p95"]
    b_vals = [before["avg_ms"], before["med_ms"], before["p90_ms"], before["p95_ms"]]
    a_vals = [after["avg_ms"], after["med_ms"], after["p90_ms"], after["p95_ms"]]
    x = range(len(labels))
    w = 0.36
    bars1 = ax1.bar([i - w / 2 for i in x], b_vals, w, label="Before (Uncached)", color="#f87171")
    bars2 = ax1.bar([i + w / 2 for i in x], a_vals, w, label="After (Cached)", color="#34d399")
    ax1.set_title("HTTP Latency (ms) — Lower is Better", color="#f8fafc", fontsize=12, fontweight="bold", pad=12)
    ax1.set_xticks(list(x))
    ax1.set_xticklabels(labels, color="#cbd5e1")
    ax1.tick_params(axis="y", colors="#94a3b8")
    ax1.grid(axis="y", color="#334155", linestyle="--", linewidth=0.6)
    ax1.legend(facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0")
    for bar in list(bars1) + list(bars2):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + max(b_vals) * 0.02, f"{h:.1f}", ha="center", va="bottom", color="#e2e8f0", fontsize=8)

    # Right: Throughput + Hit Ratio callout
    ax2 = axes[1]
    ax2.set_facecolor("#1e293b")
    tp_bars = ax2.bar(["Before\n(Uncached)", "After\n(Cached)"], [before["rps"], after["rps"]], color=["#f87171", "#38bdf8"], width=0.5)
    ax2.set_title("Throughput (Requests / sec) — Higher is Better", color="#f8fafc", fontsize=12, fontweight="bold", pad=12)
    ax2.tick_params(axis="x", colors="#cbd5e1")
    ax2.tick_params(axis="y", colors="#94a3b8")
    ax2.grid(axis="y", color="#334155", linestyle="--", linewidth=0.6)
    for bar in tp_bars:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + max(before["rps"], after["rps"]) * 0.025, f"{h:.1f} rps", ha="center", va="bottom", color="#e2e8f0", fontsize=10, fontweight="bold")

    hit_pct = round(stats_after.get("hit_ratio", 0.0) * 100.0, 1)
    fig.suptitle(
        f"SuratWeave Mills — k6 Load Test (20 VUs, 60k prod logs)  ·  Cache Hit Ratio: {hit_pct}%",
        color="#f8fafc",
        fontsize=13,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0, 0, 1, 0.93])
    out = DOCS / "load-test-comparison.png"
    plt.savefig(out, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Saved {out}")


def main() -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    b_sum, b_stats = run_phase("before", cache_enabled=False)
    a_sum, a_stats = run_phase("after", cache_enabled=True)

    b = extract_metrics(b_sum)
    a = extract_metrics(a_sum)
    p95_speedup = round(b["p95_ms"] / a["p95_ms"], 2) if a["p95_ms"] > 0 else 0.0
    avg_speedup = round(b["avg_ms"] / a["avg_ms"], 2) if a["avg_ms"] > 0 else 0.0
    rps_gain = round(a["rps"] / b["rps"], 2) if b["rps"] > 0 else 0.0

    make_chart(b, a, a_stats)

    md = f"""# k6 Before / After Load-Test Results

**Tool:** Official Grafana `k6 v2.4.0` (`loadtest/loadtest.js`)  
**Profile:** Ramp 0 → 20 VUs (4s), hold 20 VUs (10s), ramp down (2s); mix of 45% dashboard, 23% looms, 18% dyeing batches, 12% orders summary, **2% live loom mutations** (triggering post-commit tag invalidation + immutable audit log writes).  
**Dataset:** 120 looms, **60,000 production logs**, 2,500 fabric dyeing batches, 1,200 buyer orders.

## Side-by-Side Comparison

| Metric | Before (Uncached) | After (Cached) | Improvement |
| :--- | ---: | ---: | :--- |
| Total Requests | {int(b['total_reqs'])} | {int(a['total_reqs'])} | **+{int(a['total_reqs'] - b['total_reqs'])}** |
| Throughput (req/s) | {b['rps']:.2f} | {a['rps']:.2f} | **{rps_gain:.2f}x** |
| Avg Latency (ms) | {b['avg_ms']:.2f} | {a['avg_ms']:.2f} | **{avg_speedup:.2f}x faster** |
| Median Latency (ms) | {b['med_ms']:.2f} | {a['med_ms']:.2f} | **{round(b['med_ms']/max(a['med_ms'],0.01), 2):.2f}x faster** |
| p90 Latency (ms) | {b['p90_ms']:.2f} | {a['p90_ms']:.2f} | **{round(b['p90_ms']/max(a['p90_ms'],0.01), 2):.2f}x faster** |
| **p95 Latency (ms)** | **{b['p95_ms']:.2f}** | **{a['p95_ms']:.2f}** | **{p95_speedup:.2f}x faster** |
| Max Latency (ms) | {b['max_ms']:.2f} | {a['max_ms']:.2f} | - |
| Error Rate | {b['fail_rate']:.2f}% | {a['fail_rate']:.2f}% | - |

## Cache Telemetry (After Phase)

```json
{json.dumps(a_stats, indent=2)}
```

![k6 Before vs After Comparison](load-test-comparison.png)

## Raw Files

- [k6-before.json](k6-before.json) / [k6-before.txt](k6-before.txt)
- [k6-after.json](k6-after.json) / [k6-after.txt](k6-after.txt)
"""
    (DOCS / "load-test-results.md").write_text(md, encoding="utf-8")
    print("BEFORE:", b)
    print("AFTER:", a)
    print("CACHE STATS:", a_stats)
    print(f"p95 speedup: {p95_speedup}x | avg speedup: {avg_speedup}x | throughput gain: {rps_gain}x")


if __name__ == "__main__":
    main()
