"""
analyze.py
Reads data/clean/tickets_clean.csv (+ query results) and produces:
  reports/kpis.json                  - every headline number (single source of truth)
  reports/figures/*.png              - charts
  reports/hand_check_20_tickets.csv  - 20 tickets re-computed independently from RAW text
  reports/helpdesk_analysis.xlsx     - Excel workbook with LIVE formulas (recalculate with recalc step)
  PROJECT_REPORT.md                  - report whose numbers are pulled from kpis.json

Usage:  python src/analyze.py            (full run)
        python src/analyze.py --report   (only rebuild the report, e.g. after tests ran)
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
CLEAN, RAW, REPORTS = ROOT / "data" / "clean", ROOT / "data" / "raw", ROOT / "reports"
FIG = REPORTS / "figures"
DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PRIO_ORDER = ["Critical", "High", "Medium", "Low"]
sns.set_theme(style="whitegrid", font_scale=1.0)


# ------------------------------------------------------------------ helpers
def r(x, n=2):
    return round(float(x), n)


def breach_pct(g):
    return r(100 * g["sla_breached"].mean())


def load():
    df = pd.read_csv(CLEAN / "tickets_clean.csv", parse_dates=["created_at", "closed_at"])
    return df, df[df["is_open"] == 0].copy()


# ------------------------------------------------------------------ KPIs
def compute_kpis(df, closed):
    k = {}
    k["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    raw_rows = int(pd.read_csv(RAW / "tickets_raw.csv", usecols=["ticket_id"]).shape[0])
    rejected = pd.read_csv(CLEAN / "tickets_rejected.csv")
    dq = pd.read_csv(REPORTS / "data_quality_log.csv")
    k["raw_rows"] = raw_rows
    k["rejected_rows"] = int(len(rejected))
    k["rejected_by_reason"] = rejected["reject_reason"].value_counts().to_dict()
    k["duplicate_rows_removed"] = int(dq.loc[dq.step == 1, "rows_affected"].iloc[0])

    k["total_tickets"] = int(len(df))
    k["closed_tickets"] = int(len(closed))
    k["open_tickets"] = int(df["is_open"].sum())
    k["avg_resolution_hours"] = r(closed["resolution_hours"].mean())
    k["median_resolution_hours"] = r(closed["resolution_hours"].median())
    k["p90_resolution_hours"] = r(closed["resolution_hours"].quantile(0.90))
    k["sla_breaches"] = int(closed["sla_breached"].sum())
    k["sla_breach_pct"] = breach_pct(closed)
    k["sla_compliance_pct"] = r(100 - k["sla_breach_pct"])
    k["reopen_rate_pct"] = r(100 * df["is_reopened"].mean())
    k["avg_satisfaction"] = r(df["satisfaction"].mean())
    k["satisfaction_responses"] = int(df["satisfaction"].notna().sum())
    k["weekend_ticket_share_pct"] = r(100 * df["is_weekend"].mean())

    def grp(col, order=None):
        g = closed.groupby(col).apply(lambda x: pd.Series({
            "tickets": len(x), "avg_resolution_hours": r(x["resolution_hours"].mean()),
            "sla_breaches": int(x["sla_breached"].sum()), "sla_breach_pct": breach_pct(x)}),
            include_groups=False)
        if order:
            g = g.reindex(order)
        return {i: {kk: (int(v) if kk in ("tickets", "sla_breaches") else v) for kk, v in row.items()}
                for i, row in g.iterrows()}

    k["by_priority"] = grp("priority", PRIO_ORDER)
    k["by_category"] = dict(sorted(grp("category").items(), key=lambda kv: -kv[1]["sla_breach_pct"]))
    k["by_channel"] = grp("channel")
    k["volume_by_category_all"] = df["category"].value_counts().to_dict()
    k["open_by_priority"] = df[df.is_open == 1]["priority"].value_counts().reindex(PRIO_ORDER).fillna(0).astype(int).to_dict()

    wk = closed.groupby("is_weekend").apply(lambda x: pd.Series({
        "tickets": int(len(x)), "avg_resolution_hours": r(x["resolution_hours"].mean()),
        "sla_breach_pct": breach_pct(x)}), include_groups=False)
    k["weekday"] = wk.loc[0].to_dict()
    k["weekend"] = wk.loc[1].to_dict()
    ro = closed.groupby("is_reopened").apply(lambda x: pd.Series({
        "tickets": int(len(x)), "avg_resolution_hours": r(x["resolution_hours"].mean()),
        "sla_breach_pct": breach_pct(x)}), include_groups=False)
    k["not_reopened"], k["reopened"] = ro.loc[0].to_dict(), ro.loc[1].to_dict()

    m = df.groupby("created_month").size()
    k["monthly_tickets"] = {a: int(b) for a, b in m.items()}
    k["peak_month"] = {"month": m.idxmax(), "tickets": int(m.max())}
    k["quietest_month"] = {"month": m.idxmin(), "tickets": int(m.min())}
    mb = closed.groupby("created_month").apply(breach_pct, include_groups=False)
    k["monthly_breach_pct"] = {a: float(b) for a, b in mb.items()}
    k["worst_breach_month"] = {"month": mb.idxmax(), "sla_breach_pct": float(mb.max())}

    hr = df.groupby("created_hour").size()
    k["busiest_hour"] = {"hour": int(hr.idxmax()), "tickets": int(hr.max())}
    dw = df.groupby("created_dow").size()
    k["busiest_weekday"] = {"day": DOW[int(dw.idxmax())], "tickets": int(dw.max())}

    # agents (>= 50 closed tickets, exclude Unassigned)
    ag = closed[closed.agent_id != "A000"].merge(pd.read_csv(CLEAN / "dim_agent.csv"), on="agent_id")
    a = ag.groupby("agent_name").apply(lambda x: pd.Series({
        "tickets": len(x), "avg_resolution_hours": r(x["resolution_hours"].mean()),
        "sla_breach_pct": breach_pct(x)}), include_groups=False)
    a = a[a["tickets"] >= 50].sort_values("avg_resolution_hours")
    k["agent_fastest_3"] = a.head(3).reset_index().to_dict("records")
    k["agent_slowest_3"] = a.tail(3).iloc[::-1].reset_index().to_dict("records")
    k["agents_ranked"] = int(len(a))

    # driver ranking: spread of breach % within each dimension
    dims = {"priority": closed.groupby("priority").apply(breach_pct, include_groups=False),
            "category": closed.groupby("category").apply(breach_pct, include_groups=False),
            "day type (weekend/weekday)": closed.groupby("is_weekend").apply(breach_pct, include_groups=False),
            "reopened or not": closed.groupby("is_reopened").apply(breach_pct, include_groups=False),
            "channel": closed.groupby("channel").apply(breach_pct, include_groups=False)}
    spread = {d: {"spread_pp": r(s.max() - s.min()),
                  "highest": str(s.idxmax() if d not in ("day type (weekend/weekday)", "reopened or not")
                                 else ("Weekend" if s.idxmax() == 1 else "Weekday") if d.startswith("day")
                                 else ("Reopened" if s.idxmax() == 1 else "Not reopened")),
                  "highest_pct": float(s.max()), "lowest_pct": float(s.min())}
              for d, s in dims.items()}
    k["breach_drivers_ranked"] = dict(sorted(spread.items(), key=lambda kv: -kv[1]["spread_pp"]))
    return k


# ------------------------------------------------------------------ figures
def make_figures(df, closed, k):
    FIG.mkdir(parents=True, exist_ok=True)
    for f in FIG.glob("*.png"):
        f.unlink()

    # 1 monthly volume + breach %
    m = pd.Series(k["monthly_tickets"]); b = pd.Series(k["monthly_breach_pct"])
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.bar(m.index, m.values, color="#4C72B0", label="Tickets")
    ax.set_ylabel("Tickets created"); ax.tick_params(axis="x", rotation=45)
    ax2 = ax.twinx(); ax2.plot(b.index, b.values, color="#C44E52", marker="o", label="SLA breach %")
    ax2.set_ylabel("SLA breach % (closed tickets)"); ax2.grid(False)
    ax.set_title("Monthly ticket volume and SLA breach rate")
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper right")
    fig.tight_layout(); fig.savefig(FIG / "01_monthly_volume_and_breach.png", dpi=130); plt.close(fig)

    # 2 breach % by priority
    p = pd.DataFrame(k["by_priority"]).T
    fig, ax = plt.subplots(figsize=(6.5, 4.2))
    sns.barplot(x=p.index, y=p["sla_breach_pct"], order=PRIO_ORDER, color="#C44E52", ax=ax)
    for i, v in enumerate(p["sla_breach_pct"]):
        ax.text(i, v + 0.5, f"{v:.1f}%", ha="center")
    ax.set_xlabel("Priority"); ax.set_ylabel("SLA breach %"); ax.set_title("SLA breach % by priority")
    fig.tight_layout(); fig.savefig(FIG / "02_breach_by_priority.png", dpi=130); plt.close(fig)

    # 3 breach % by category
    c = pd.DataFrame(k["by_category"]).T.sort_values("sla_breach_pct")
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.barh(c.index, c["sla_breach_pct"], color="#DD8452")
    for i, v in enumerate(c["sla_breach_pct"]):
        ax.text(v + 0.3, i, f"{v:.1f}%", va="center")
    ax.set_xlabel("SLA breach %"); ax.set_title("SLA breach % by category")
    fig.tight_layout(); fig.savefig(FIG / "03_breach_by_category.png", dpi=130); plt.close(fig)

    # 4 ticket volume by category
    v = pd.Series(k["volume_by_category_all"]).sort_values()
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.barh(v.index, v.values, color="#55A868")
    for i, x in enumerate(v.values):
        ax.text(x + 8, i, str(x), va="center")
    ax.set_xlabel("Tickets"); ax.set_title("Ticket volume by category")
    fig.tight_layout(); fig.savefig(FIG / "04_volume_by_category.png", dpi=130); plt.close(fig)

    # 5 heatmap dow x hour
    hm = df.pivot_table(index="created_dow", columns="created_hour", values="ticket_id", aggfunc="count").fillna(0)
    hm.index = [DOW[i] for i in hm.index]
    fig, ax = plt.subplots(figsize=(11, 3.8))
    sns.heatmap(hm, cmap="YlOrRd", ax=ax, cbar_kws={"label": "Tickets"})
    ax.set_xlabel("Hour of day created"); ax.set_ylabel("")
    ax.set_title("When tickets are raised: weekday x hour")
    fig.tight_layout(); fig.savefig(FIG / "05_heatmap_weekday_hour.png", dpi=130); plt.close(fig)

    # 6 resolution distribution by priority (log scale)
    fig, ax = plt.subplots(figsize=(7, 4.5))
    sns.boxplot(data=closed, x="priority", y="resolution_hours", order=PRIO_ORDER, color="#8172B3", ax=ax)
    ax.set_yscale("log")
    for i, pr in enumerate(PRIO_ORDER):
        ax.hlines(k["by_priority"][pr] and closed[closed.priority == pr]["sla_hours"].iloc[0],
                  i - 0.4, i + 0.4, colors="red", linestyles="--")
    ax.set_ylabel("Resolution hours (log scale)"); ax.set_xlabel("Priority")
    ax.set_title("Resolution time by priority (red dashes = SLA target)")
    fig.tight_layout(); fig.savefig(FIG / "06_resolution_distribution.png", dpi=130); plt.close(fig)

    # 7 weekday vs weekend + reopened
    comp = pd.DataFrame({
        "Weekday": [k["weekday"]["sla_breach_pct"]], "Weekend": [k["weekend"]["sla_breach_pct"]],
        "Not reopened": [k["not_reopened"]["sla_breach_pct"]], "Reopened": [k["reopened"]["sla_breach_pct"]]}).T[0]
    fig, ax = plt.subplots(figsize=(6.5, 4.2))
    ax.bar(comp.index, comp.values, color=["#4C72B0", "#4C72B0", "#55A868", "#55A868"])
    for i, x in enumerate(comp.values):
        ax.text(i, x + 0.5, f"{x:.1f}%", ha="center")
    ax.set_ylabel("SLA breach %"); ax.set_title("SLA breach %: day type and reopen status")
    fig.tight_layout(); fig.savefig(FIG / "07_weekend_and_reopen.png", dpi=130); plt.close(fig)

    # 8 agents
    ag = closed[closed.agent_id != "A000"].merge(pd.read_csv(CLEAN / "dim_agent.csv"), on="agent_id")
    a = ag.groupby("agent_name").agg(tickets=("ticket_id", "size"), avg=("resolution_hours", "mean")).reset_index()
    a = a[a.tickets >= 50].sort_values("avg")
    fig, ax = plt.subplots(figsize=(7.5, 5))
    ax.barh(a["agent_name"], a["avg"], color="#937860"); ax.invert_yaxis()
    ax.set_xlabel("Average resolution hours"); ax.set_title("Agent average resolution time (>= 50 closed tickets)")
    fig.tight_layout(); fig.savefig(FIG / "08_agent_avg_resolution.png", dpi=130); plt.close(fig)

    # 9 star schema diagram
    fig, ax = plt.subplots(figsize=(10, 5.6)); ax.axis("off"); ax.set_xlim(0, 10); ax.set_ylim(0, 6)
    def box(x, y, w, h, title, lines, color):
        ax.add_patch(plt.Rectangle((x, y), w, h, fc=color, ec="black", lw=1.2))
        ax.text(x + w / 2, y + h - 0.25, title, ha="center", va="center", weight="bold", fontsize=10)
        ax.text(x + 0.15, y + h - 0.6, "\n".join(lines), va="top", fontsize=8, family="monospace")
    box(3.8, 0.6, 2.6, 4.8, "fact_tickets", ["PK ticket_id", "FK created_date", "FK priority", "FK agent_id",
        "created_at, closed_at", "created_month, created_hour", "created_dow, is_weekend", "category, channel",
        "requester_dept", "reopen_count, is_reopened", "satisfaction, is_open", "resolution_hours",
        "sla_hours, sla_breached"], "#DCE9F7")
    box(0.1, 3.6, 2.5, 1.8, "dim_date", ["PK date_key", "year, month_num", "month_name, day_name", "day_of_week, is_weekend"], "#E8F5E9")
    box(7.6, 3.6, 2.3, 1.5, "dim_priority", ["PK priority", "priority_rank", "sla_hours"], "#FFF3E0")
    box(7.6, 0.8, 2.3, 1.5, "dim_agent", ["PK agent_id", "agent_name", "team"], "#F3E5F5")
    for (x1, y1, x2, y2) in [(3.8, 4.4, 2.6, 4.4), (6.4, 4.3, 7.6, 4.3), (6.4, 1.6, 7.6, 1.6)]:
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="->", lw=1.8, color="black", shrinkA=0, shrinkB=0, mutation_scale=18))
    ax.set_title("Star schema (arrows point from fact to dimension)")
    fig.tight_layout(); fig.savefig(FIG / "09_star_schema.png", dpi=130); plt.close(fig)


# ------------------------------------------------------------------ hand check
def hand_check_20(closed):
    """Re-compute resolution hours for 20 random closed tickets straight from RAW text."""
    raw = pd.read_csv(RAW / "tickets_raw.csv", dtype=str).drop_duplicates()
    raw = raw.set_index("ticket_id")
    sample = closed.sample(20, random_state=7).sort_values("ticket_id")
    rows = []
    for _, t in sample.iterrows():
        rc, rx = raw.loc[t.ticket_id, "created_at"], raw.loc[t.ticket_id, "closed_at"]
        try:
            c = datetime.strptime(rc, "%Y-%m-%d %H:%M")
        except ValueError:
            c = datetime.strptime(rc, "%d-%b-%Y %H:%M")
        x = datetime.strptime(rx, "%Y-%m-%d %H:%M")
        manual = round((x - c).total_seconds() / 3600, 2)
        sla_h = {"Critical": 4, "High": 8, "Medium": 24, "Low": 72}[t.priority]
        rows.append({"ticket_id": t.ticket_id, "raw_created_text": rc, "raw_closed_text": rx,
                     "priority": t.priority, "sla_hours": sla_h,
                     "manual_resolution_hours": manual, "pipeline_resolution_hours": t.resolution_hours,
                     "difference": round(manual - t.resolution_hours, 4),
                     "manual_breach": int(manual > sla_h), "pipeline_breach": int(t.sla_breached)})
    hc = pd.DataFrame(rows)
    hc["match"] = (hc["difference"].abs() < 0.01) & (hc["manual_breach"] == hc["pipeline_breach"])
    hc.to_csv(REPORTS / "hand_check_20_tickets.csv", index=False)
    return hc


# ------------------------------------------------------------------ Excel
def build_excel(df, hc):
    wb = Workbook()
    hdr_font = Font(name="Arial", bold=True, color="FFFFFF")
    hdr_fill = PatternFill("solid", start_color="1F4E78")
    base = Font(name="Arial", size=10)
    inp = Font(name="Arial", size=10, color="0000FF")

    # ---- Tickets sheet (data) ----
    ws = wb.active; ws.title = "Tickets"
    cols = ["ticket_id", "created_at", "closed_at", "priority", "category", "channel", "agent_id",
            "is_weekend", "is_reopened", "is_open", "resolution_hours", "sla_hours", "sla_breached"]
    ws.append(cols)
    for row in df[cols].itertuples(index=False):
        ws.append([None if (isinstance(v, float) and np.isnan(v)) or v is pd.NaT or pd.isna(v) else
                   (v.to_pydatetime() if isinstance(v, pd.Timestamp) else
                    (v.item() if hasattr(v, "item") else v)) for v in row])
    n = len(df) + 1
    for c in ws[1]:
        c.font, c.fill = hdr_font, hdr_fill
    for col in "BC":
        for cell in ws[col][1:]:
            cell.number_format = "yyyy-mm-dd hh:mm"
    for i, w in enumerate([11, 17, 17, 10, 14, 9, 9, 11, 11, 8, 16, 9, 12], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    rng = lambda col: f"Tickets!${col}$2:${col}${n}"
    PR, CAT, OPEN, RES, SLA, BR, WK, RO, CH = (rng("D"), rng("E"), rng("J"), rng("K"), rng("L"), rng("M"),
                                               rng("H"), rng("I"), rng("F"))

    # ---- KPIs sheet (live formulas) ----
    ks = wb.create_sheet("KPIs", 0)
    ks["A1"] = "IT Help-Desk KPIs (all cells are formulas over the 'Tickets' sheet)"
    ks["A1"].font = Font(name="Arial", bold=True, size=13)
    ks["A2"] = ("Rules: resolution & SLA metrics use CLOSED tickets only (is_open = 0). "
                "Resolution hours = calendar hours. Source data: data/clean/tickets_clean.csv.")
    ks["A2"].font = Font(name="Arial", italic=True, size=9)
    kp = [("Total tickets", f"=COUNTA({rng('A')})", "#,##0"),
          ("Closed tickets", f"=COUNTIFS({OPEN},0)", "#,##0"),
          ("Open tickets", f"=COUNTIFS({OPEN},1)", "#,##0"),
          ("Avg resolution hours", f"=AVERAGEIFS({RES},{OPEN},0)", "0.00"),
          ("SLA breaches", f"=SUMIFS({BR},{OPEN},0)", "#,##0"),
          ("SLA breach %", "=B7/B5", "0.00%"),
          ("Reopen rate %", f"=SUM({RO})/B4", "0.00%"),
          ("Weekend ticket share %", f"=SUM({WK})/B4", "0.00%")]
    for i, (lab, f, nf) in enumerate(kp, start=4):
        ks.cell(row=i, column=1, value=lab).font = base
        c = ks.cell(row=i, column=2, value=f); c.number_format = nf; c.font = base
    # layout fix: rows 4..11 -> B4 total, B5 closed, B6 open, B7 avg, B8 breaches, B9 breach%, B10 reopen, B11 weekend
    ks["B9"] = "=B8/B5"; ks["B10"] = f"=SUM({RO})/B4"; ks["B11"] = f"=SUM({WK})/B4"
    ks["B9"].number_format = ks["B10"].number_format = ks["B11"].number_format = "0.00%"

    ks["A14"] = "By priority (closed tickets)"; ks["A14"].font = Font(name="Arial", bold=True)
    for j, h in enumerate(["Priority", "Tickets", "Avg resolution hrs", "Breaches", "SLA breach %"], 1):
        c = ks.cell(row=15, column=j, value=h); c.font, c.fill = hdr_font, hdr_fill
    for i, p in enumerate(PRIO_ORDER, start=16):
        ks.cell(row=i, column=1, value=p).font = inp
        ks.cell(row=i, column=2, value=f"=COUNTIFS({PR},A{i},{OPEN},0)")
        ks.cell(row=i, column=3, value=f"=AVERAGEIFS({RES},{PR},A{i},{OPEN},0)").number_format = "0.00"
        ks.cell(row=i, column=4, value=f"=SUMIFS({BR},{PR},A{i},{OPEN},0)")
        ks.cell(row=i, column=5, value=f"=D{i}/B{i}").number_format = "0.00%"

    cats = ["Network", "Hardware", "Software", "Access/Login", "Email", "Printer", "Security"]
    ks["A22"] = "By category (closed tickets)"; ks["A22"].font = Font(name="Arial", bold=True)
    for j, h in enumerate(["Category", "Tickets", "Avg resolution hrs", "Breaches", "SLA breach %"], 1):
        c = ks.cell(row=23, column=j, value=h); c.font, c.fill = hdr_font, hdr_fill
    for i, cname in enumerate(cats, start=24):
        ks.cell(row=i, column=1, value=cname).font = inp
        ks.cell(row=i, column=2, value=f"=COUNTIFS({CAT},A{i},{OPEN},0)")
        ks.cell(row=i, column=3, value=f"=AVERAGEIFS({RES},{CAT},A{i},{OPEN},0)").number_format = "0.00"
        ks.cell(row=i, column=4, value=f"=SUMIFS({BR},{CAT},A{i},{OPEN},0)")
        ks.cell(row=i, column=5, value=f"=D{i}/B{i}").number_format = "0.00%"
    ks["A32"] = "Blue text = category/priority labels typed in by hand (must match data spelling)."
    ks["A32"].font = Font(name="Arial", italic=True, size=9)
    ks.column_dimensions["A"].width = 28
    for col in "BCDE":
        ks.column_dimensions[col].width = 20

    # ---- HandCheck sheet ----
    hs = wb.create_sheet("HandCheck_20")
    heads = ["ticket_id", "created_at", "closed_at", "Excel hours = (closed-created)*24",
             "Pipeline hours (Python)", "Difference", "Result"]
    hs.append(heads)
    for c in hs[1]:
        c.font, c.fill = hdr_font, hdr_fill
    for i, row in enumerate(hc.itertuples(index=False), start=2):
        def parse(s):
            try:
                return datetime.strptime(s, "%Y-%m-%d %H:%M")
            except ValueError:
                return datetime.strptime(s, "%d-%b-%Y %H:%M")
        hs.cell(row=i, column=1, value=row.ticket_id)
        hs.cell(row=i, column=2, value=parse(row.raw_created_text)).number_format = "yyyy-mm-dd hh:mm"
        hs.cell(row=i, column=3, value=parse(row.raw_closed_text)).number_format = "yyyy-mm-dd hh:mm"
        hs.cell(row=i, column=4, value=f"=ROUND((C{i}-B{i})*24,2)").number_format = "0.00"
        hs.cell(row=i, column=5, value=float(row.pipeline_resolution_hours)).number_format = "0.00"
        hs.cell(row=i, column=6, value=f"=D{i}-E{i}").number_format = "0.00"
        hs.cell(row=i, column=7, value=f'=IF(ABS(F{i})<0.01,"OK","CHECK")')
    hs.cell(row=23, column=1, value="Matches").font = Font(name="Arial", bold=True)
    hs.cell(row=23, column=7, value='=COUNTIF(G2:G21,"OK")&" / 20"')
    hs["A25"] = ("Columns B,C come from the RAW CSV text (not the pipeline); column E is the pipeline's value. "
                 "Sample: 20 closed tickets, random seed 7.")
    hs["A25"].font = Font(name="Arial", italic=True, size=9)
    for i, w in enumerate([12, 18, 18, 30, 22, 12, 10], 1):
        hs.column_dimensions[get_column_letter(i)].width = w

    wb.save(REPORTS / "helpdesk_analysis.xlsx")


# ------------------------------------------------------------------ report
def pct(x):
    return f"{x:.2f}%"


def md_table(df):
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for _, row in df.iterrows():
        out.append("| " + " | ".join(str(v) for v in row) + " |")
    return "\n".join(out)


def build_report(k):
    dq = pd.read_csv(REPORTS / "data_quality_log.csv")
    rec = pd.read_csv(REPORTS / "reconciliation.csv")
    hc = pd.read_csv(REPORTS / "hand_check_20_tickets.csv")
    tr_path = REPORTS / "test_results.csv"
    tr = pd.read_csv(tr_path) if tr_path.exists() else None
    tests_line = (f"{int((tr.status == 'PASSED').sum())} of {len(tr)} automated tests pass "
                  f"(see `reports/test_results.csv`)." if tr is not None else
                  "Tests have not been run yet - run `python tests/test_pipeline.py`.")

    pri = pd.DataFrame(k["by_priority"]).T.reset_index().rename(columns={
        "index": "Priority", "tickets": "Closed tickets", "avg_resolution_hours": "Avg resolution (h)",
        "sla_breaches": "Breaches", "sla_breach_pct": "Breach %"})
    cat = pd.DataFrame(k["by_category"]).T.reset_index().rename(columns={
        "index": "Category", "tickets": "Closed tickets", "avg_resolution_hours": "Avg resolution (h)",
        "sla_breaches": "Breaches", "sla_breach_pct": "Breach %"})
    for t in (pri, cat):
        t["Closed tickets"] = t["Closed tickets"].astype(int)
        t["Breaches"] = t["Breaches"].astype(int)
    drivers = list(k["breach_drivers_ranked"].items())[:3]
    wk, wd, ro, nr = k["weekend"], k["weekday"], k["reopened"], k["not_reopened"]
    worst_cat = next(iter(k["by_category"].items()))
    best_cat = list(k["by_category"].items())[-1]
    p_crit = k["by_priority"]["Critical"]; p_low = k["by_priority"]["Low"]
    f3, s3 = k["agent_fastest_3"], k["agent_slowest_3"]
    rej_txt = "; ".join(f"{v} {a}" for a, v in k["rejected_by_reason"].items())
    checks_pass = int(rec["match"].sum())

    def trs(name):
        if tr is None or name not in set(tr.test):
            return "not run"
        return tr.loc[tr.test == name, "status"].iloc[0]

    md = f"""# PROJECT REPORT - IT Help-Desk Ticket Analysis

