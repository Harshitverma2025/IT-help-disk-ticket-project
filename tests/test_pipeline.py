"""
tests/test_pipeline.py
Run:  python tests/test_pipeline.py     (writes reports/test_results.csv)
  or: pytest tests/test_pipeline.py -v
Pre-requisite: the pipeline has been run (see run_all.sh).
"""
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
CLEAN, RAW, REPORTS = ROOT / "data" / "clean", ROOT / "data" / "raw", ROOT / "reports"
CUTOFF = pd.Timestamp("2025-12-31 23:59")


@pytest.fixture(scope="module")
def clean():
    return pd.read_csv(CLEAN / "tickets_clean.csv", parse_dates=["created_at", "closed_at"])


@pytest.fixture(scope="module")
def raw():
    return pd.read_csv(RAW / "tickets_raw.csv", dtype=str)


@pytest.fixture(scope="module")
def con():
    c = sqlite3.connect(CLEAN / "helpdesk.db")
    yield c
    c.close()


@pytest.fixture(scope="module")
def kpis():
    return json.loads((REPORTS / "kpis.json").read_text())


# ---------------- data-quality tests (the project's "key test cases") ----------------
def test_raw_contains_injected_issues(raw):
    assert raw.duplicated().sum() > 0                          # duplicates exist
    assert raw["closed_at"].isna().sum() > 0                   # open tickets exist
    assert raw["agent_id"].isna().sum() > 0                    # missing agents exist
    assert (~raw["priority"].isin(["Critical", "High", "Medium", "Low"])).sum() > 0


def test_no_duplicate_ticket_ids(clean):
    assert clean["ticket_id"].is_unique


def test_priority_values_canonical(clean):
    assert set(clean["priority"]) <= {"Critical", "High", "Medium", "Low"}


def test_no_null_created_at(clean):
    assert clean["created_at"].notna().all()


def test_dates_within_cutoff(clean):
    assert (clean["created_at"] <= CUTOFF).all()


def test_closed_not_before_created(clean):
    c = clean.dropna(subset=["closed_at"])
    assert (c["closed_at"] >= c["created_at"]).all()


def test_resolution_hours_non_negative(clean):
    assert (clean["resolution_hours"].dropna() >= 0).all()


def test_open_tickets_excluded_from_sla(clean):
    op = clean[clean["is_open"] == 1]
    assert len(op) > 0
    assert op["resolution_hours"].isna().all() and op["sla_breached"].isna().all()


def test_no_missing_agent_after_cleaning(clean):
    assert clean["agent_id"].notna().all()


def test_row_accounting_reconciles(raw):
    dq = pd.read_csv(REPORTS / "data_quality_log.csv").set_index("step")["rows_affected"]
    clean_n = len(pd.read_csv(CLEAN / "tickets_clean.csv"))
    rej_n = len(pd.read_csv(CLEAN / "tickets_rejected.csv"))
    assert len(raw) - dq[1] - dq[2] - rej_n == clean_n       # raw - dups - rejected = clean


def test_rejected_rows_have_reasons():
    rej = pd.read_csv(CLEAN / "tickets_rejected.csv")
    assert rej["reject_reason"].notna().all() and len(rej) > 0


def test_sla_flag_matches_rule(clean):
    c = clean[clean["is_open"] == 0]
    expected = (c["resolution_hours"] > c["sla_hours"]).astype(int)
    assert (c["sla_breached"].astype(int) == expected).all()


# ---------------- SQL vs pandas ----------------
def test_sql_vs_pandas_reconciliation_all_match():
    rec = pd.read_csv(REPORTS / "reconciliation.csv")
    assert len(rec) >= 15 and rec["match"].all()


def test_sql_priority_sums_to_closed(con, clean):
    s = con.execute("SELECT SUM(c) FROM (SELECT COUNT(*) c FROM fact_tickets WHERE is_open=0 GROUP BY priority)").fetchone()[0]
    assert s == (clean["is_open"] == 0).sum()


def test_sql_category_sums_to_closed(con, clean):
    s = con.execute("SELECT SUM(c) FROM (SELECT COUNT(*) c FROM fact_tickets WHERE is_open=0 GROUP BY category)").fetchone()[0]
    assert s == (clean["is_open"] == 0).sum()


