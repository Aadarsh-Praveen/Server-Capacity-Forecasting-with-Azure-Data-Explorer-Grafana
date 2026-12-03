# Server Capacity Forecasting with Azure Data Explorer & Grafana

Forecast server CPU and database storage capacity using KQL time-series functions in Azure Data Explorer, visualized in Grafana.

## Setup

### Prerequisites
- Docker (Docker Desktop or Docker Engine with Compose v2)
- An Azure Data Explorer cluster (the free cluster works) with a database named `ForecastDB`
- A Microsoft Entra ID app registration (service principal) with a client secret, granted the **Viewer** role on `ForecastDB`

### Steps
1. Copy the env template and fill in your own values (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
2. Start Grafana:
   ```bash
   docker compose up -d
   ```
3. Open http://localhost:3001 and sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`.
4. Go to **Connections → Data sources → Add data source → Azure Data Explorer** and configure:
   - **Authentication:** App Registration — enter the tenant ID, client ID, and client secret from `.env`
   - **Default cluster URL:** your `ADX_CLUSTER_URI`
   - **Default database:** `ForecastDB`
5. Click **Save & test**. A warning about Azure Resource Graph is expected when the cluster is not part of an Azure subscription (e.g. the free cluster); the connection still works as long as the default cluster URL is set.

## Phase 1 — Setup ✅ Complete
Project scaffold, Grafana 13.3.2 in Docker with the Azure Data Explorer plugin, and a verified ADX connection to `ForecastDB`.

## Phase 2 — Data ✅ Complete
10 Azure Public Dataset V2 VMs (7 Interactive, 3 Delay-insensitive; 86,332 five-minute CPU readings over 30 days) and 180 days of synthetic sizes for 5 databases, ingested into `ForecastDB`.

### Python environment
Requires Python 3.10+.
```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Steps
1. Create the tables: run `kql/01_create_tables.kql` in the ADX web UI as database admin (one command at a time).
   The three `.alter table … policy ingestionbatching` commands are **optional**: they shorten the queued-ingestion batching window to 30 seconds. Without them the cluster default applies and data may take a few minutes to appear; ingestion works either way.
2. Prepare the VM CPU data from the [Azure Public Dataset V2](https://github.com/Azure/AzurePublicDataset/blob/master/AzurePublicDatasetV2.md) (each CPU file is ~860 MB compressed and is deleted after filtering; re-running resumes):
   ```bash
   python scripts/prepare_azure_vm_trace.py --max-files 2   # quick test
   python scripts/prepare_azure_vm_trace.py                 # all 195 files (30 days)
   ```
3. Generate the synthetic database growth data:
   ```bash
   python scripts/generate_synthetic_db_growth.py
   ```
4. Ingest (needs `ADX_INGEST_URI`, `INGEST_CLIENT_ID`, `INGEST_CLIENT_SECRET` in `.env` — an app with the Ingestor role on `ForecastDB`):
   ```bash
   python scripts/ingest.py --table all --dry-run
   python scripts/ingest.py --table all          # or --table VmCpu | VmInfo | DbSize
   ```
5. Validate with the queries in `kql/02_validate_data.kql`.

## Phase 3 — KQL Forecasting
_TODO_

## Phase 4 — Precompute
_TODO_

## Phase 5 — Grafana Dashboard
_TODO_

## Phase 6 — Polish
_TODO_
