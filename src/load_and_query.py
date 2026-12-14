"""
load_and_query.py
1) builds data/clean/helpdesk.db (SQLite) from sql/schema.sql + clean CSVs
2) runs every named query in sql/queries.sql -> reports/query_results/<name>.csv
3) reconciles SQL results against pandas on the same clean file
   -> reports/reconciliation.csv
"""
import re
import sqlite3
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLEAN, REPORTS, SQL = ROOT / "data" / "clean", ROOT / "reports", ROOT / "sql"
DB = CLEAN / "helpdesk.db"


def parse_queries(text: str) -> dict:
    """Split queries.sql on '-- name: x' markers."""
    parts = re.split(r"^-- name:\s*(\w+)\s*$", text, flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}


def load_db() -> sqlite3.Connection:
    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript((SQL / "schema.sql").read_text())
    for table in ["dim_priority", "dim_agent", "dim_date"]:
        pd.read_csv(CLEAN / f"{table}.csv").to_sql(table, con, if_exists="append", index=False)
    fact = pd.read_csv(CLEAN / "tickets_clean.csv")
    fact["sla_breached"] = fact["sla_breached"].astype("Int64")
    fact.to_sql("fact_tickets", con, if_exists="append", index=False)
    con.commit()
    return con


def main() -> None:
    con = load_db()
    out_dir = REPORTS / "query_results"
    out_dir.mkdir(parents=True, exist_ok=True)

    queries = parse_queries((SQL / "queries.sql").read_text())
    results = {}
    for name, body in queries.items():
        stmts = [s.strip() for s in body.split(";") if s.strip() and not all(
            ln.strip().startswith("--") or not ln.strip() for ln in s.splitlines())]
        df = None
        for s in stmts:
            cur = con.execute(s)
            if cur.description:                      # a SELECT
                df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
        if df is not None:
            df.to_csv(out_dir / f"{name}.csv", index=False)
            results[name] = df
    con.commit()

    # ---------------- reconciliation: SQL vs pandas ----------------
    pdf = pd.read_csv(CLEAN / "tickets_clean.csv")
    closed = pdf[pdf["is_open"] == 0]
    checks = []

    def chk(metric, sql_val, py_val, tol=1e-9):
        checks.append({"metric": metric, "sql_value": float(sql_val), "pandas_value": float(py_val),
                       "match": bool(abs(float(sql_val) - float(py_val)) <= tol)})

    ov, rs = results["q01_overview"].iloc[0], results["q02_resolution_and_sla"].iloc[0]
    chk("total_tickets", ov.total_tickets, len(pdf))
    chk("closed_tickets", ov.closed_tickets, len(closed))
    chk("open_tickets", ov.open_tickets, pdf["is_open"].sum())
    chk("avg_resolution_hours", rs.avg_resolution_hours, round(closed["resolution_hours"].mean(), 2))
    chk("sla_breaches", rs.sla_breaches, closed["sla_breached"].sum())
    chk("sla_breach_pct", rs.sla_breach_pct, round(100 * closed["sla_breached"].mean(), 2))
    bp = results["q03_by_priority"].set_index("priority")
    for p, g in closed.groupby("priority"):
        chk(f"tickets[{p}]", bp.loc[p, "tickets"], len(g))
        chk(f"breach_pct[{p}]", bp.loc[p, "sla_breach_pct"], round(100 * g["sla_breached"].mean(), 2))
    bc = results["q04_by_category"].set_index("category")
    for c, g in closed.groupby("category"):
        chk(f"breach_pct[{c}]", bc.loc[c, "sla_breach_pct"], round(100 * g["sla_breached"].mean(), 2))
    chk("view_flag_mismatches", results["q12_sla_breach_hours_check"].iloc[0, 0], 0)
    chk("monthly_ticket_sum", results["q05_monthly_trend"]["tickets"].sum(), len(pdf))

    rec = pd.DataFrame(checks)
    rec.to_csv(REPORTS / "reconciliation.csv", index=False)
    print(f"Ran {len(results)} queries. Reconciliation: {rec['match'].sum()}/{len(rec)} checks match.")
    con.close()


if __name__ == "__main__":
    main()