*Auto-built by `src/analyze.py` on {k['generated_at']}. Every number below is read from `reports/kpis.json`,
`reports/data_quality_log.csv`, `reports/reconciliation.csv` or `reports/hand_check_20_tickets.csv`.*

> **Data disclosure:** the dataset is **synthetic** (generated by `src/generate_data.py`, seed 42) with
> deliberately injected quality problems. Findings describe this simulated data, not a real organisation.
> To analyse a real help-desk dataset, place it in `data/raw/` using the same columns and re-run the pipeline.

## 1. Problem statement
An IT help-desk team wants to know whether it resolves tickets within its Service Level Agreement (SLA),
where it misses targets, and when demand peaks, so managers can staff and prioritise better.
This project builds an end-to-end pipeline (Python -> SQLite/Oracle SQL -> Excel -> Power BI) that answers:
1. What share of tickets breach their SLA, and for which priorities and categories?
2. How long do tickets take to resolve, and does this vary by weekday, channel, reopening or agent?
3. When are tickets raised (month, weekday, hour) and how big is the open backlog?

## 2. Data and scope
| Item | Value |
|---|---|
| Raw ticket rows (incl. duplicates) | {k['raw_rows']:,} |
| Clean tickets analysed | {k['total_tickets']:,} |
| Quarantined (untrusted) rows | {k['rejected_rows']:,} ({rej_txt}) |
| Period | 2025-01-01 to 2025-12-31 (cut-off 2025-12-31 23:59) |
| SLA targets | Critical 4 h, High 8 h, Medium 24 h, Low 72 h |

