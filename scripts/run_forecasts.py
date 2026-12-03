"""Precompute forecasts: run the stored forecast functions and append the
forecast rows to the result tables (kql/07_create_forecast_tables.kql).

  ForecastVmCpu()              -> CpuForecastResults  (future hours only)
  ForecastDbSize(90, "both")   -> DbForecastResults   (forecast series incl. day-0 anchor, no history)
  DbDaysUntilFull(90, "both")  -> DbCapacityResults

Queries run with the Viewer app, ingestion with the Ingestor app. Every run
gets a RunId and GeneratedAt (UTC) and is appended; nothing is overwritten.

Idempotent per UTC day: the RunId is the date (e.g. 2026-12-03). A table
that already has a run generated today is skipped, and each ingestion is
tagged Forecast/<table>/<RunId> with ingest-if-not-exists, so a second run
the same day adds nothing. --force adds a new run with a time-stamped RunId
(e.g. 2026-12-03T141500Z).

Usage:
  python scripts/run_forecasts.py --dry-run
  python scripts/run_forecasts.py
  python scripts/run_forecasts.py --force
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adx_common  # noqa: E402

HORIZON_DAYS = 90

# Result table -> (source query, column order of the table after RunId, GeneratedAt)
TABLES = {
    "CpuForecastResults": (
        "ForecastVmCpu() | where isnull(Actual) and isnotnull(Lower)",
        ["Timestamp", "VmLabel", "Forecast", "Lower", "Upper", "PeakForecast"],
    ),
    "DbForecastResults": (
        f'ForecastDbSize({HORIZON_DAYS}, "both") | where Method != "actual"',
        ["Timestamp", "ServerName", "DatabaseName", "Method", "Forecast", "Lower", "Upper", "CapacityGB"],
    ),
    "DbCapacityResults": (
        f'DbDaysUntilFull({HORIZON_DAYS}, "both")',
        ["ServerName", "DatabaseName", "Method", "LatestSizeGB", "CapacityGB", "UsedPct",
         "DaysUntilFull", "FullDate", "SizeAtHorizonGB", "Status"],
    ),
}


def runs_today(qc, table: str, day_start: datetime) -> list[str] | None:
    """RunIds generated today in `table`, or None if the table does not exist."""
    if not adx_common.table_exists(qc, table):
        return None
    df = adx_common.query(qc, f"{table} | where GeneratedAt >= datetime({day_start:%Y-%m-%d}) "
                              "| distinct RunId")
    return sorted(df["RunId"].tolist())


def summarize(table: str, df: pd.DataFrame) -> str:
    if df.empty:
        return "no rows"
    if table == "CpuForecastResults":
        return (f"{df['VmLabel'].nunique()} VMs, {df['Timestamp'].min():%Y-%m-%d %H:%M} .. "
                f"{df['Timestamp'].max():%Y-%m-%d %H:%M} UTC")
    if table == "DbForecastResults":
        return (f"{df['DatabaseName'].nunique()} databases x {df['Method'].nunique()} methods "
                f"({', '.join(sorted(df['Method'].unique()))}), "
                f"{df['Timestamp'].min():%Y-%m-%d} .. {df['Timestamp'].max():%Y-%m-%d}")
    full = df.dropna(subset=["DaysUntilFull"])
    alerts = ", ".join(f"{r.DatabaseName}/{r.Method} in {int(r.DaysUntilFull)}d" for r in full.itertuples()) or "none"
    return f"{len(df)} database x method rows; full within {HORIZON_DAYS} days: {alerts}"


def run(dry_run: bool = False, force: bool = False) -> dict[str, int]:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    day_start = now.replace(hour=0, minute=0, second=0)
    run_id = f"{now:%Y-%m-%dT%H%M%SZ}" if force else f"{now:%Y-%m-%d}"
    generated_at = pd.Timestamp(now)
    print(f"RunId {run_id}, GeneratedAt {now:%Y-%m-%dT%H:%M:%SZ}, database {adx_common.database()}"
          + (" [dry-run]" if dry_run else ""))

    results: dict[str, pd.DataFrame] = {}
    with adx_common.query_client() as qc:
        for table, (kql, columns) in TABLES.items():
            existing = runs_today(qc, table, day_start)
            if existing is None:
                if not dry_run:
                    sys.exit(f"Table {table} does not exist; run kql/07_create_forecast_tables.kql first")
                print(f"  note: {table} does not exist yet (kql/07_create_forecast_tables.kql)")
            elif existing and not force:
                print(f"  {table}: today's run already exists ({', '.join(existing)}); skipped (use --force)")
                continue
            df = adx_common.query(qc, kql)
            df.insert(0, "GeneratedAt", generated_at)
            df.insert(0, "RunId", run_id)
            results[table] = df[["RunId", "GeneratedAt", *columns]]

    counts = {t: len(df) for t, df in results.items()}
    print("\nForecast rows:")
    for table, df in results.items():
        print(f"  {table:<19} {len(df):>6,}   {summarize(table, df)}")

    if dry_run:
        for table, df in results.items():
            print(f"\n{table} (first 3 rows):")
            print(df.head(3).to_string(index=False))
        print("\n[dry-run] nothing ingested.")
        return counts
    if not results:
        print("Nothing to do.")
        return counts

    client = adx_common.ingest_client()
    try:
        for table, df in results.items():
            tag = f"Forecast/{table}/{run_id}"
            adx_common.ingest_df(client, df, table, list(df.columns), tag)
            print(f"  queued {table}: {len(df):,} rows (tag {tag})")
    finally:
        client.close()
    print("Ingestion is queued; check with: union withsource=T *ForecastResults, DbCapacityResults "
          "| summarize count() by T, RunId")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="Query and show results without ingesting")
    parser.add_argument("--force", action="store_true", help="Add a new run even if today's run exists")
    args = parser.parse_args()
    run(args.dry_run, args.force)


if __name__ == "__main__":
    main()