def test_monthly_sum_equals_total(con, clean):
    s = con.execute("SELECT SUM(c) FROM (SELECT COUNT(*) c FROM fact_tickets GROUP BY created_month)").fetchone()[0]
    assert s == len(clean)


def test_foreign_keys_resolve(con):
    n = con.execute("""SELECT COUNT(*) FROM fact_tickets f
                       LEFT JOIN dim_agent a ON a.agent_id=f.agent_id
                       LEFT JOIN dim_priority p ON p.priority=f.priority
                       LEFT JOIN dim_date d ON d.date_key=f.created_date
                       WHERE a.agent_id IS NULL OR p.priority IS NULL OR d.date_key IS NULL""").fetchone()[0]
    assert n == 0


# ---------------- hand check ----------------
def test_hand_check_20_tickets():
    hc = pd.read_csv(REPORTS / "hand_check_20_tickets.csv")
    assert len(hc) == 20 and hc["match"].all()


def test_hand_check_independent_of_pipeline(clean, raw):
    """Re-do 5 tickets here, again from raw text, with a third method (pandas to_datetime)."""
    raw_u = raw.drop_duplicates().set_index("ticket_id")
    sample = clean[clean["is_open"] == 0].sample(5, random_state=99)
    for _, t in sample.iterrows():
        c = pd.to_datetime(raw_u.loc[t.ticket_id, "created_at"], format="mixed")
        x = pd.to_datetime(raw_u.loc[t.ticket_id, "closed_at"])
        assert abs((x - c).total_seconds() / 3600 - t.resolution_hours) < 0.01


# ---------------- KPI / outputs ----------------
def test_kpis_json_has_at_least_5_kpis(kpis):
    need = ["total_tickets", "avg_resolution_hours", "sla_breach_pct", "reopen_rate_pct",
            "avg_satisfaction", "open_tickets"]
    assert sum(k in kpis for k in need) >= 5


def test_kpis_match_clean_data(kpis, clean):
    c = clean[clean["is_open"] == 0]
    assert kpis["total_tickets"] == len(clean)
    assert kpis["avg_resolution_hours"] == round(c["resolution_hours"].mean(), 2)
    assert kpis["sla_breach_pct"] == round(100 * c["sla_breached"].astype(int).mean(), 2)
    assert 0 <= kpis["sla_breach_pct"] <= 100


def test_excel_formulas_match_python(kpis):
    from openpyxl import load_workbook
    ws = load_workbook(REPORTS / "helpdesk_analysis.xlsx", data_only=True)["KPIs"]
    if ws["B4"].value is None:
        pytest.skip("Formula values not cached: open the .xlsx in Excel/LibreOffice and save once.")
    assert ws["B4"].value == kpis["total_tickets"]
    assert round(ws["B7"].value, 2) == kpis["avg_resolution_hours"]
    assert round(100 * ws["B9"].value, 2) == kpis["sla_breach_pct"]


def test_figures_exist():
    assert len(list((REPORTS / "figures").glob("*.png"))) >= 6


def test_report_numbers_grounded(kpis):
    text = (ROOT / "PROJECT_REPORT.md").read_text(encoding="utf-8")
    assert f"{kpis['total_tickets']:,}" in text
    assert f"{kpis['sla_breach_pct']:.2f}%" in text
    assert str(kpis["avg_resolution_hours"]) in text


# ---------------- recorder: writes reports/test_results.csv ----------------
class Recorder:
    def __init__(self):
        self.rows = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call" or (report.when == "setup" and report.failed):
            self.rows.append({"test": report.nodeid.split("::")[-1],
                              "status": report.outcome.upper(),
                              "duration_s": round(report.duration, 3),
                              "detail": "" if report.passed else str(report.longrepr)[-300:].replace("\n", " ")})


if __name__ == "__main__":
    rec = Recorder()
    code = pytest.main([__file__, "-q", "-p", "no:cacheprovider"], plugins=[rec])
    out = pd.DataFrame(rec.rows)
    out.to_csv(REPORTS / "test_results.csv", index=False)
    print(f"\n{(out.status == 'PASSED').sum()} / {len(out)} tests passed -> reports/test_results.csv")
    sys.exit(int(code))