## 3. KPI definitions and results
| # | KPI | Definition | Value |
|---|---|---|---|
| 1 | Total tickets | Distinct tickets after cleaning | {k['total_tickets']:,} |
| 2 | Closed / Open | Has / has no `closed_at` | {k['closed_tickets']:,} / {k['open_tickets']:,} |
| 3 | Avg resolution time | mean((closed - created) in calendar hours), closed only | {k['avg_resolution_hours']} h |
| 4 | Median / P90 resolution | 50th / 90th percentile of same | {k['median_resolution_hours']} h / {k['p90_resolution_hours']} h |
| 5 | SLA breach % | closed tickets with resolution > SLA hours / closed tickets | {pct(k['sla_breach_pct'])} ({k['sla_breaches']:,} tickets) |
| 6 | Reopen rate | tickets with `reopen_count` > 0 / all tickets | {pct(k['reopen_rate_pct'])} |
| 7 | Avg satisfaction | mean 1-5 score (blank scores ignored) | {k['avg_satisfaction']} ({k['satisfaction_responses']:,} responses) |
| 8 | Weekend ticket share | created Sat/Sun / all tickets | {pct(k['weekend_ticket_share_pct'])} |

## 4. Data model (star schema)
![](reports/figures/09_star_schema.png)
Category, channel and requester department sit on the fact table as degenerate attributes.
DDL: `sql/schema.sql` (SQLite, with Oracle DDL in comments). 14 queries: `sql/queries.sql`.

