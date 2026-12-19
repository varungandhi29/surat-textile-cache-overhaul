"""Generate a polished executive PDF design document (docs/DESIGN.pdf)."""

from __future__ import annotations

import json
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

PROJECT = Path(r"C:\Users\DELL\Desktop\Internship\surat-textile-cache-overhaul")
DOCS = PROJECT / "docs"


def main() -> None:
    pdf_path = DOCS / "DESIGN.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=1.8 * cm,
        rightMargin=1.8 * cm,
        topMargin=1.6 * cm,
        bottomMargin=1.6 * cm,
        title="SuratWeave Mills — Caching Layer Overhaul Design Document",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("TitleCustom", parent=styles["Title"], textColor=colors.HexColor("#0f172a"), fontSize=20, spaceAfter=6)
    sub_style = ParagraphStyle("Sub", parent=styles["Normal"], textColor=colors.HexColor("#475569"), fontSize=10, spaceAfter=14)
    h2 = ParagraphStyle("H2", parent=styles["Heading2"], textColor=colors.HexColor("#0369a1"), fontSize=13, spaceBefore=12, spaceAfter=6)
    body = ParagraphStyle("Body", parent=styles["Normal"], fontSize=9.5, leading=13.5, spaceAfter=6, textColor=colors.HexColor("#1e293b"))

    story = [
        Paragraph("SuratWeave Mills — Caching Layer Overhaul", title_style),
        Paragraph("Stage 3 · System Design &amp; Performance · Textile Manufacturing Unit, Surat (Gujarat)", sub_style),
        Paragraph("1. Problem Statement &amp; Architecture", h2),
        Paragraph(
            "Shop-floor supervisors, dyeing masters, and dispatch managers reload four read-heavy screens (~98% reads, ~2% live mutations): "
            "<b>Production Floor Dashboard</b> (heavy multi-table aggregation across 60,000 production logs), "
            "<b>Loom Utilization Grid</b> (120 looms), <b>Fabric Roll &amp; Dyeing Batches</b> (2,500 batches), and "
            "<b>Buyer Dispatch Queue</b> (1,200 orders). We interpose a pluggable <b>Cache-Aside + Singleflight + Tag-Invalidated</b> "
            "layer with an in-memory LRU+TTL default backend and a drop-in Redis adapter.",
            body,
        ),
    ]

    # Simple vector architecture flow table (renders crisply in PDF without external rasterizer)
    arch_data = [
        ["Shop-Floor UI\n(Dashboard / Looms /\nBatches / Orders)", "-->", "FastAPI Gateway\n(X-Cache: HIT/MISS/\nCOALESCE/BYPASS)", "-->", "CacheManager\nSingleflight + Tag\nGeneration Guard", "-->", "In-Memory LRU+TTL\n(or Redis Adapter)"],
        ["", "", "Mutation Service\n(PATCH/POST)", "-->", "SQLite (WAL)\n+ Immutable audit_logs", "-->", "Post-Commit:\ninvalidate_tags()"],
    ]
    arch_table = Table(arch_data, colWidths=[3.1 * cm, 0.7 * cm, 3.2 * cm, 0.7 * cm, 3.4 * cm, 0.7 * cm, 3.2 * cm])
    arch_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#e0f2fe")),
                ("BACKGROUND", (2, 0), (2, 0), colors.HexColor("#dbeafe")),
                ("BACKGROUND", (4, 0), (4, 0), colors.HexColor("#dcfce7")),
                ("BACKGROUND", (6, 0), (6, 0), colors.HexColor("#fef9c3")),
                ("BACKGROUND", (2, 1), (2, 1), colors.HexColor("#fee2e2")),
                ("BACKGROUND", (4, 1), (4, 1), colors.HexColor("#f1f5f9")),
                ("BACKGROUND", (6, 1), (6, 1), colors.HexColor("#dcfce7")),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.4),
                ("GRID", (0, 0), (0, 0), 0.6, colors.HexColor("#0284c7")),
                ("GRID", (2, 0), (2, 0), 0.6, colors.HexColor("#2563eb")),
                ("GRID", (4, 0), (4, 0), 0.6, colors.HexColor("#16a34a")),
                ("GRID", (6, 0), (6, 0), 0.6, colors.HexColor("#ca8a04")),
                ("GRID", (2, 1), (2, 1), 0.6, colors.HexColor("#dc2626")),
                ("GRID", (4, 1), (4, 1), 0.6, colors.HexColor("#475569")),
                ("GRID", (6, 1), (6, 1), 0.6, colors.HexColor("#16a34a")),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    story.append(arch_table)
    story.append(Spacer(1, 10))

    story.append(Paragraph("2. Cache Invalidation Strategy (Zero Stale Data)", h2))
    inv_data = [
        ["Mutation Event", "Invalidated Tags", "Screens Refreshed", "Safety TTL"],
        ["Update loom status / RPM / efficiency", "looms, loom:{id}, dashboard", "Loom Grid, Detail, Dashboard", "60s (+/-15%)"],
        ["Create fabric / dyeing batch", "batches, dashboard", "Batch List, Dashboard", "60s (+/-15%)"],
        ["Update batch stage / metres / defects", "batches, batch:{id}, dashboard", "Batch List, Detail, Dashboard", "60s (+/-15%)"],
        ["Update buyer order status / dispatch", "orders, order:{id}, dashboard", "Order Queue, Detail, Dashboard", "90s (+/-15%)"],
    ]
    inv_table = Table(inv_data, colWidths=[4.8 * cm, 4.3 * cm, 4.1 * cm, 2.3 * cm])
    inv_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(inv_table)
    story.append(Spacer(1, 6))
    story.append(
        Paragraph(
            "<b>Race-free guarantee:</b> Invalidation always runs <i>after</i> database COMMIT. Each tag carries a monotonic generation counter; "
            "a read captures generations before querying the DB and calls <code>set_if_current()</code> so an in-flight slow reader started "
            "before a mutation cannot repopulate the cache with stale data.",
            body,
        )
    )

    story.append(Paragraph("3. Key Engineering Trade-Offs", h2))
    trade_data = [
        ["Decision", "Chosen Approach", "Rejected Alternative &amp; Why"],
        ["Write Pattern", "Cache-Aside + Post-Commit Invalidation", "Write-Behind risks losing mill inventory on crash; Write-Through caches cold writes."],
        ["Backend", "In-Memory LRU default + Redis Adapter", "Pure Redis adds infra dependency for a single node; Protocol enables instant horizontal scaling."],
        ["Invalidation", "Tag-Based + Jittered Safety TTL", "TTL-only serves stale loom/dispatch statuses between expirations."],
        ["Stampede", "Singleflight Coalescing + Jitter", "Unprotected misses allow shift-change thundering herds to saturate SQLite/Postgres."],
    ]
    trade_table = Table(trade_data, colWidths=[2.8 * cm, 4.9 * cm, 7.8 * cm])
    trade_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(trade_table)

    story.append(Paragraph("4. Immutable Audit Trail", h2))
    story.append(
        Paragraph(
            "Every mutation atomically writes to <b>audit_logs</b> in the same transaction: "
            "<b>who</b> (actor username + role), <b>when</b> (ISO-8601 UTC), <b>previous_value</b> (JSON snapshot), "
            "<b>new_value</b>, <b>changed_fields</b>, <b>invalidated_tags</b>, and <b>request_id</b>. "
            "SQLite BEFORE UPDATE and BEFORE DELETE triggers block tampering even via direct SQL.",
            body,
        )
    )

    chart_path = DOCS / "load-test-comparison.png"
    before_json = DOCS / "k6-before.json"
    after_json = DOCS / "k6-after.json"
    if chart_path.exists() and before_json.exists() and after_json.exists():
        b = json.loads(before_json.read_text(encoding="utf-8"))["metrics"]
        a = json.loads(after_json.read_text(encoding="utf-8"))["metrics"]
        story.append(Paragraph("5. k6 Before / After Load-Test Results", h2))
        perf_data = [
            ["Metric", "Before (Uncached)", "After (Cached)", "Speedup / Gain"],
            ["Throughput (req/s)", f"{b['http_reqs']['rate']:.2f}", f"{a['http_reqs']['rate']:.2f}", f"{a['http_reqs']['rate']/max(b['http_reqs']['rate'],0.01):.2f}x"],
            ["Avg Latency (ms)", f"{b['http_req_duration']['avg']:.2f}", f"{a['http_req_duration']['avg']:.2f}", f"{b['http_req_duration']['avg']/max(a['http_req_duration']['avg'],0.01):.2f}x faster"],
            ["Median Latency (ms)", f"{b['http_req_duration']['med']:.2f}", f"{a['http_req_duration']['med']:.2f}", f"{b['http_req_duration']['med']/max(a['http_req_duration']['med'],0.01):.2f}x faster"],
            ["p95 Latency (ms)", f"{b['http_req_duration']['p(95)']:.2f}", f"{a['http_req_duration']['p(95)']:.2f}", f"{b['http_req_duration']['p(95)']/max(a['http_req_duration']['p(95)'],0.01):.2f}x faster"],
        ]
        perf_table = Table(perf_data, colWidths=[4.5 * cm, 3.8 * cm, 3.8 * cm, 3.4 * cm])
        perf_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0369a1")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f0f9ff")]),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(perf_table)
        story.append(Spacer(1, 10))
        story.append(Image(str(chart_path), width=16.5 * cm, height=6.6 * cm))

    doc.build(story)
    print(f"Generated {pdf_path} ({round(pdf_path.stat().st_size / 1024, 1)} KB)")


if __name__ == "__main__":
    main()
