"""
generate_data.py
Creates a reproducible, SYNTHETIC IT help-desk dataset (seed fixed) in data/raw/.

IMPORTANT (be honest in your viva / report):
  This data is simulated, not real. Every number in the project is computed
  from the files this script writes - nothing is typed in by hand.
  To use a real dataset (e.g. a Kaggle help-desk CSV), drop it into data/raw/
  with the same column names (or edit the COLUMN MAP in clean_data.py).

Dirty-data issues deliberately injected (so cleaning has real work to do):
  - exact duplicate rows
  - priority text in mixed case / extra spaces / aliases (P1, urgent ...)
  - created_at in two formats (ISO and '05-Mar-2025 14:30')
  - closed_at earlier than created_at (impossible)
  - created_at in the future (after the data cut-off)
  - missing closed_at (still open tickets)
  - missing agent_id
  - missing satisfaction scores (natural, ~30%)
"""
import numpy as np
import pandas as pd
from pathlib import Path

SEED = 42
N_TICKETS = 5000
START = pd.Timestamp("2025-01-01")
END = pd.Timestamp("2025-12-31 23:59")     # data cut-off ("as of" date)

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

PRIORITIES = ["Critical", "High", "Medium", "Low"]
PRIORITY_P = [0.05, 0.20, 0.50, 0.25]
# median resolution hours per priority (before category / weekend effects)
PRIORITY_MEDIAN_H = {"Critical": 3.0, "High": 6.0, "Medium": 16.0, "Low": 40.0}

CATEGORIES = ["Network", "Hardware", "Software", "Access/Login", "Email", "Printer", "Security"]
CATEGORY_P = [0.14, 0.15, 0.25, 0.20, 0.10, 0.10, 0.06]
CATEGORY_MULT = {"Network": 1.3, "Hardware": 1.5, "Software": 1.0, "Access/Login": 0.6,
                 "Email": 0.8, "Printer": 1.1, "Security": 1.2}

CHANNELS = ["Portal", "Email", "Phone", "Chat"]
CHANNEL_P = [0.40, 0.25, 0.20, 0.15]
DEPTS = ["Finance", "HR", "Sales", "Engineering", "Operations", "Marketing", "Legal"]

AGENTS = [  # agent_id, name, team
    ("A001", "Aarav Sharma", "Tier 1"), ("A002", "Diya Verma", "Tier 1"),
    ("A003", "Rohan Gupta", "Tier 1"), ("A004", "Ishita Singh", "Tier 1"),
    ("A005", "Kabir Mehta", "Tier 1"), ("A006", "Ananya Iyer", "Tier 2"),
    ("A007", "Vihaan Nair", "Tier 2"), ("A008", "Saanvi Reddy", "Tier 2"),
    ("A009", "Arjun Kapoor", "Tier 2"), ("A010", "Meera Joshi", "Tier 2"),
    ("A011", "Neel Bhatia", "Network Ops"), ("A012", "Riya Malhotra", "Network Ops"),
    ("A013", "Yash Khanna", "Network Ops"), ("A014", "Tara Desai", "Security"),
    ("A015", "Dev Patel", "Security"),
]