## 5. Data cleaning and quality log
{md_table(dq[['step','issue','rows_affected','action','rows_remaining']])}

Rows with impossible or future dates are never silently deleted: they are saved with a reason in
`data/clean/tickets_rejected.csv`.

## 6. Verification
* **SQL vs pandas reconciliation:** {checks_pass} of {len(rec)} metrics match exactly (`reports/reconciliation.csv`).
* **Hand-check of 20 tickets:** resolution time re-computed from the raw text with an independent
  method; {int(hc['match'].sum())} of {len(hc)} match (`reports/hand_check_20_tickets.csv`, and as live Excel
  formulas in the `HandCheck_20` sheet of `reports/helpdesk_analysis.xlsx`).
* **Automated tests:** {tests_line}

## 7. Results
### 7.1 By priority (closed tickets)
{md_table(pri)}

![](reports/figures/02_breach_by_priority.png)

### 7.2 By category (closed tickets, worst breach rate first)
{md_table(cat)}

![](reports/figures/03_breach_by_category.png)

### 7.3 Volume over time
Peak month: **{k['peak_month']['month']}** ({k['peak_month']['tickets']} tickets); quietest:
**{k['quietest_month']['month']}** ({k['quietest_month']['tickets']}). Highest monthly breach rate:
**{k['worst_breach_month']['month']}** ({pct(k['worst_breach_month']['sla_breach_pct'])}).
Busiest weekday: **{k['busiest_weekday']['day']}** ({k['busiest_weekday']['tickets']} tickets); busiest hour:
**{k['busiest_hour']['hour']}:00-{k['busiest_hour']['hour']}:59** ({k['busiest_hour']['tickets']} tickets).

