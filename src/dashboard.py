"""Live interactive Help-Desk Analytics Dashboard backed by SQLite.

Usage:
    python src/dashboard.py                # serves on http://127.0.0.1:8501
    python src/dashboard.py --port 8501
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "clean" / "helpdesk.db"
REPORTS_DIR = PROJECT_ROOT / "reports"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _build_where(params: dict[str, list[str]]) -> tuple[str, list[object]]:
    clauses: list[str] = []
    args: list[object] = []

    def add_in(col: str, key: str) -> None:
        vals = [v for v in params.get(key, []) if v and v != "All"]
        if vals:
            placeholders = ",".join("?" for _ in vals)
            clauses.append(f"{col} IN ({placeholders})")
            args.extend(vals)

    add_in("f.created_month", "month")
    add_in("f.priority", "priority")
    add_in("f.category", "category")
    add_in("a.team", "team")
    add_in("f.channel", "channel")

    day_type = params.get("day_type", ["All"])[0]
    if day_type == "Weekday":
        clauses.append("f.is_weekend = 0")
    elif day_type == "Weekend":
        clauses.append("f.is_weekend = 1")

    reopen = params.get("reopen", ["All"])[0]
    if reopen == "Reopened":
        clauses.append("f.is_reopened = 1")
    elif reopen == "Not reopened":
        clauses.append("f.is_reopened = 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, args


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = idx - lo
    return round(sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac, 2)


def get_filters() -> dict[str, list[str]]:
    with _connect() as conn:
        months = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT created_month FROM fact_tickets ORDER BY created_month"
            )
        ]
        priorities = [
            r[0]
            for r in conn.execute(
                "SELECT priority FROM dim_priority ORDER BY priority_rank"
            )
        ]
        categories = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT category FROM fact_tickets ORDER BY category"
            )
        ]
        teams = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT team FROM dim_agent WHERE agent_id <> 'A000' ORDER BY team"
            )
        ]
        channels = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT channel FROM fact_tickets WHERE channel IS NOT NULL ORDER BY channel"
            )
        ]
    return {
        "months": months,
        "priorities": priorities,
        "categories": categories,
        "teams": teams,
        "channels": channels,
    }


def _read_csv_safe(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def get_dashboard_data(params: dict[str, list[str]]) -> dict[str, object]:
    where_sql, args = _build_where(params)
    join_sql = """
        FROM fact_tickets f
        JOIN dim_priority p ON p.priority = f.priority
        JOIN dim_agent a ON a.agent_id = f.agent_id
        JOIN dim_date d ON d.date_key = f.created_date
    """

    with _connect() as conn:
        # Headline counts & averages
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS total_tickets,
                   COALESCE(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0) AS closed_tickets,
                   COALESCE(SUM(f.is_open), 0) AS open_tickets,
                   ROUND(AVG(CASE WHEN f.is_open = 0 THEN f.resolution_hours END), 2) AS avg_resolution_hours,
                   COALESCE(SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END), 0) AS sla_breaches,
                   COALESCE(SUM(f.is_reopened), 0) AS reopened_all,
                   ROUND(AVG(f.satisfaction), 2) AS avg_satisfaction,
                   COUNT(f.satisfaction) AS satisfaction_responses,
                   COALESCE(SUM(f.is_weekend), 0) AS weekend_all
            {join_sql}
            {where_sql}
            """,
            args,
        ).fetchone()

        total = int(row["total_tickets"] or 0)
        closed = int(row["closed_tickets"] or 0)
        open_cnt = int(row["open_tickets"] or 0)
        breaches = int(row["sla_breaches"] or 0)
        breach_pct = round(100.0 * breaches / closed, 2) if closed else 0.0
        compliance_pct = round(100.0 - breach_pct, 2) if closed else 0.0

        res_vals = [
            float(r[0])
            for r in conn.execute(
                f"""
                SELECT f.resolution_hours
                {join_sql}
                {where_sql} {"AND" if where_sql else "WHERE"} f.is_open = 0 AND f.resolution_hours IS NOT NULL
                ORDER BY f.resolution_hours
                """,
                args,
            )
        ]

        kpis = {
            "total_tickets": total,
            "closed_tickets": closed,
            "open_tickets": open_cnt,
            "avg_resolution_hours": row["avg_resolution_hours"] or 0.0,
            "median_resolution_hours": _percentile(res_vals, 0.5) or 0.0,
            "p90_resolution_hours": _percentile(res_vals, 0.9) or 0.0,
            "sla_breaches": breaches,
            "sla_breach_pct": breach_pct,
            "sla_compliance_pct": compliance_pct,
            "reopen_rate_pct": round(100.0 * int(row["reopened_all"] or 0) / total, 2) if total else 0.0,
            "avg_satisfaction": row["avg_satisfaction"] or 0.0,
            "satisfaction_responses": int(row["satisfaction_responses"] or 0),
            "weekend_share_pct": round(100.0 * int(row["weekend_all"] or 0) / total, 2) if total else 0.0,
        }

        # By priority
        by_priority = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.priority, p.priority_rank, p.sla_hours,
                       COUNT(*) AS total_tickets,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0) AS closed_tickets,
                       COALESCE(SUM(f.is_open), 0) AS open_tickets,
                       ROUND(AVG(CASE WHEN f.is_open = 0 THEN f.resolution_hours END), 2) AS avg_resolution_hours,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END), 0) AS sla_breaches,
                       ROUND(100.0 * SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END) /
                             NULLIF(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0), 2) AS sla_breach_pct
                {join_sql}
                {where_sql}
                GROUP BY f.priority, p.priority_rank, p.sla_hours
                ORDER BY p.priority_rank
                """,
                args,
            )
        ]

        # By category
        by_category = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.category,
                       COUNT(*) AS total_tickets,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0) AS closed_tickets,
                       COALESCE(SUM(f.is_open), 0) AS open_tickets,
                       ROUND(AVG(CASE WHEN f.is_open = 0 THEN f.resolution_hours END), 2) AS avg_resolution_hours,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END), 0) AS sla_breaches,
                       ROUND(100.0 * SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END) /
                             NULLIF(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0), 2) AS sla_breach_pct
                {join_sql}
                {where_sql}
                GROUP BY f.category
                ORDER BY COALESCE(sla_breach_pct, 0) DESC, total_tickets DESC
                """,
                args,
            )
        ]

        # Monthly trend
        monthly = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.created_month,
                       COUNT(*) AS tickets,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0) AS closed_tickets,
                       ROUND(100.0 * SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END) /
                             NULLIF(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0), 2) AS sla_breach_pct
                {join_sql}
                {where_sql}
                GROUP BY f.created_month
                ORDER BY f.created_month
                """,
                args,
            )
        ]
        cum = 0
        for m in monthly:
            cum += int(m["tickets"])
            m["cumulative_tickets"] = cum

        # Heatmap weekday x hour
        heatmap = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.created_dow, f.created_hour, COUNT(*) AS tickets
                {join_sql}
                {where_sql}
                GROUP BY f.created_dow, f.created_hour
                ORDER BY f.created_dow, f.created_hour
                """,
                args,
            )
        ]

        # Day type (weekday vs weekend)
        day_types = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT CASE WHEN f.is_weekend = 1 THEN 'Weekend' ELSE 'Weekday' END AS label,
                       COUNT(*) AS closed_tickets,
                       ROUND(AVG(f.resolution_hours), 2) AS avg_resolution_hours,
                       ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2) AS sla_breach_pct
                {join_sql}
                {where_sql} {"AND" if where_sql else "WHERE"} f.is_open = 0
                GROUP BY f.is_weekend
                ORDER BY f.is_weekend
                """,
                args,
            )
        ]

        # Reopened vs not
        reopen_types = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT CASE WHEN f.is_reopened = 1 THEN 'Reopened' ELSE 'Not reopened' END AS label,
                       COUNT(*) AS closed_tickets,
                       ROUND(AVG(f.resolution_hours), 2) AS avg_resolution_hours,
                       ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2) AS sla_breach_pct
                {join_sql}
                {where_sql} {"AND" if where_sql else "WHERE"} f.is_open = 0
                GROUP BY f.is_reopened
                ORDER BY f.is_reopened
                """,
                args,
            )
        ]

        # Channels
        channels = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.channel,
                       COUNT(*) AS total_tickets,
                       COALESCE(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0) AS closed_tickets,
                       ROUND(AVG(CASE WHEN f.is_open = 0 THEN f.resolution_hours END), 2) AS avg_resolution_hours,
                       ROUND(100.0 * SUM(CASE WHEN f.is_open = 0 THEN f.sla_breached ELSE 0 END) /
                             NULLIF(SUM(CASE WHEN f.is_open = 0 THEN 1 ELSE 0 END), 0), 2) AS sla_breach_pct,
                       ROUND(AVG(f.satisfaction), 2) AS avg_satisfaction
                {join_sql}
                {where_sql}
                GROUP BY f.channel
                ORDER BY total_tickets DESC
                """,
                args,
            )
        ]

        # Agents (exclude A000 Unassigned)
        agents = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT a.agent_id, a.agent_name, a.team,
                       COUNT(*) AS closed_tickets,
                       ROUND(AVG(f.resolution_hours), 2) AS avg_resolution_hours,
                       ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2) AS sla_breach_pct,
                       ROUND(AVG(f.satisfaction), 2) AS avg_satisfaction
                {join_sql}
                {where_sql} {"AND" if where_sql else "WHERE"} f.is_open = 0 AND f.agent_id <> 'A000'
                GROUP BY a.agent_id, a.agent_name, a.team
                ORDER BY avg_resolution_hours ASC
                """,
                args,
            )
        ]
        for idx, ag in enumerate(agents, start=1):
            ag["speed_rank"] = idx

    qa = {
        "data_quality": _read_csv_safe(REPORTS_DIR / "data_quality_log.csv"),
        "reconciliation": _read_csv_safe(REPORTS_DIR / "reconciliation.csv"),
        "tests": _read_csv_safe(REPORTS_DIR / "test_results.csv"),
    }

    return {
        "kpis": kpis,
        "by_priority": by_priority,
        "by_category": by_category,
        "monthly": monthly,
        "heatmap": heatmap,
        "day_types": day_types,
        "reopen_types": reopen_types,
        "channels": channels,
        "agents": agents,
        "qa": qa,
    }


