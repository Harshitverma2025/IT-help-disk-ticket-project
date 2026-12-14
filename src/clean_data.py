"""
clean_data.py
Raw CSV  ->  clean CSV + star-schema dimension CSVs + data_quality_log.csv

Every cleaning rule writes a row into reports/data_quality_log.csv with the
real number of rows affected, so the report never has to guess.

Business rules (documented in PROJECT_REPORT.md):
  * resolution_hours = (closed_at - created_at) in CALENDAR hours (24x7 clock)
  * SLA breached     = resolution_hours > sla_hours for that priority
  * Open tickets (no closed_at) are KEPT but excluded from resolution/SLA metrics
  * Rows that cannot be trusted (impossible/future dates) are QUARANTINED to
    data/clean/tickets_rejected.csv with a reason - never silently dropped
  * Weekend = ticket CREATED on Saturday or Sunday
"""
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW, CLEAN, REPORTS = ROOT / "data" / "raw", ROOT / "data" / "clean", ROOT / "reports"
CUTOFF = pd.Timestamp("2025-12-31 23:59")   # data "as of" date

PRIORITY_MAP = {"critical": "Critical", "p1": "Critical", "urgent": "Critical",
                "high": "High", "p2": "High",
                "medium": "Medium", "p3": "Medium", "normal": "Medium",
                "low": "Low", "p4": "Low"}
DATE_FORMATS = ["%Y-%m-%d %H:%M", "%d-%b-%Y %H:%M"]   # tried in this order


def parse_dates(series: pd.Series):
    """Parse with each known format in turn. Returns (parsed, n_non_primary_format)."""
    parsed = pd.to_datetime(series, format=DATE_FORMATS[0], errors="coerce")
    n_alt = 0
    for fmt in DATE_FORMATS[1:]:
        mask = parsed.isna() & series.notna()
        alt = pd.to_datetime(series[mask], format=fmt, errors="coerce")
        n_alt += int(alt.notna().sum())
        parsed.loc[mask] = alt
    return parsed, n_alt