![](reports/figures/01_monthly_volume_and_breach.png)
![](reports/figures/05_heatmap_weekday_hour.png)

## 8. Insights (each backed by a chart above)
1. **Breach rate varies by priority.** Breach rates range from {pct(p_crit['sla_breach_pct'])} (Critical, 4 h target)
   to {pct(p_low['sla_breach_pct'])} (Low, 72 h target); see `02_breach_by_priority.png` and `06_resolution_distribution.png`.
2. **Category:** {worst_cat[0]} has the highest breach rate ({pct(worst_cat[1]['sla_breach_pct'])}); {best_cat[0]} the lowest
   ({pct(best_cat[1]['sla_breach_pct'])}); see `03_breach_by_category.png`.
3. **Weekend tickets are slower:** weekend-created tickets breach at {pct(wk['sla_breach_pct'])} (avg {wk['avg_resolution_hours']} h)
   vs {pct(wd['sla_breach_pct'])} (avg {wd['avg_resolution_hours']} h) on weekdays, while only {pct(k['weekend_ticket_share_pct'])}
   of tickets are created at weekends; see `07_weekend_and_reopen.png`.
4. **Reopened tickets:** {pct(ro['sla_breach_pct'])} breach (avg {ro['avg_resolution_hours']} h) vs {pct(nr['sla_breach_pct'])}
   (avg {nr['avg_resolution_hours']} h) for tickets never reopened.
