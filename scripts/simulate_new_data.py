"""Append the next day(s) of synthetic DbSize rows, from the last date in ADX
up to today (UTC).

Each database continues its pattern from generate_synthetic_db_growth.py
(same DATABASES specs): growth = (base + accel * t) x weekly batch factor x
(1 + noise), where t counts days since that database's first row in ADX, and
the series continues from the last SizeGB in ADX. Noise comes from a
generator seeded with (SEED, database, date), so a given day always gets the
same value no matter when or how often the script runs.

No jumps are added unless planned in PLANNED_LOADS (empty by default; crm's
migration jump was a one-off in the history).

Capacity expansion: when a database's size passes EXPAND_AT (90%) of its
CapacityGB, its CapacityGB is raised by EXPAND_BY (50%) from that day on, and
the expansion is logged ("expansion: ..."). The current capacity is read from
the database's latest DbSize row, so the decision depends only on the data
already in ADX and the seeded growth: re-running gives the same expansion on
the same day and never expands twice for the same crossing.

Idempotent: only dates after the latest DbSize timestamp are generated, and
each day is ingested with an ingest-by tag (DbSize/sim/<date>) plus
ingest-if-not-exists, so running twice on the same day adds nothing, even if
the first run's rows have not landed yet.

VmCpu is not extended: it is a fixed 30-day historical trace.

Usage:
  python scripts/simulate_new_data.py --dry-run
  python scripts/simulate_new_data.py
  python scripts/simulate_new_data.py --end-date 2026-12-10 --dry-run   # preview future days
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adx_common  # noqa: E402
from generate_synthetic_db_growth import BATCH_DAYS, DATABASES, SEED  # noqa: E402

COLUMNS = ["Timestamp", "ServerName", "DatabaseName", "SizeGB", "CapacityGB"]

# Planned one-time loads: {("server", "database", "YYYY-MM-DD"): extra GB}
PLANNED_LOADS: dict[tuple[str, str, str], float] = {}

# Capacity expansion: at >= EXPAND_AT x CapacityGB, multiply capacity by EXPAND_BY
EXPAND_AT = 0.90
EXPAND_BY = 1.5


@dataclass
class SimResult:
    rows: pd.DataFrame
    last_in_adx: pd.Timestamp | None
    end_date: pd.Timestamp


def today_utc() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc).date())


def adx_state(client) -> pd.DataFrame:
    df = adx_common.query(client, """
        DbSize
        | summarize arg_max(Timestamp, SizeGB, CapacityGB), FirstDay = min(Timestamp) by ServerName, DatabaseName
        | project ServerName, DatabaseName, FirstDay, LastDay = Timestamp, LastSizeGB = SizeGB, CapacityGB
    """)
    for col in ("FirstDay", "LastDay"):
        df[col] = pd.to_datetime(df[col], utc=True).dt.tz_localize(None).dt.normalize()
    return df


def growth_for_day(spec: dict, db_index: int, day: pd.Timestamp, t: int) -> float:
    base = spec["growth_gb_per_day"] + spec["accel"] * t
    n_batch = len(BATCH_DAYS)
    weekday_share = 7 / ((7 - n_batch) + n_batch * spec["batch_factor"])
    season = spec["batch_factor"] * weekday_share if day.day_of_week in BATCH_DAYS else weekday_share
    rng = np.random.default_rng([SEED, db_index, day.toordinal()])
    growth = base * season * (1 + rng.normal(0, spec["noise"]))
    if spec.get("jump_day") == t:
        growth += spec["jump_gb"]
    growth += PLANNED_LOADS.get((spec["server"], spec["database"], day.strftime("%Y-%m-%d")), 0.0)
    return max(growth, -0.1)


def simulate(state: pd.DataFrame, end_date: pd.Timestamp) -> pd.DataFrame:
    rows = []
    known = {(s["server"], s["database"]): (i, s) for i, s in enumerate(DATABASES)}
    for r in state.itertuples(index=False):
        key = (r.ServerName, r.DatabaseName)
        if key not in known:
            print(f"  warning: {key[0]}/{key[1]} has no spec in generate_synthetic_db_growth.py; skipped")
            continue
        idx, spec = known[key]
        size = float(r.LastSizeGB)
        capacity = float(r.CapacityGB)
        for day in pd.date_range(r.LastDay + pd.Timedelta(days=1), end_date, freq="D"):
            t = (day - r.FirstDay).days
            # Rounded like the stored SizeGB, so one multi-day run equals several daily runs
            size = round(size + growth_for_day(spec, idx, day, t), 3)
            if size >= EXPAND_AT * capacity:
                new_capacity = round(capacity * EXPAND_BY, 1)
                print(f"  expansion: {r.ServerName}/{r.DatabaseName} on {day.date()}: size {size:.1f} GB is "
                      f"{100 * size / capacity:.1f}% of {capacity:g} GB -> CapacityGB {new_capacity:g} GB from this day on")
                capacity = new_capacity
            rows.append((day, r.ServerName, r.DatabaseName, size, capacity))
    missing = set(known) - set(zip(state.ServerName, state.DatabaseName))
    for server, db in sorted(missing):
        print(f"  warning: {server}/{db} has no rows in DbSize; run generate_synthetic_db_growth.py + ingest.py first")
    return pd.DataFrame(rows, columns=COLUMNS)


def run(end_date: pd.Timestamp | None = None, dry_run: bool = False) -> SimResult:
    end_date = end_date or today_utc()
    if end_date > today_utc() and not dry_run:
        sys.exit(f"--end-date {end_date.date()} is in the future; only allowed with --dry-run")
    with adx_common.query_client() as qc:
        state = adx_state(qc)
    last = state["LastDay"].max() if len(state) else None
    print(f"DbSize in {adx_common.database()}: {len(state)} databases, latest day "
          f"{last.date() if last is not None else '-'}; simulating through {end_date.date()} (UTC)")

    new = simulate(state, end_date)
    if new.empty:
        print("Up to date: no new DbSize rows to add.")
        return SimResult(new, last, end_date)

    days = sorted(new["Timestamp"].unique())
    print(f"{len(new)} new rows over {len(days)} day(s), "
          f"{pd.Timestamp(days[0]).date()} .. {pd.Timestamp(days[-1]).date()}:")
    print(new.assign(Timestamp=new["Timestamp"].dt.strftime("%Y-%m-%d")).to_string(index=False))

    if dry_run:
        print("[dry-run] nothing ingested.")
        return SimResult(new, last, end_date)

    client = adx_common.ingest_client()
    try:
        for day, chunk in new.groupby("Timestamp"):
            tag = f"DbSize/sim/{pd.Timestamp(day):%Y-%m-%d}"
            adx_common.ingest_df(client, chunk, "DbSize", COLUMNS, tag)
            print(f"  queued DbSize: {len(chunk)} rows (tag {tag})")
    finally:
        client.close()
    print("Ingestion is queued; rows land after the table's batching window.")
    return SimResult(new, last, end_date)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--end-date", help="Last day to simulate (YYYY-MM-DD, UTC); default: today")
    parser.add_argument("--dry-run", action="store_true", help="Show the rows without ingesting")
    args = parser.parse_args()
    end = pd.Timestamp(args.end_date) if args.end_date else None
    run(end, args.dry_run)


if __name__ == "__main__":
    main()