def main() -> None:
    rng = np.random.default_rng(SEED)
    RAW.mkdir(parents=True, exist_ok=True)

    # ---- created_at: more tickets Mon-Fri, office hours; Sep/Jan busier ----
    days = pd.date_range(START, END.normalize(), freq="D")
    month_w = np.array([1.2, 1.0, 1.0, 0.95, 0.95, 0.9, 0.9, 1.0, 1.25, 1.05, 1.0, 0.9])
    dow_w = np.array([1.2, 1.15, 1.1, 1.05, 1.0, 0.25, 0.20])           # Mon..Sun
    w = np.array([month_w[d.month - 1] * dow_w[d.dayofweek] for d in days])
    w = w / w.sum()
    day_idx = rng.choice(len(days), size=N_TICKETS, p=w)
    hour_p = np.array([1, 1, 1, 1, 1, 2, 3, 6, 10, 12, 12, 11, 8, 9, 11, 11, 9, 7, 4, 3, 2, 2, 1, 1], float)
    hour_p /= hour_p.sum()
    hours = rng.choice(24, size=N_TICKETS, p=hour_p)
    minutes = rng.integers(0, 60, N_TICKETS)
    created = pd.to_datetime(days[day_idx]) + pd.to_timedelta(hours, "h") + pd.to_timedelta(minutes, "m")

    priority = rng.choice(PRIORITIES, size=N_TICKETS, p=PRIORITY_P)
    category = rng.choice(CATEGORIES, size=N_TICKETS, p=CATEGORY_P)
    channel = rng.choice(CHANNELS, size=N_TICKETS, p=CHANNEL_P)
    dept = rng.choice(DEPTS, size=N_TICKETS)
    agent_ids = [a[0] for a in AGENTS]
    agent = rng.choice(agent_ids, size=N_TICKETS)

    # ---- resolution time (hours): lognormal around a priority median ----
    base = np.array([PRIORITY_MEDIAN_H[p] for p in priority])
    cat_m = np.array([CATEGORY_MULT[c] for c in category])
    weekend = np.asarray(created.dayofweek >= 5)
    wk_m = np.where(weekend, 1.4, 1.0)
    reopen_count = rng.choice([0, 1, 2], size=N_TICKETS, p=[0.92, 0.065, 0.015])
    re_m = 1 + 0.6 * reopen_count
    res_h = base * cat_m * wk_m * re_m * rng.lognormal(0, 0.55, N_TICKETS)
    closed = created + pd.to_timedelta(np.round(res_h * 60), "m")

    sat = rng.choice([1, 2, 3, 4, 5], size=N_TICKETS, p=[0.05, 0.10, 0.20, 0.35, 0.30]).astype(float)
    sat[rng.random(N_TICKETS) < 0.30] = np.nan

    df = pd.DataFrame({
        "ticket_id": [f"TKT-{i:05d}" for i in range(1, N_TICKETS + 1)],
        "created_at": created, "closed_at": closed,
        "priority": priority, "category": category, "channel": channel,
        "agent_id": agent, "requester_dept": dept,
        "reopen_count": reopen_count, "satisfaction": sat,
    })

    # tickets that would close after the cut-off are still open on the cut-off date
    df.loc[df["closed_at"] > END, "closed_at"] = pd.NaT

    # ======================= inject dirty data =======================
    n = len(df)
    def pick(frac):
        return rng.choice(n, size=int(n * frac), replace=False)

    # (1) extra open tickets with no close time
    df.loc[pick(0.01), "closed_at"] = pd.NaT
    # (2) closed before created (impossible)
    idx = pick(0.006)
    ok = df.loc[idx, "closed_at"].notna().to_numpy()
    idx = idx[ok]
    df.loc[idx, "closed_at"] = df.loc[idx, "created_at"] - pd.to_timedelta(rng.integers(1, 48, len(idx)), "h")
    # (3) future created dates (after cut-off)
    idx = pick(0.004)
    df.loc[idx, "created_at"] = END + pd.to_timedelta(rng.integers(24, 24 * 90, len(idx)), "h")
    df.loc[idx, "closed_at"] = pd.NaT
    # (4) missing agent
    df.loc[pick(0.012), "agent_id"] = np.nan

    # ---- convert to text, then dirty text columns ----
    out = df.copy()
    out["created_at"] = out["created_at"].dt.strftime("%Y-%m-%d %H:%M")
    out["closed_at"] = out["closed_at"].dt.strftime("%Y-%m-%d %H:%M")
    # (5) alternate date format for ~4% of created_at
    idx = pick(0.04)
    out.loc[idx, "created_at"] = pd.to_datetime(out.loc[idx, "created_at"]).dt.strftime("%d-%b-%Y %H:%M")
    # (6) priority variants
    variants = {"Critical": ["critical", "CRITICAL", " Critical ", "P1", "Urgent"],
                "High": ["high", "HIGH", "High ", "P2"],
                "Medium": ["medium", "MEDIUM", " Medium", "P3", "Normal"],
                "Low": ["low", "LOW", "Low ", "P4"]}
    for i in pick(0.05):
        out.loc[i, "priority"] = rng.choice(variants[out.loc[i, "priority"]])
    # (7) exact duplicate rows (~1.5%)
    dups = out.iloc[rng.choice(n, size=int(n * 0.015), replace=False)]
    out = pd.concat([out, dups], ignore_index=True).sample(frac=1, random_state=SEED).reset_index(drop=True)

    out.to_csv(RAW / "tickets_raw.csv", index=False)
    pd.DataFrame(AGENTS, columns=["agent_id", "agent_name", "team"]).to_csv(RAW / "agents.csv", index=False)
    pd.DataFrame({"priority": PRIORITIES, "priority_rank": [1, 2, 3, 4],
                  "sla_hours": [4, 8, 24, 72]}).to_csv(RAW / "sla_policy.csv", index=False)
    print(f"Wrote {len(out)} raw ticket rows -> {RAW / 'tickets_raw.csv'}")


if __name__ == "__main__":
    main()
