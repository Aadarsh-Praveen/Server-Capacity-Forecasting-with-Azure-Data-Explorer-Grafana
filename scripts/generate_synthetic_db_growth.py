"""Generate synthetic daily database sizes for storage capacity forecasting.

180 days of one reading per database per day (00:00 UTC), ending on the run
date. Each database follows a different growth pattern:

  sql-prod-01 / orders      steady linear growth
  sql-prod-01 / telemetry   accelerating growth, on track to hit capacity in ~60 days
  sql-prod-01 / crm         linear growth with a one-time jump from a data migration
  sql-prod-02 / analytics   linear growth with strong weekly batch loads
  sql-prod-02 / config      nearly flat

All databases grow more on batch days (Saturday/Sunday) than on weekdays and
have small day-to-day noise. A fixed seed makes the values reproducible; only
the dates move with the run date (or --end-date).

Usage:
  python scripts/generate_synthetic_db_growth.py
  python scripts/generate_synthetic_db_growth.py --end-date 2026-12-02
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

DAYS = 180
SEED = 7
BATCH_DAYS = {5, 6}  # Saturday, Sunday (Monday = 0)

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = REPO_ROOT / "data" / "processed" / "db_size.csv"

# growth_gb_per_day: base daily growth at day 0
# accel: extra growth per day added each day (growth_t = base + accel * t)
# jump_day / jump_gb: one-time migration load
# batch_factor: growth multiplier on batch days relative to weekdays
# noise: std dev of daily growth noise, as a fraction of that day's growth
DATABASES = [
    dict(server="sql-prod-01", database="orders", start_gb=220.0, capacity_gb=750.0,
         growth_gb_per_day=1.2, accel=0.0, batch_factor=2.0, noise=0.25),
    dict(server="sql-prod-01", database="telemetry", start_gb=120.0, capacity_gb=800.0,
         growth_gb_per_day=0.6, accel=0.02, batch_factor=2.5, noise=0.2),
    dict(server="sql-prod-01", database="crm", start_gb=90.0, capacity_gb=400.0,
         growth_gb_per_day=0.35, accel=0.0, jump_day=110, jump_gb=85.0,
         batch_factor=1.8, noise=0.3),
    dict(server="sql-prod-02", database="analytics", start_gb=400.0, capacity_gb=1200.0,
         growth_gb_per_day=1.6, accel=0.0, batch_factor=4.0, noise=0.2),
    dict(server="sql-prod-02", database="config", start_gb=12.0, capacity_gb=50.0,
         growth_gb_per_day=0.004, accel=0.0, batch_factor=1.5, noise=1.0),
]


def simulate(spec: dict, dates: pd.DatetimeIndex, rng: np.random.Generator) -> pd.DataFrame:
    t = np.arange(len(dates))
    base = spec["growth_gb_per_day"] + spec["accel"] * t

    # Weekly seasonality: scale growth so batch days get batch_factor x weekday
    # growth while the weekly average stays at `base`.
    is_batch = np.isin(dates.day_of_week, list(BATCH_DAYS))
    n_batch = len(BATCH_DAYS)
    weekday_share = 7 / ((7 - n_batch) + n_batch * spec["batch_factor"])
    season = np.where(is_batch, spec["batch_factor"] * weekday_share, weekday_share)

    growth = base * season * (1 + rng.normal(0, spec["noise"], len(t)))
    if "jump_day" in spec:
        growth[spec["jump_day"]] += spec["jump_gb"]
    growth[0] = 0.0

    # Small cleanups/compaction can shrink a database a little, but not below
    # a fraction of a GB per day.
    growth = np.maximum(growth, -0.1)
    size = spec["start_gb"] + np.cumsum(growth)

    return pd.DataFrame({
        "Timestamp": dates,
        "ServerName": spec["server"],
        "DatabaseName": spec["database"],
        "SizeGB": size.round(3),
        "CapacityGB": spec["capacity_gb"],
    })


def days_to_capacity(df: pd.DataFrame, window: int = 28) -> float | None:
    """Rough check: extrapolate the last `window` days' average growth."""
    recent = df.tail(window)
    rate = (recent["SizeGB"].iloc[-1] - recent["SizeGB"].iloc[0]) / (window - 1)
    headroom = df["CapacityGB"].iloc[-1] - df["SizeGB"].iloc[-1]
    if rate <= 0:
        return None
    return headroom / rate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--end-date", default=None,
                        help="Last day (YYYY-MM-DD, UTC); default: today")
    args = parser.parse_args()

    end = (datetime.strptime(args.end_date, "%Y-%m-%d") if args.end_date
           else datetime.now(timezone.utc).replace(tzinfo=None))
    end = pd.Timestamp(end).normalize()
    dates = pd.date_range(end=end, periods=DAYS, freq="D")

    rng = np.random.default_rng(SEED)
    frames = [simulate(spec, dates, rng) for spec in DATABASES]
    df = pd.concat(frames, ignore_index=True)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_PATH, index=False, date_format="%Y-%m-%dT%H:%M:%SZ")

    print(f"Wrote {len(df):,} rows to {OUT_PATH.relative_to(REPO_ROOT)} "
          f"({dates[0].date()} .. {dates[-1].date()})")
    summary = []
    for f in frames:
        eta = days_to_capacity(f)
        summary.append({
            "Server": f["ServerName"].iloc[0],
            "Database": f["DatabaseName"].iloc[0],
            "StartGB": f["SizeGB"].iloc[0],
            "EndGB": f["SizeGB"].iloc[-1],
            "CapacityGB": f["CapacityGB"].iloc[-1],
            "UsedPct": round(100 * f["SizeGB"].iloc[-1] / f["CapacityGB"].iloc[-1], 1),
            "DaysToFull(linear, last 28d)": round(eta) if eta is not None else "-",
        })
    print(pd.DataFrame(summary).to_string(index=False))


if __name__ == "__main__":
    main()
