"""Daily pipeline: simulate new DbSize days, wait for them to land, then
precompute forecasts.

  1. simulate_new_data.run()   append DbSize rows up to today (UTC)
  2. wait until DbSize's latest day in ADX reaches the newest simulated day
     (queued ingestion lands after the table's batching window: ~30 s with
     the optional policy, up to ~5 min without)
  3. run_forecasts.run()       append today's forecast run to the result tables

Both steps are idempotent per UTC day, so re-running the pipeline is safe.
Exits non-zero if the new rows do not land within --timeout, so forecasts are
never computed on stale data.

Usage:
  python scripts/daily_pipeline.py --dry-run
  python scripts/daily_pipeline.py
  python scripts/daily_pipeline.py --force-forecast
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adx_common  # noqa: E402
import run_forecasts  # noqa: E402
import simulate_new_data  # noqa: E402


def wait_for_db_size(target_day: pd.Timestamp, timeout_s: int, poll_s: int = 20) -> None:
    deadline = time.monotonic() + timeout_s
    with adx_common.query_client() as qc:
        while True:
            latest = adx_common.query(qc, "DbSize | summarize Latest = max(Timestamp)")["Latest"].iloc[0]
            latest = pd.Timestamp(latest).tz_localize(None) if latest.tzinfo else pd.Timestamp(latest)
            if latest >= target_day:
                print(f"DbSize has landed through {latest.date()}.")
                return
            if time.monotonic() >= deadline:
                sys.exit(f"Timed out after {timeout_s}s waiting for DbSize to reach {target_day.date()} "
                         f"(latest is {latest.date()}). Forecasts not run.")
            print(f"  waiting: DbSize latest day is {latest.date()}, expecting {target_day.date()} ...")
            time.sleep(poll_s)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="Run both steps without ingesting")
    parser.add_argument("--force-forecast", action="store_true",
                        help="Add a forecast run even if today's already exists")
    parser.add_argument("--timeout", type=int, default=900,
                        help="Seconds to wait for new DbSize rows to land (default 900)")
    args = parser.parse_args()

    print("== 1/3 Simulate new DbSize data")
    sim = simulate_new_data.run(dry_run=args.dry_run)

    print("\n== 2/3 Wait for ingestion")
    if args.dry_run:
        print("[dry-run] skipped.")
    elif sim.rows.empty:
        print("No new rows; nothing to wait for.")
    else:
        wait_for_db_size(sim.rows["Timestamp"].max(), args.timeout)

    print("\n== 3/3 Precompute forecasts")
    run_forecasts.run(dry_run=args.dry_run, force=args.force_forecast)


if __name__ == "__main__":
    main()
