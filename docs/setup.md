# Setup

Everything needed to rebuild the project from a fresh clone. The short version is in the [README](../README.md#how-to-run).

## Prerequisites
- Docker (Docker Desktop or Docker Engine with Compose v2)
- Python 3.10+
- An Azure Data Explorer cluster (the [free cluster](https://dataexplorer.azure.com/freecluster) works) with a database named `ForecastDB`
- Two Microsoft Entra ID app registrations (service principals) with client secrets:
  - **Viewer** on `ForecastDB` (`AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET`): used by Grafana and by the scripts for queries.
  - **Ingestor** on `ForecastDB` (`INGEST_CLIENT_ID` / `INGEST_CLIENT_SECRET`): used by the scripts to ingest.
- Your own user as database admin, to run the `.kql` files in the ADX web UI (tables, policies and functions need admin; nothing at runtime does).

## 1. Configuration
```bash
cp .env.example .env      # then fill in your values; .env is git-ignored, never commit it
```
`.env.example` lists every variable. The optional ones (`GRAFANA_PORT`, `ADX_DATABASE`, alert notification settings) are marked as such.

## 2. Python environment
```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 3. ADX tables and functions
Run these files in the ADX web UI as database admin, **one command at a time** (cursor in the command, Shift+Enter). Every command is idempotent.

| Order | File | Creates |
|---|---|---|
| 1 | `kql/01_create_tables.kql` | `VmCpu`, `VmInfo`, `DbSize`. The `ingestionbatching` policies are optional; they shorten queued ingestion to about 30 seconds. |
| 2 | `kql/06_create_functions.kql` | Forecast functions (folder `Forecast`) |
| 3 | `kql/07_create_forecast_tables.kql` | Result tables and `Latest*()` functions |
| 4 | `kql/08_create_dashboard_functions.kql` | Dashboard and alert functions (folder `Dashboard`) |
| 5 | `kql/09_create_ops_dashboard_functions.kql` | Operations dashboard functions (folder `Dashboard`) |
| 6 | `kql/10_accuracy_functions.kql` | Accuracy functions (folder `Accuracy`) |

`kql/02`–`05` are exploration and backtest queries; they create nothing. Each file ends with a `.show functions` check.

## 4. Data
1. VM CPU from the [Azure Public Dataset V2](https://github.com/Azure/AzurePublicDataset/blob/master/AzurePublicDatasetV2.md). Each CPU file is about 860 MB compressed and is deleted after filtering; re-running resumes. The chosen VMs and the timestamp anchor are pinned in `data/selected_vms.csv` and `data/trace_metadata.json`.
   ```bash
   python scripts/prepare_azure_vm_trace.py --max-files 2   # quick test
   python scripts/prepare_azure_vm_trace.py                 # all 195 files (30 days)
   ```
2. Synthetic database growth (seeded, so it is reproducible):
   ```bash
   python scripts/generate_synthetic_db_growth.py
   ```
3. Ingest (queued ingestion, deduplicated by ingest-by tags, so re-running is safe):
   ```bash
   python scripts/ingest.py --table all --dry-run
   python scripts/ingest.py --table all          # or --table VmCpu | VmInfo | DbSize
   ```
4. Validate with the queries in `kql/02_validate_data.kql`.
5. Run the pipeline once to write the first forecast run:
   ```bash
   python scripts/daily_pipeline.py
   ```

## 5. Daily pipeline on GitHub Actions
`.github/workflows/daily-forecast.yml` runs `scripts/daily_pipeline.py` at 06:17 UTC (off the hour, so GitHub's scheduler starts it more reliably) and on manual trigger. Create these under **Settings → Secrets and variables → Actions → Secrets**, with the same values as in `.env`:

| Secret | Used for |
|---|---|
| `ADX_CLUSTER_URI` | Queries (Viewer) |
| `ADX_INGEST_URI` | Ingestion (Ingestor) |
| `AZURE_TENANT_ID` | Both apps |
| `AZURE_CLIENT_ID` | Viewer app |
| `AZURE_CLIENT_SECRET` | Viewer app |
| `INGEST_CLIENT_ID` | Ingestor app |
| `INGEST_CLIENT_SECRET` | Ingestor app |

`ADX_DATABASE` is optional. Set it as a repository **variable** (not a secret); it defaults to `ForecastDB`.

## 6. Grafana
```bash
docker compose up -d
```
Open http://localhost:3001 and sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`. The Infinity plugin, the data source, both dashboards and the alert rule are provisioned from `grafana/`, with no clicks needed. See [dashboards.md](dashboards.md#how-provisioning-works).

```bash
docker compose restart grafana                         # after changing provisioning YAML (dashboard JSON reloads by itself)
docker compose logs -f grafana | grep -iE "provision|error"
```
If a dashboard shows "data source not found" straight after a restart, hard-reload the tab (Cmd/Ctrl+Shift+R).

### Running a second copy
There is no fixed container name, and the host port comes from `GRAFANA_PORT`, so a second copy (another clone, a test, a demo) can run next to the first:
```bash
GRAFANA_PORT=3011 docker compose -p capfc-test up -d
GRAFANA_PORT=3011 docker compose -p capfc-test down -v   # remove it again, including its volume
```

## Reproducibility check
Tested on 2026-12-04:
1. Cloned the repository from GitHub into an empty temporary folder.
2. Copied `.env` into it.
3. Started it with `GRAFANA_PORT=3011 docker compose -p capfc-repro up -d`.

With no manual steps, the API and a headless browser confirmed:
- Infinity 4.1.8 is installed.
- The data source health check passes.
- Both dashboards are in the "Capacity Forecasting" folder, and all 28 panel queries return HTTP 200 with no panel errors. This was tested at commit `ffbdeec`, before the Accuracy row; that row also needs `kql/10` in ADX.
- The alert rule *Database full within 30 days* is loaded and evaluating (health `ok`).

The first attempt failed. `docker-compose.yml` set `container_name: grafana` and a fixed host port 3001, so a second copy collided with the running one ("container name already in use"). The fix: drop `container_name` and make the port configurable (`GRAFANA_PORT`, default 3001). The second attempt passed, and the test stack was removed with `down -v`.