def get_tickets(params: dict[str, list[str]]) -> dict[str, object]:
    where_sql, args = _build_where(params)
    clauses = [where_sql[6:]] if where_sql else []

    status = params.get("status", ["All"])[0]
    if status == "Open":
        clauses.append("f.is_open = 1")
    elif status == "Closed":
        clauses.append("f.is_open = 0")
    elif status == "Breached":
        clauses.append("f.is_open = 0 AND f.sla_breached = 1")

    search = params.get("search", [""])[0].strip()
    if search:
        like = f"%{search}%"
        clauses.append("(f.ticket_id LIKE ? OR f.requester_dept LIKE ? OR a.agent_name LIKE ? OR f.category LIKE ?)")
        args.extend([like, like, like, like])

    final_where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = min(200, max(10, int(params.get("limit", ["50"])[0])))
    offset = max(0, int(params.get("offset", ["0"])[0]))

    join_sql = """
        FROM fact_tickets f
        JOIN dim_priority p ON p.priority = f.priority
        JOIN dim_agent a ON a.agent_id = f.agent_id
    """

    with _connect() as conn:
        total = int(conn.execute(f"SELECT COUNT(*) {join_sql} {final_where}", args).fetchone()[0])
        rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT f.ticket_id, f.created_at, f.closed_at, f.priority, f.category,
                       f.channel, a.agent_name, a.team, f.requester_dept,
                       f.reopen_count, f.satisfaction, f.is_open,
                       f.resolution_hours, f.sla_hours, f.sla_breached
                {join_sql}
                {final_where}
                ORDER BY f.created_at DESC
                LIMIT ? OFFSET ?
                """,
                [*args, limit, offset],
            )
        ]

    return {"total": total, "limit": limit, "offset": offset, "rows": rows}


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>IT Help-Desk Analytics — Live Dashboard</title>
<style>
  :root {
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1a2335;
    --border: #263248;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #3b82f6;
    --accent-soft: rgba(59,130,246,0.16);
    --danger: #ef4444;
    --warn: #f59e0b;
    --good: #10b981;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Arial, sans-serif;
    font-size: 14px;
    line-height: 1.45;
  }
  header {
    background: linear-gradient(90deg, #0f172a, #172554);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .brand h1 { margin: 0; font-size: 19px; font-weight: 700; letter-spacing: -0.2px; }
  .brand p { margin: 2px 0 0 0; font-size: 12px; color: #cbd5e1; }
  .live-pill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    background: rgba(16,185,129,0.14);
    border: 1px solid rgba(16,185,129,0.35);
    color: #6ee7b7;
    padding: 5px 12px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
  }
  .live-dot {
    width: 8px; height: 8px; border-radius: 50%; background: #10b981;
    box-shadow: 0 0 8px #10b981;
  }
  .slicers {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 12px 24px;
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: flex-end;
  }
  .slicer {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 125px;
    flex: 1 1 130px;
    max-width: 190px;
  }
  .slicer label {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: var(--muted);
    font-weight: 600;
  }
  select, input[type="text"] {
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 7px 10px;
    font-size: 13px;
    outline: none;
  }
  select:focus, input[type="text"]:focus { border-color: var(--accent); }
  .btn {
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s, border-color 0.15s;
  }
  .btn:hover { background: #243047; border-color: #475569; }
  .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn-primary:hover { background: #2563eb; }
  .tabs {
    display: flex;
    gap: 6px;
    padding: 12px 24px 0 24px;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    overflow-x: auto;
  }
  .tab {
    padding: 9px 16px;
    border-radius: 8px 8px 0 0;
    cursor: pointer;
    color: var(--muted);
    font-weight: 600;
    font-size: 13px;
    border: 1px solid transparent;
    border-bottom: none;
    white-space: nowrap;
  }
  .tab:hover { color: var(--text); background: rgba(255,255,255,0.03); }
  .tab.active {
    color: #fff;
    background: var(--bg);
    border-color: var(--border);
    position: relative;
  }
  main { padding: 18px 24px 36px 24px; max-width: 1460px; margin: 0 auto; }
  .page { display: none; }
  .page.active { display: block; }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 14px;
    margin-bottom: 18px;
  }
  .kpi {
    background: var(--surface);
    border: 1px solid var(--border);
    border-top: 3px solid var(--accent);
    border-radius: 10px;
    padding: 14px 16px;
  }
  .kpi.danger { border-top-color: var(--danger); }
  .kpi.good { border-top-color: var(--good); }
  .kpi.warn { border-top-color: var(--warn); }
  .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); font-weight: 600; }
  .kpi-value { font-size: 26px; font-weight: 700; margin: 4px 0; font-variant-numeric: tabular-nums; }
  .kpi-sub { font-size: 12px; color: var(--muted); }
  .grid-2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
    margin-bottom: 16px;
  }
  @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    margin-bottom: 16px;
  }
  .card-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 10px;
    margin-bottom: 12px;
  }
  .card-title { font-size: 15px; font-weight: 700; margin: 0; }
  .card-hint { font-size: 11.5px; color: var(--muted); }
  .svg-wrap { width: 100%; overflow-x: auto; }
  svg { display: block; width: 100%; height: auto; }
  .bar-interactive { cursor: pointer; transition: opacity 0.15s; }
  .bar-interactive:hover { opacity: 0.82; }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th {
    text-align: left;
    padding: 9px 10px;
    border-bottom: 1px solid var(--border);
    color: var(--muted);
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.4px;
    background: var(--surface-2);
  }
  td {
    padding: 8px 10px;
    border-bottom: 1px solid rgba(38,50,72,0.65);
    vertical-align: middle;
  }
  tr:hover td { background: rgba(59,130,246,0.06); }
  th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
  }
  .b-Critical { background: rgba(239,68,68,0.18); color: #fca5a5; }
  .b-High { background: rgba(249,115,22,0.18); color: #fdba74; }
  .b-Medium { background: rgba(245,158,11,0.18); color: #fcd34d; }
  .b-Low { background: rgba(16,185,129,0.18); color: #6ee7b7; }
  .b-pass { background: rgba(16,185,129,0.18); color: #6ee7b7; }
  .b-fail { background: rgba(239,68,68,0.18); color: #fca5a5; }
  .b-open { background: rgba(59,130,246,0.18); color: #93c5fd; }
  .tooltip {
    position: fixed;
    pointer-events: none;
    background: #020617;
    color: #f8fafc;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 7px 10px;
    font-size: 12px;
    box-shadow: 0 10px 24px rgba(0,0,0,0.45);
    z-index: 999;
    display: none;
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 12px;
  }
  .backlog-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    margin-top: 8px;
  }
  .backlog-pill {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 14px;
    display: flex;
    align-items: center;
    gap: 8px;
  }
</style>
</head>
<body>

<header>
  <div class="brand">
    <h1>IT Help-Desk Ticket Analytics &mdash; Live Dashboard</h1>
    <p>Live SQLite Star Schema (<code>data/clean/helpdesk.db</code>) &bull; Cross-Filtered &amp; Reconciled with Pipeline KPIs</p>
  </div>
  <div class="live-pill">
    <span class="live-dot"></span>
    <span id="live-status">Connected to SQLite</span>
  </div>
</header>

<section class="slicers">
  <div class="slicer">
    <label for="f-month">Month</label>
    <select id="f-month"><option value="All">All Months</option></select>
  </div>
  <div class="slicer">
    <label for="f-priority">Priority</label>
    <select id="f-priority"><option value="All">All Priorities</option></select>
  </div>
  <div class="slicer">
    <label for="f-category">Category</label>
    <select id="f-category"><option value="All">All Categories</option></select>
  </div>
  <div class="slicer">
    <label for="f-team">Agent Team</label>
    <select id="f-team"><option value="All">All Teams</option></select>
  </div>
  <div class="slicer">
    <label for="f-channel">Channel</label>
    <select id="f-channel"><option value="All">All Channels</option></select>
  </div>
  <div class="slicer">
    <label for="f-day">Day Type</label>
    <select id="f-day">
      <option value="All">All Days</option>
      <option value="Weekday">Weekday</option>
      <option value="Weekend">Weekend</option>
    </select>
  </div>
  <div class="slicer">
    <label for="f-reopen">Reopen Status</label>
    <select id="f-reopen">
      <option value="All">All Tickets</option>
      <option value="Reopened">Reopened Only</option>
      <option value="Not reopened">Not Reopened</option>
    </select>
  </div>
  <button class="btn" id="btn-reset">Reset Filters</button>
</section>

<nav class="tabs">
  <div class="tab active" data-tab="exec">1. Executive Summary</div>
  <div class="tab" data-tab="time">2. Time Patterns</div>
  <div class="tab" data-tab="agents">3. Agents &amp; Channels</div>
  <div class="tab" data-tab="tickets">4. Ticket Explorer</div>
  <div class="tab" data-tab="qa">5. Data Quality &amp; QA</div>
</nav>

<main>
  <!-- TAB 1: EXECUTIVE SUMMARY -->
  <section id="tab-exec" class="page active">
    <div class="kpi-grid" id="kpi-grid"></div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">SLA Breach % by Priority</h3>
          <span class="card-hint">Click a bar to filter by priority</span>
        </div>
        <div class="svg-wrap" id="chart-priority"></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">SLA Breach % by Category</h3>
          <span class="card-hint">Click a bar to filter by category</span>
        </div>
        <div class="svg-wrap" id="chart-category"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Monthly Ticket Volume &amp; SLA Breach %</h3>
        <span class="card-hint">Bars = ticket volume | Line = SLA breach % (closed tickets)</span>
      </div>
      <div class="svg-wrap" id="chart-monthly"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Open Ticket Backlog by Priority</h3>
        <span class="card-hint">Tickets with no closed_at (excluded from SLA &amp; resolution averages)</span>
      </div>
      <div class="backlog-pills" id="backlog-pills"></div>
    </div>
  </section>

  <!-- TAB 2: TIME PATTERNS -->
  <section id="tab-time" class="page">
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Demand Heatmap: Weekday &times; Hour Created</h3>
        <span class="card-hint">Hover any cell for exact ticket count</span>
      </div>
      <div class="svg-wrap" id="chart-heatmap"></div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Cumulative Tickets (YTD)</h3>
          <span class="card-hint">Running total across selected months</span>
        </div>
        <div class="svg-wrap" id="chart-cum"></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">SLA Breach %: Day Type &amp; Reopen Status</h3>
          <span class="card-hint">Closed tickets comparison</span>
        </div>
        <div class="svg-wrap" id="chart-drivers"></div>
      </div>
    </div>
  </section>

  <!-- TAB 3: AGENTS & CHANNELS -->
  <section id="tab-agents" class="page">
    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Intake Channel Performance</h3>
          <span class="card-hint">Volume, resolution speed, breach % &amp; CSAT</span>
        </div>
        <div id="channel-table-wrap"></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Agent Avg Resolution Hours</h3>
          <span class="card-hint">Ranked fastest to slowest (excludes A000 Unassigned)</span>
        </div>
        <div class="svg-wrap" id="chart-agents"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Agent Performance Ranking</h3>
        <span class="card-hint">Breach % highlighted red when above current overall breach average</span>
      </div>
      <div id="agent-table-wrap"></div>
    </div>
  </section>

  <!-- TAB 4: TICKET EXPLORER -->
  <section id="tab-tickets" class="page">
    <div class="card">
      <div class="toolbar">
        <div style="display:flex; gap:10px; flex-wrap:wrap; align-items:center;">
          <input type="text" id="t-search" placeholder="Search ticket_id, dept, agent, category..." style="min-width:260px;">
          <select id="t-status">
            <option value="All">All Statuses</option>
            <option value="Open">Open Backlog Only</option>
            <option value="Breached">SLA Breached Only</option>
            <option value="Closed">Closed Only</option>
          </select>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <span id="t-count" style="color:var(--muted); font-size:12.5px;"></span>
          <button class="btn" id="t-prev">Prev</button>
          <button class="btn" id="t-next">Next</button>
        </div>
      </div>
      <div style="overflow-x:auto;">
        <div id="ticket-table-wrap"></div>
      </div>
    </div>
  </section>

  <!-- TAB 5: QA & DATA QUALITY -->
  <section id="tab-qa" class="page">
    <div class="grid-2">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">SQL vs. pandas Reconciliation</h3>
          <span class="card-hint" id="recon-badge"></span>
        </div>
        <div id="recon-table-wrap" style="max-height:420px; overflow:auto;"></div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Automated Pytest Suite</h3>
          <span class="card-hint" id="test-badge"></span>
        </div>
        <div id="test-table-wrap" style="max-height:420px; overflow:auto;"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Data Cleaning &amp; Quality Audit Log</h3>
        <span class="card-hint">reports/data_quality_log.csv</span>
      </div>
      <div id="dq-table-wrap"></div>
    </div>
  </section>
</main>

<div class="tooltip" id="tooltip"></div>

<script>
const state = {
  offset: 0,
  limit: 50,
  lastData: null,
};

const tip = document.getElementById("tooltip");
function showTip(evt, html) {
  tip.innerHTML = html;
  tip.style.display = "block";
  const x = Math.min(window.innerWidth - 230, evt.clientX + 14);
  const y = Math.min(window.innerHeight - 90, evt.clientY + 14);
  tip.style.left = x + "px";
  tip.style.top = y + "px";
}
function hideTip() { tip.style.display = "none"; }

function filterQuery() {
  const p = new URLSearchParams();
  p.set("month", document.getElementById("f-month").value);
  p.set("priority", document.getElementById("f-priority").value);
  p.set("category", document.getElementById("f-category").value);
  p.set("team", document.getElementById("f-team").value);
  p.set("channel", document.getElementById("f-channel").value);
  p.set("day_type", document.getElementById("f-day").value);
  p.set("reopen", document.getElementById("f-reopen").value);
  return p;
}

async function initFilters() {
  const res = await fetch("/api/filters");
  const f = await res.json();
  const fill = (id, items) => {
    const sel = document.getElementById(id);
    items.forEach(v => {
      const opt = document.createElement("option");
      opt.value = v; opt.textContent = v;
      sel.appendChild(opt);
    });
  };
  fill("f-month", f.months);
  fill("f-priority", f.priorities);
  fill("f-category", f.categories);
  fill("f-team", f.teams);
  fill("f-channel", f.channels);
}

async function refreshAll() {
  const q = filterQuery();
  const res = await fetch("/api/dashboard?" + q.toString());
  const data = await res.json();
  state.lastData = data;
  renderKPIs(data.kpis);
  renderPriorityChart(data.by_priority);
  renderCategoryChart(data.by_category);
  renderMonthlyChart(data.monthly);
  renderBacklog(data.by_priority);
  renderHeatmap(data.heatmap);
  renderCumChart(data.monthly);
  renderDriversChart(data.day_types, data.reopen_types);
  renderChannels(data.channels);
  renderAgents(data.agents, data.kpis.sla_breach_pct);
  renderQA(data.qa);
  await refreshTickets();
}

async function refreshTickets() {
  const q = filterQuery();
  q.set("search", document.getElementById("t-search").value);
  q.set("status", document.getElementById("t-status").value);
  q.set("limit", state.limit);
  q.set("offset", state.offset);
  const res = await fetch("/api/tickets?" + q.toString());
  const d = await res.json();
  document.getElementById("t-count").textContent =
    `Showing ${d.total ? d.offset + 1 : 0}-${Math.min(d.total, d.offset + d.rows.length)} of ${d.total.toLocaleString()} tickets`;
  document.getElementById("t-prev").disabled = d.offset <= 0;
  document.getElementById("t-next").disabled = d.offset + d.rows.length >= d.total;

  let html = `<table><thead><tr>
    <th>Ticket ID</th><th>Created</th><th>Priority</th><th>Category</th>
    <th>Channel</th><th>Agent</th><th class="num">Res (h)</th>
    <th class="num">SLA (h)</th><th>Status</th><th class="num">Reopens</th><th class="num">CSAT</th>
  </tr></thead><tbody>`;
  for (const r of d.rows) {
    let statusBadge = `<span class="badge b-pass">Met</span>`;
    if (r.is_open === 1) statusBadge = `<span class="badge b-open">Open</span>`;
    else if (r.sla_breached === 1) statusBadge = `<span class="badge b-fail">Breached</span>`;
    html += `<tr>
      <td><strong>${r.ticket_id}</strong></td>
      <td>${r.created_at}</td>
      <td><span class="badge b-${r.priority}">${r.priority}</span></td>
      <td>${r.category}</td>
      <td>${r.channel || ""}</td>
      <td>${r.agent_name}</td>
      <td class="num">${r.resolution_hours != null ? Number(r.resolution_hours).toFixed(2) : "—"}</td>
      <td class="num">${r.sla_hours}</td>
      <td>${statusBadge}</td>
      <td class="num">${r.reopen_count}</td>
      <td class="num">${r.satisfaction != null ? Number(r.satisfaction).toFixed(1) : "—"}</td>
    </tr>`;
  }
  html += `</tbody></table>`;
  document.getElementById("ticket-table-wrap").innerHTML = html;
}

function renderKPIs(k) {
  const cards = [
    { cls: "", label: "Total Tickets", val: k.total_tickets.toLocaleString(), sub: `${k.closed_tickets.toLocaleString()} closed &bull; ${k.open_tickets} open` },
    { cls: "danger", label: "SLA Breach %", val: `${k.sla_breach_pct.toFixed(2)}%`, sub: `${k.sla_breaches.toLocaleString()} breached &bull; ${k.sla_compliance_pct.toFixed(2)}% met` },
    { cls: "", label: "Avg Resolution Time", val: `${Number(k.avg_resolution_hours).toFixed(2)} h`, sub: `Median ${Number(k.median_resolution_hours).toFixed(1)} h &bull; P90 ${Number(k.p90_resolution_hours).toFixed(2)} h` },
    { cls: "warn", label: "Reopen Rate %", val: `${k.reopen_rate_pct.toFixed(2)}%`, sub: `Weekend share: ${k.weekend_share_pct.toFixed(2)}%` },
    { cls: "good", label: "Avg Satisfaction", val: `${Number(k.avg_satisfaction).toFixed(2)} / 5`, sub: `${k.satisfaction_responses.toLocaleString()} responses` },
    { cls: "", label: "Open Backlog", val: k.open_tickets.toLocaleString(), sub: k.total_tickets ? `${(100*k.open_tickets/k.total_tickets).toFixed(2)}% of matching tickets` : "0%" },
  ];
  document.getElementById("kpi-grid").innerHTML = cards.map(c => `
    <div class="kpi ${c.cls}">
      <div class="kpi-label">${c.label}</div>
      <div class="kpi-value">${c.val}</div>
      <div class="kpi-sub">${c.sub}</div>
    </div>`).join("");
}

function renderPriorityChart(rows) {
  const W = 540, H = 240, pad = { t: 22, r: 20, b: 36, l: 42 };
  const maxVal = Math.max(45, ...rows.map(r => r.sla_breach_pct || 0));
  const bw = (W - pad.l - pad.r) / Math.max(1, rows.length);
  const colors = { Critical: "#ef4444", High: "#f97316", Medium: "#f59e0b", Low: "#10b981" };
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let g = 0; g <= 4; g++) {
    const y = pad.t + (H - pad.t - pad.b) * (1 - g / 4);
    const lbl = Math.round((maxVal * g) / 4);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W-pad.r}" y2="${y}" stroke="#263248" stroke-dasharray="3,3"/>`;
    svg += `<text x="${pad.l-6}" y="${y+4}" text-anchor="end" fill="#94a3b8" font-size="11">${lbl}%</text>`;
  }
  rows.forEach((r, i) => {
    const val = r.sla_breach_pct || 0;
    const h = ((H - pad.t - pad.b) * val) / maxVal;
    const x = pad.l + i * bw + bw * 0.18;
    const w = bw * 0.64;
    const y = H - pad.b - h;
    svg += `<rect class="bar-interactive" data-pri="${r.priority}" x="${x}" y="${y}" width="${w}" height="${h}" rx="4" fill="${colors[r.priority] || '#3b82f6'}"
      onmousemove='showTip(event, "<b>${r.priority}</b> (SLA ${r.sla_hours}h)<br>Breach: ${val.toFixed(2)}% (${r.sla_breaches}/${r.closed_tickets})<br>Avg: ${r.avg_resolution_hours ?? 0} h")'
      onmouseleave="hideTip()" onclick="toggleFilter('f-priority','${r.priority}')"/>`;
    svg += `<text x="${x+w/2}" y="${y-6}" text-anchor="middle" fill="#e2e8f0" font-size="11.5" font-weight="700">${val.toFixed(1)}%</text>`;
    svg += `<text x="${x+w/2}" y="${H-14}" text-anchor="middle" fill="#cbd5e1" font-size="12">${r.priority}</text>`;
  });
  svg += `</svg>`;
  document.getElementById("chart-priority").innerHTML = svg;
}

function renderCategoryChart(rows) {
  const W = 540, rowH = 30, pad = { t: 10, r: 52, b: 14, l: 102 };
  const H = pad.t + pad.b + rows.length * rowH;
  const maxVal = Math.max(55, ...rows.map(r => r.sla_breach_pct || 0));
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  rows.forEach((r, i) => {
    const val = r.sla_breach_pct || 0;
    const w = ((W - pad.l - pad.r) * val) / maxVal;
    const y = pad.t + i * rowH + 4;
    const col = val >= 35 ? "#ef4444" : val >= 25 ? "#f59e0b" : "#10b981";
    svg += `<text x="${pad.l-8}" y="${y+15}" text-anchor="end" fill="#cbd5e1" font-size="12">${r.category}</text>`;
    svg += `<rect class="bar-interactive" x="${pad.l}" y="${y}" width="${w}" height="20" rx="4" fill="${col}"
      onmousemove='showTip(event, "<b>${r.category}</b><br>Breach: ${val.toFixed(2)}% (${r.sla_breaches}/${r.closed_tickets})<br>Avg: ${r.avg_resolution_hours ?? 0} h")'
      onmouseleave="hideTip()" onclick="toggleFilter('f-category','${r.category}')"/>`;
    svg += `<text x="${pad.l+w+6}" y="${y+15}" fill="#e2e8f0" font-size="11.5" font-weight="600">${val.toFixed(1)}%</text>`;
  });
  svg += `</svg>`;
  document.getElementById("chart-category").innerHTML = svg;
}

function renderMonthlyChart(rows) {
  const W = 1120, H = 260, pad = { t: 24, r: 50, b: 36, l: 48 };
  if (!rows.length) { document.getElementById("chart-monthly").innerHTML = "<p style='color:var(--muted)'>No matching tickets</p>"; return; }
  const maxT = Math.max(100, ...rows.map(r => r.tickets));
  const minB = Math.max(0, Math.floor(Math.min(...rows.map(r => r.sla_breach_pct || 0)) - 3));
  const maxB = Math.ceil(Math.max(40, ...rows.map(r => r.sla_breach_pct || 0)) + 2);
  const bw = (W - pad.l - pad.r) / rows.length;
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let g = 0; g <= 4; g++) {
    const y = pad.t + (H - pad.t - pad.b) * (1 - g / 4);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W-pad.r}" y2="${y}" stroke="#263248" stroke-dasharray="3,3"/>`;
    svg += `<text x="${pad.l-8}" y="${y+4}" text-anchor="end" fill="#94a3b8" font-size="11">${Math.round((maxT*g)/4)}</text>`;
    const bv = (minB + ((maxB - minB) * g) / 4).toFixed(0);
    svg += `<text x="${W-pad.r+8}" y="${y+4}" text-anchor="start" fill="#f87171" font-size="11">${bv}%</text>`;
  }
  const pts = [];
  rows.forEach((r, i) => {
    const h = ((H - pad.t - pad.b) * r.tickets) / maxT;
    const x = pad.l + i * bw + bw * 0.2;
    const w = bw * 0.6;
    const y = H - pad.b - h;
    svg += `<rect class="bar-interactive" x="${x}" y="${y}" width="${w}" height="${h}" rx="3" fill="#3b82f6" opacity="0.82"
      onmousemove='showTip(event, "<b>${r.created_month}</b><br>Tickets: ${r.tickets}<br>Breach: ${(r.sla_breach_pct||0).toFixed(2)}%")'
      onmouseleave="hideTip()" onclick="toggleFilter('f-month','${r.created_month}')"/>`;
    svg += `<text x="${x+w/2}" y="${H-14}" text-anchor="middle" fill="#cbd5e1" font-size="11">${r.created_month}</text>`;

    const bval = r.sla_breach_pct || 0;
    const by = pad.t + (H - pad.t - pad.b) * (1 - (bval - minB) / Math.max(1, maxB - minB));
    pts.push({ x: x + w / 2, y: by, r });
  });
  if (pts.length > 1) {
    svg += `<polyline fill="none" stroke="#f87171" stroke-width="2.5" points="${pts.map(p => `${p.x},${p.y}`).join(" ")}"/>`;
  }
  pts.forEach(p => {
    svg += `<circle cx="${p.x}" cy="${p.y}" r="4.5" fill="#ef4444" stroke="#fff" stroke-width="1.5"
      onmousemove='showTip(event, "<b>${p.r.created_month}</b><br>SLA Breach: ${(p.r.sla_breach_pct||0).toFixed(2)}%<br>Tickets: ${p.r.tickets}")'
      onmouseleave="hideTip()"/>`;
  });
  svg += `</svg>`;
  document.getElementById("chart-monthly").innerHTML = svg;
}

function renderBacklog(byPriority) {
  document.getElementById("backlog-pills").innerHTML = byPriority.map(r => `
    <div class="backlog-pill">
      <span class="badge b-${r.priority}">${r.priority}</span>
      <strong>${r.open_tickets}</strong>
      <span style="color:var(--muted); font-size:12px;">open</span>
    </div>`).join("");
}

function renderHeatmap(cells) {
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const map = new Map();
  let maxV = 1;
  cells.forEach(c => {
    map.set(`${c.created_dow}-${c.created_hour}`, c.tickets);
    if (c.tickets > maxV) maxV = c.tickets;
  });
  const W = 1080, cw = 40, ch = 28, padL = 52, padT = 10;
  const H = padT + 7 * ch + 28;
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let d = 0; d < 7; d++) {
    const y = padT + d * ch;
    svg += `<text x="${padL-8}" y="${y+19}" text-anchor="end" fill="#cbd5e1" font-size="12">${days[d]}</text>`;
    for (let h = 0; h < 24; h++) {
      const val = map.get(`${d}-${h}`) || 0;
      const t = val / maxV;
      const r = Math.round(30 + t * 209);
      const g = Math.round(41 + (1 - Math.abs(t - 0.35)) * 60 - t * 20);
      const b = Math.round(59 + (1 - t) * 40);
      const fill = val === 0 ? "#162033" : `rgb(${r},${Math.max(20,g)},${Math.max(30,b)})`;
      const x = padL + h * cw;
      svg += `<rect x="${x+1}" y="${y+1}" width="${cw-2}" height="${ch-2}" rx="3" fill="${fill}"
        onmousemove='showTip(event, "<b>${days[d]} ${String(h).padStart(2,"0")}:00</b><br>Tickets: ${val}")'
        onmouseleave="hideTip()"/>`;
      if (val > 0) {
        svg += `<text x="${x+cw/2}" y="${y+18}" text-anchor="middle" fill="${t > 0.45 ? '#fff' : '#cbd5e1'}" font-size="10">${val}</text>`;
      }
    }
  }
  for (let h = 0; h < 24; h++) {
    svg += `<text x="${padL + h*cw + cw/2}" y="${padT + 7*ch + 16}" text-anchor="middle" fill="#94a3b8" font-size="11">${h}</text>`;
  }
  svg += `</svg>`;
  document.getElementById("chart-heatmap").innerHTML = svg;
}

function renderCumChart(rows) {
  const W = 540, H = 230, pad = { t: 18, r: 20, b: 36, l: 52 };
  if (!rows.length) { document.getElementById("chart-cum").innerHTML = ""; return; }
  const maxC = Math.max(100, ...rows.map(r => r.cumulative_tickets));
  const dx = (W - pad.l - pad.r) / Math.max(1, rows.length - 1);
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let g = 0; g <= 4; g++) {
    const y = pad.t + (H - pad.t - pad.b) * (1 - g / 4);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W-pad.r}" y2="${y}" stroke="#263248" stroke-dasharray="3,3"/>`;
    svg += `<text x="${pad.l-6}" y="${y+4}" text-anchor="end" fill="#94a3b8" font-size="11">${Math.round((maxC*g)/4)}</text>`;
  }
  const pts = rows.map((r, i) => ({
    x: rows.length === 1 ? (W + pad.l - pad.r) / 2 : pad.l + i * dx,
    y: pad.t + (H - pad.t - pad.b) * (1 - r.cumulative_tickets / maxC),
    r,
  }));
  if (pts.length > 1) {
    svg += `<polyline fill="none" stroke="#10b981" stroke-width="2.5" points="${pts.map(p => `${p.x},${p.y}`).join(" ")}"/>`;
  }
  pts.forEach((p, i) => {
    svg += `<circle cx="${p.x}" cy="${p.y}" r="4" fill="#10b981" stroke="#fff" stroke-width="1"
      onmousemove='showTip(event, "<b>${p.r.created_month}</b><br>Cumulative: ${p.r.cumulative_tickets.toLocaleString()}")'
      onmouseleave="hideTip()"/>`;
    if (i % 2 === 0 || pts.length <= 6) {
      svg += `<text x="${p.x}" y="${H-14}" text-anchor="middle" fill="#cbd5e1" font-size="10.5">${p.r.created_month}</text>`;
    }
  });
  svg += `</svg>`;
  document.getElementById("chart-cum").innerHTML = svg;
}

function renderDriversChart(dayTypes, reopenTypes) {
  const rows = [...dayTypes, ...reopenTypes];
  const W = 540, H = 230, pad = { t: 22, r: 20, b: 36, l: 42 };
  const maxVal = Math.max(60, ...rows.map(r => r.sla_breach_pct || 0));
  const bw = (W - pad.l - pad.r) / Math.max(1, rows.length);
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  for (let g = 0; g <= 4; g++) {
    const y = pad.t + (H - pad.t - pad.b) * (1 - g / 4);
    svg += `<line x1="${pad.l}" y1="${y}" x2="${W-pad.r}" y2="${y}" stroke="#263248" stroke-dasharray="3,3"/>`;
    svg += `<text x="${pad.l-6}" y="${y+4}" text-anchor="end" fill="#94a3b8" font-size="11">${Math.round((maxVal*g)/4)}%</text>`;
  }
  rows.forEach((r, i) => {
    const val = r.sla_breach_pct || 0;
    const h = ((H - pad.t - pad.b) * val) / maxVal;
    const x = pad.l + i * bw + bw * 0.2;
    const w = bw * 0.6;
    const y = H - pad.b - h;
    const fill = i < dayTypes.length ? "#3b82f6" : "#10b981";
    svg += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="4" fill="${fill}"
      onmousemove='showTip(event, "<b>${r.label}</b><br>Breach: ${val.toFixed(2)}%<br>Avg: ${r.avg_resolution_hours} h (${r.closed_tickets} closed)")'
      onmouseleave="hideTip()"/>`;
    svg += `<text x="${x+w/2}" y="${y-6}" text-anchor="middle" fill="#e2e8f0" font-size="11.5" font-weight="700">${val.toFixed(1)}%</text>`;
    svg += `<text x="${x+w/2}" y="${H-14}" text-anchor="middle" fill="#cbd5e1" font-size="11.5">${r.label}</text>`;
  });
  svg += `</svg>`;
  document.getElementById("chart-drivers").innerHTML = svg;
}

function renderChannels(rows) {
  let html = `<table><thead><tr>
    <th>Channel</th><th class="num">Total</th><th class="num">Closed</th>
    <th class="num">Avg Hrs</th><th class="num">Breach %</th><th class="num">CSAT</th>
  </tr></thead><tbody>`;
  rows.forEach(r => {
    html += `<tr>
      <td><strong>${r.channel}</strong></td>
      <td class="num">${r.total_tickets.toLocaleString()}</td>
      <td class="num">${r.closed_tickets.toLocaleString()}</td>
      <td class="num">${(r.avg_resolution_hours||0).toFixed(2)} h</td>
      <td class="num">${(r.sla_breach_pct||0).toFixed(2)}%</td>
      <td class="num">${(r.avg_satisfaction||0).toFixed(2)}</td>
    </tr>`;
  });
  html += `</tbody></table>`;
  document.getElementById("channel-table-wrap").innerHTML = html;
}

function renderAgents(rows, overallBreach) {
  const W = 540, rowH = 22, pad = { t: 8, r: 52, b: 10, l: 112 };
  const H = pad.t + pad.b + rows.length * rowH;
  const maxVal = Math.max(30, ...rows.map(r => r.avg_resolution_hours || 0));
  let svg = `<svg viewBox="0 0 ${W} ${H}">`;
  rows.forEach((r, i) => {
    const val = r.avg_resolution_hours || 0;
    const w = ((W - pad.l - pad.r) * val) / maxVal;
    const y = pad.t + i * rowH + 3;
    svg += `<text x="${pad.l-6}" y="${y+12}" text-anchor="end" fill="#cbd5e1" font-size="11">${r.agent_name}</text>`;
    svg += `<rect x="${pad.l}" y="${y}" width="${w}" height="15" rx="3" fill="#8b5cf6"
      onmousemove='showTip(event, "<b>#${r.speed_rank} ${r.agent_name}</b> (${r.team})<br>Avg: ${val.toFixed(2)} h<br>Breach: ${(r.sla_breach_pct||0).toFixed(2)}% (${r.closed_tickets} closed)")'
      onmouseleave="hideTip()"/>`;
    svg += `<text x="${pad.l+w+6}" y="${y+12}" fill="#e2e8f0" font-size="10.5">${val.toFixed(2)} h</text>`;
  });
  svg += `</svg>`;
  document.getElementById("chart-agents").innerHTML = svg;

  let html = `<table><thead><tr>
    <th class="num">Speed Rank</th><th>Agent</th><th>Team</th>
    <th class="num">Closed</th><th class="num">Avg Hrs</th>
    <th class="num">SLA Breach %</th><th class="num">CSAT</th>
  </tr></thead><tbody>`;
  rows.forEach(r => {
    const above = (r.sla_breach_pct || 0) > overallBreach;
    html += `<tr>
      <td class="num">${r.speed_rank}</td>
      <td><strong>${r.agent_name}</strong></td>
      <td>${r.team}</td>
      <td class="num">${r.closed_tickets}</td>
      <td class="num">${(r.avg_resolution_hours||0).toFixed(2)} h</td>
      <td class="num"><span class="badge ${above ? 'b-fail' : 'b-pass'}">${(r.sla_breach_pct||0).toFixed(2)}%</span></td>
      <td class="num">${(r.avg_satisfaction||0).toFixed(2)}</td>
    </tr>`;
  });
  html += `</tbody></table>`;
  document.getElementById("agent-table-wrap").innerHTML = html;
}

function renderQA(qa) {
  const reconOk = qa.reconciliation.filter(r => r.match === "True").length;
  document.getElementById("recon-badge").textContent = `${reconOk}/${qa.reconciliation.length} matched`;
  document.getElementById("recon-table-wrap").innerHTML = `<table><thead><tr>
    <th>Metric</th><th class="num">SQL</th><th class="num">pandas</th><th>Match</th>
  </tr></thead><tbody>${qa.reconciliation.map(r => `<tr>
    <td>${r.metric}</td><td class="num">${r.sql_value}</td><td class="num">${r.pandas_value}</td>
    <td><span class="badge ${r.match==='True'?'b-pass':'b-fail'}">${r.match}</span></td>
  </tr>`).join("")}</tbody></table>`;

  const testOk = qa.tests.filter(r => r.status === "PASSED").length;
  document.getElementById("test-badge").textContent = `${testOk}/${qa.tests.length} passed`;
  document.getElementById("test-table-wrap").innerHTML = `<table><thead><tr>
    <th>Test</th><th>Status</th><th class="num">Time (s)</th>
  </tr></thead><tbody>${qa.tests.map(r => `<tr>
    <td>${r.test}</td>
    <td><span class="badge ${r.status==='PASSED'?'b-pass':'b-fail'}">${r.status}</span></td>
    <td class="num">${r.duration_s}</td>
  </tr>`).join("")}</tbody></table>`;

  document.getElementById("dq-table-wrap").innerHTML = `<table><thead><tr>
    <th class="num">Step</th><th>Issue</th><th class="num">Rows Affected</th><th>Action</th><th class="num">Remaining</th>
  </tr></thead><tbody>${qa.data_quality.map(r => `<tr>
    <td class="num">${r.step}</td><td>${r.issue}</td><td class="num">${r.rows_affected}</td>
    <td>${r.action}</td><td class="num"><strong>${r.rows_remaining}</strong></td>
  </tr>`).join("")}</tbody></table>`;
}

function toggleFilter(selectId, val) {
  const sel = document.getElementById(selectId);
  sel.value = sel.value === val ? "All" : val;
  state.offset = 0;
  refreshAll();
}

document.querySelectorAll(".tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".page").forEach(p => p.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById("tab-" + tab.dataset.tab).classList.add("active");
  });
});

["f-month","f-priority","f-category","f-team","f-channel","f-day","f-reopen"].forEach(id => {
  document.getElementById(id).addEventListener("change", () => { state.offset = 0; refreshAll(); });
});
document.getElementById("btn-reset").addEventListener("click", () => {
  ["f-month","f-priority","f-category","f-team","f-channel","f-day","f-reopen"].forEach(id => {
    document.getElementById(id).value = "All";
  });
  state.offset = 0;
  refreshAll();
});

document.getElementById("t-search").addEventListener("input", () => { state.offset = 0; refreshTickets(); });
document.getElementById("t-status").addEventListener("change", () => { state.offset = 0; refreshTickets(); });
document.getElementById("t-prev").addEventListener("click", () => { state.offset = Math.max(0, state.offset - state.limit); refreshTickets(); });
document.getElementById("t-next").addEventListener("click", () => { state.offset += state.limit; refreshTickets(); });

(async () => {
  await initFilters();
  await refreshAll();
})();
</script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: object, code: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str, code: int = 200) -> None:
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if parsed.path == "/" or parsed.path == "/index.html":
            self._send_html(HTML_PAGE)
        elif parsed.path == "/api/filters":
            self._send_json(get_filters())
        elif parsed.path == "/api/dashboard":
            self._send_json(get_dashboard_data(params))
        elif parsed.path == "/api/tickets":
            self._send_json(get_tickets(params))
        else:
            self._send_json({"error": "Not found"}, code=404)

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="Run live Help-Desk Analytics Dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args()

    if not DB_PATH.exists():
        raise FileNotFoundError(f"Database not found at {DB_PATH}. Run pipeline first.")

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"Live Help-Desk Dashboard running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