def main() -> None:
    CLEAN.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    log = []

    def add(step, issue, rows, action, remaining):
        log.append({"step": step, "issue": issue, "rows_affected": int(rows),
                    "action": action, "rows_remaining": int(remaining)})

    df = pd.read_csv(RAW / "tickets_raw.csv", dtype=str)
    agents = pd.read_csv(RAW / "agents.csv")
    sla = pd.read_csv(RAW / "sla_policy.csv")
    add(0, "Raw rows loaded", len(df), "none", len(df))

    # 1 ---- exact duplicates
    n = df.duplicated().sum()
    df = df.drop_duplicates().reset_index(drop=True)
    add(1, "Exact duplicate rows", n, "dropped (kept first)", len(df))
    n = df["ticket_id"].duplicated().sum()
    add(2, "Duplicate ticket_id after step 1 (conflicting copies)", n,
        "kept first" if n else "none found", len(df) - n)
    df = df.drop_duplicates(subset="ticket_id").reset_index(drop=True)

    # 3 ---- text standardisation
    for c in ["priority", "category", "channel", "agent_id", "requester_dept"]:
        df[c] = df[c].str.strip()
    before = df["priority"].copy()
    df["priority"] = df["priority"].str.lower().map(PRIORITY_MAP)
    unmapped = df["priority"].isna().sum()
    changed = (before != df["priority"]).sum()
    add(3, "Priority text not in canonical form (case/space/alias e.g. P1, urgent)", changed,
        "mapped to Critical/High/Medium/Low", len(df))
    add(4, "Priority values that could not be mapped", unmapped, "none" if unmapped == 0 else "rejected", len(df))

    # 5 ---- dates
    df["created_at"], n_alt = parse_dates(df["created_at"])
    df["closed_at"], _ = parse_dates(df["closed_at"])
    add(5, "created_at in non-ISO format (dd-Mon-yyyy HH:MM)", n_alt, "parsed with second format", len(df))

    rejected = []
    bad = df["created_at"].isna() | df["priority"].isna()
    if bad.any():
        rejected.append(df[bad].assign(reject_reason="unparseable created_at or priority"))
        df = df[~bad]
    add(6, "Unparseable created_at / priority", bad.sum(), "quarantined", len(df))

    future = df["created_at"] > CUTOFF
    rejected.append(df[future].assign(reject_reason="created_at after data cut-off"))
    df = df[~future]
    add(7, f"created_at after cut-off {CUTOFF:%Y-%m-%d}", future.sum(), "quarantined", len(df))

    neg = df["closed_at"].notna() & (df["closed_at"] < df["created_at"])
    rejected.append(df[neg].assign(reject_reason="closed_at earlier than created_at"))
    df = df[~neg].copy()
    add(8, "closed_at earlier than created_at", neg.sum(), "quarantined", len(df))

    # 9 ---- missing agent
    miss = df["agent_id"].isna()
    df.loc[miss, "agent_id"] = "A000"
    add(9, "Missing agent_id", miss.sum(), "set to A000 (Unassigned)", len(df))

    # 10 ---- open tickets & satisfaction (informational)
    df["is_open"] = df["closed_at"].isna().astype(int)
    add(10, "Open tickets (no closed_at)", df["is_open"].sum(),
        "kept; excluded from resolution time and SLA metrics", len(df))
    df["satisfaction"] = pd.to_numeric(df["satisfaction"], errors="coerce")
    add(11, "Missing satisfaction score", df["satisfaction"].isna().sum(),
        "left blank; averages ignore blanks", len(df))
    df["reopen_count"] = pd.to_numeric(df["reopen_count"]).astype(int)

    # ---- derived columns ----
    df = df.merge(sla[["priority", "sla_hours"]], on="priority", how="left")
    df["resolution_hours"] = ((df["closed_at"] - df["created_at"]).dt.total_seconds() / 3600).round(2)
    df["sla_breached"] = (df["resolution_hours"] > df["sla_hours"]).astype("Int64")
    df.loc[df["is_open"] == 1, "sla_breached"] = pd.NA
    df["created_date"] = df["created_at"].dt.strftime("%Y-%m-%d")
    df["created_month"] = df["created_at"].dt.strftime("%Y-%m")
    df["created_dow"] = df["created_at"].dt.dayofweek          # 0=Mon .. 6=Sun
    df["created_hour"] = df["created_at"].dt.hour
    df["is_weekend"] = (df["created_dow"] >= 5).astype(int)
    df["is_reopened"] = (df["reopen_count"] > 0).astype(int)

    cols = ["ticket_id", "created_at", "closed_at", "created_date", "created_month", "created_dow",
            "created_hour", "is_weekend", "priority", "category", "channel", "agent_id",
            "requester_dept", "reopen_count", "is_reopened", "satisfaction", "is_open",
            "resolution_hours", "sla_hours", "sla_breached"]
    df = df[cols].sort_values("ticket_id").reset_index(drop=True)
    add(12, "FINAL clean rows written", len(df), "tickets_clean.csv", len(df))

    for c in ["created_at", "closed_at"]:
        df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M:%S")
    df.to_csv(CLEAN / "tickets_clean.csv", index=False)

    rej = pd.concat(rejected) if rejected else pd.DataFrame()
    rej.to_csv(CLEAN / "tickets_rejected.csv", index=False)

    # ---- dimensions for the star schema / Power BI ----
    dim_agent = pd.concat([agents, pd.DataFrame([{"agent_id": "A000", "agent_name": "Unassigned", "team": "Unassigned"}])])
    dim_agent.to_csv(CLEAN / "dim_agent.csv", index=False)
    sla.to_csv(CLEAN / "dim_priority.csv", index=False)
    dates = pd.DataFrame({"date": pd.date_range("2025-01-01", "2025-12-31")})
    dates["date_key"] = dates["date"].dt.strftime("%Y-%m-%d")
    dates["year"], dates["month_num"] = dates["date"].dt.year, dates["date"].dt.month
    dates["month_name"] = dates["date"].dt.strftime("%b")
    dates["day_name"] = dates["date"].dt.strftime("%a")
    dates["day_of_week"] = dates["date"].dt.dayofweek
    dates["is_weekend"] = (dates["day_of_week"] >= 5).astype(int)
    dates.drop(columns="date").to_csv(CLEAN / "dim_date.csv", index=False)

    pd.DataFrame(log).to_csv(REPORTS / "data_quality_log.csv", index=False)
    print(pd.DataFrame(log).to_string(index=False))


if __name__ == "__main__":
    main()
