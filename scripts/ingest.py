"""Queue the processed data for ingestion into ForecastDB.

Uses queued ingestion with the ingestor app registration from .env
(ADX_INGEST_URI, AZURE_TENANT_ID, INGEST_CLIENT_ID, INGEST_CLIENT_SECRET).

Each source is tagged (ingest-by:<tag>) and sent with ingest-if-not-exists, so
running the script twice does not duplicate data:
  VmCpu   one ingestion per parquet part, tagged by part number and timestamp anchor
  VmInfo  tagged by a hash of the file contents
  DbSize  tagged by a hash of the file contents
If you regenerate a file with different contents (e.g. a new run date), clear
the table first as admin (`.clear table DbSize data`) or you will get both
versions side by side.

Queued ingestion is asynchronous: rows appear after the table's batching
window (30 s, see kql/01_create_tables.kql). The ingestor role cannot query,
so check results with kql/02_validate_data.kql.

Usage:
  python scripts/ingest.py --table DbSize
  python scripts/ingest.py --table all
  python scripts/ingest.py --table VmCpu --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_DIR = REPO_ROOT / "data" / "processed"
VM_CPU_PARTS = PROCESSED_DIR / "vm_cpu"
VM_INFO_PATH = PROCESSED_DIR / "vm_info.csv"
DB_SIZE_PATH = PROCESSED_DIR / "db_size.csv"
METADATA_PATH = REPO_ROOT / "data" / "trace_metadata.json"

# Column order must match the table definitions in kql/01_create_tables.kql.
TABLE_COLUMNS = {
    "VmCpu": ["Timestamp", "VmId", "VmLabel", "MinCpu", "MaxCpu", "AvgCpu"],
    "VmInfo": ["VmId", "VmLabel", "VmCategory", "CoreBucket", "MemoryBucket"],
    "DbSize": ["Timestamp", "ServerName", "DatabaseName", "SizeGB", "CapacityGB"],
}
REQUIRED_ENV = ["ADX_INGEST_URI", "AZURE_TENANT_ID", "INGEST_CLIENT_ID", "INGEST_CLIENT_SECRET"]


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def batches_for(table: str) -> list[tuple[str, pd.DataFrame]]:
    """Return (tag, dataframe) pairs to ingest for a table."""
    if table == "VmCpu":
        parts = sorted(VM_CPU_PARTS.glob("part-*.parquet"))
        if not parts:
            sys.exit(f"No parquet parts in {VM_CPU_PARTS}; run prepare_azure_vm_trace.py first")
        anchor = json.loads(METADATA_PATH.read_text())["anchor_utc"]
        return [(f"VmCpu/{p.stem}/{anchor}", pd.read_parquet(p)) for p in parts]

    path = VM_INFO_PATH if table == "VmInfo" else DB_SIZE_PATH
    if not path.exists():
        script = ("prepare_azure_vm_trace.py" if table == "VmInfo"
                  else "generate_synthetic_db_growth.py")
        sys.exit(f"{path} not found; run scripts/{script} first")
    return [(f"{table}/{file_hash(path)}", pd.read_csv(path, dtype=str))]


def to_csv(df: pd.DataFrame, table: str, dest: Path) -> None:
    df = df[TABLE_COLUMNS[table]].copy()
    if "Timestamp" in df:
        df["Timestamp"] = pd.to_datetime(df["Timestamp"], utc=True).dt.strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    df.to_csv(dest, index=False, header=False)


def make_client():
    from azure.kusto.data import KustoConnectionStringBuilder
    from azure.kusto.ingest import QueuedIngestClient

    load_dotenv(REPO_ROOT / ".env")
    missing = [k for k in REQUIRED_ENV if not os.getenv(k)]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)} (see .env.example)")

    kcsb = KustoConnectionStringBuilder.with_aad_application_key_authentication(
        os.environ["ADX_INGEST_URI"],
        os.environ["INGEST_CLIENT_ID"],
        os.environ["INGEST_CLIENT_SECRET"],
        os.environ["AZURE_TENANT_ID"],
    )
    return QueuedIngestClient(kcsb)


def ingest_table(client, database: str, table: str, dry_run: bool) -> int:
    from azure.kusto.data.data_format import DataFormat
    from azure.kusto.ingest import IngestionProperties

    total = 0
    for tag, df in batches_for(table):
        rows = len(df)
        total += rows
        if dry_run:
            print(f"  [dry-run] {table}: {rows:,} rows (tag {tag})")
            continue
        props = IngestionProperties(
            database=database,
            table=table,
            data_format=DataFormat.CSV,
            ingest_by_tags=[tag],
            ingest_if_not_exists=[tag],
        )
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / f"{table}.csv"
            to_csv(df, table, csv_path)
            client.ingest_from_file(str(csv_path), ingestion_properties=props)
        print(f"  queued {table}: {rows:,} rows (tag {tag})")
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", required=True, choices=[*TABLE_COLUMNS, "all"],
                        help="Table to ingest, or 'all'")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be ingested without connecting to ADX")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    database = os.getenv("ADX_DATABASE", "ForecastDB")
    tables = list(TABLE_COLUMNS) if args.table == "all" else [args.table]

    client = None if args.dry_run else make_client()
    counts = {}
    try:
        for table in tables:
            print(f"{table} -> {database}")
            counts[table] = ingest_table(client, database, table, args.dry_run)
    finally:
        if client is not None:
            client.close()

    print("\nRows submitted:")
    for table, n in counts.items():
        print(f"  {table:<7} {n:>10,}")
    if not args.dry_run:
        print("Ingestion is queued; rows should appear within about a minute. "
              "Check with kql/02_validate_data.kql.")


if __name__ == "__main__":
    main()
