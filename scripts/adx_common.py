"""Shared ADX helpers for the Phase 4 pipeline scripts.

Credentials come from the environment (a local .env is loaded if present; in
GitHub Actions they come from repository secrets):
  query   ADX_CLUSTER_URI, AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET   (Viewer)
  ingest  ADX_INGEST_URI, AZURE_TENANT_ID, INGEST_CLIENT_ID, INGEST_CLIENT_SECRET  (Ingestor)
Secret values are never printed.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")

QUERY_ENV = ["ADX_CLUSTER_URI", "AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"]
INGEST_ENV = ["ADX_INGEST_URI", "AZURE_TENANT_ID", "INGEST_CLIENT_ID", "INGEST_CLIENT_SECRET"]


def database() -> str:
    return os.getenv("ADX_DATABASE") or "ForecastDB"


def _require(names: list[str]) -> None:
    missing = [k for k in names if not os.getenv(k)]
    if missing:
        sys.exit(f"Missing environment variables: {', '.join(missing)} (see .env.example)")


def query_client():
    from azure.kusto.data import KustoClient, KustoConnectionStringBuilder

    _require(QUERY_ENV)
    kcsb = KustoConnectionStringBuilder.with_aad_application_key_authentication(
        os.environ["ADX_CLUSTER_URI"], os.environ["AZURE_CLIENT_ID"],
        os.environ["AZURE_CLIENT_SECRET"], os.environ["AZURE_TENANT_ID"])
    return KustoClient(kcsb)


def ingest_client():
    from azure.kusto.data import KustoConnectionStringBuilder
    from azure.kusto.ingest import QueuedIngestClient

    _require(INGEST_ENV)
    kcsb = KustoConnectionStringBuilder.with_aad_application_key_authentication(
        os.environ["ADX_INGEST_URI"], os.environ["INGEST_CLIENT_ID"],
        os.environ["INGEST_CLIENT_SECRET"], os.environ["AZURE_TENANT_ID"])
    return QueuedIngestClient(kcsb)


def query(client, kql: str) -> pd.DataFrame:
    from azure.kusto.data.helpers import dataframe_from_result_table

    return dataframe_from_result_table(client.execute(database(), kql).primary_results[0])


def table_exists(client, table: str) -> bool:
    return not query(client, f".show tables | where TableName == '{table}' | count")["Count"].eq(0).all()


def ingest_df(client, df: pd.DataFrame, table: str, columns: list[str], tag: str) -> None:
    """Queue one CSV ingestion, tagged and skipped if that tag already exists."""
    from azure.kusto.data.data_format import DataFormat
    from azure.kusto.ingest import IngestionProperties

    out = df[columns].copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = pd.to_datetime(out[col], utc=True).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    props = IngestionProperties(database=database(), table=table, data_format=DataFormat.CSV,
                                ingest_by_tags=[tag], ingest_if_not_exists=[tag])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{table}.csv"
        out.to_csv(path, index=False, header=False, na_rep="")
        client.ingest_from_file(str(path), ingestion_properties=props)