5. **Top 3 breach-rate drivers** (ranked by the percentage-point gap between the best and worst group within each factor):
   {'; '.join(f"({i+1}) {d} - gap {v['spread_pp']} pp, highest group {v['highest']} at {pct(v['highest_pct'])}, lowest {pct(v['lowest_pct'])}" for i, (d, v) in enumerate(drivers))}.
6. **Agents** (>= 50 closed tickets, {k['agents_ranked']} agents ranked): fastest average resolution -
   {', '.join(f"{a['agent_name']} ({a['avg_resolution_hours']} h)" for a in f3)}; slowest -
   {', '.join(f"{a['agent_name']} ({a['avg_resolution_hours']} h)" for a in s3)}. Agents get random tickets in this
   synthetic data, so differences reflect ticket mix and chance, not skill.
7. **Backlog:** {k['open_tickets']} tickets were still open at the cut-off
   (Critical {k['open_by_priority']['Critical']}, High {k['open_by_priority']['High']},
   Medium {k['open_by_priority']['Medium']}, Low {k['open_by_priority']['Low']}).

> Priority-level breach rates reflect the simulated resolution-time settings used to create the data. Treat this as a
> demonstration of method, and do not present these as facts about a real company.

## 9. Acceptance-criteria checklist
| Criterion (from project list #27) | Evidence | Status |
|---|---|---|
| Average resolution time correct | SQL = pandas; `test_sql_vs_pandas_reconciliation_all_match` | {trs('test_sql_vs_pandas_reconciliation_all_match')} |
| SLA breach % correct | `test_sla_flag_matches_rule`, `test_kpis_match_clean_data` | {trs('test_sla_flag_matches_rule')} / {trs('test_kpis_match_clean_data')} |
| Tickets by priority and category shown | sections 7.1, 7.2; `test_sql_priority_sums_to_closed` | {trs('test_sql_priority_sums_to_closed')} |
| Verify resolution time for 20 tickets | `test_hand_check_20_tickets` | {trs('test_hand_check_20_tickets')} |
| Reopened tickets handled | `reopen_count`, `is_reopened`; insight 4 | documented |
| Tickets with no close time handled | kept as open, excluded from SLA metrics (step 10) | {trs('test_open_tickets_excluded_from_sla')} |
| Weekend tickets handled | `is_weekend` flag; insight 3 | documented |

## 10. Power BI
Dashboard build guide, data model and all DAX measures: `powerbi/README.md`.
The `.pbix` must be built in Power BI Desktop (Windows) - it cannot be generated from code.

## 11. Limitations and next steps
* Synthetic data; real tickets have messier text, ticket history and business-hours SLA clocks.
* Resolution time uses a 24x7 calendar clock. A business-hours clock would change the numbers.
* Next steps: business-hours SLA, first-response-time KPI, forecasting weekly volume, real dataset swap-in.

## 12. How to reproduce
```
pip install -r requirements.txt
bash run_all.sh        # or run each script in src/ in order, then python tests/test_pipeline.py
```
"""
    (ROOT / "PROJECT_REPORT.md").write_text(md, encoding="utf-8")


# ------------------------------------------------------------------ main
def main():
    if "--report" in sys.argv:
        build_report(json.loads((REPORTS / "kpis.json").read_text()))
        print("Report rebuilt.")
        return
    df, closed = load()
    k = compute_kpis(df, closed)
    (REPORTS / "kpis.json").write_text(json.dumps(k, indent=2))
    make_figures(df, closed, k)
    hc = hand_check_20(closed)
    build_excel(df, hc)
    build_report(k)
    print(f"KPIs: {k['total_tickets']} tickets, avg resolution {k['avg_resolution_hours']} h, "
          f"SLA breach {k['sla_breach_pct']}%. Hand-check {int(hc.match.sum())}/20.")


if __name__ == "__main__":
    main()
