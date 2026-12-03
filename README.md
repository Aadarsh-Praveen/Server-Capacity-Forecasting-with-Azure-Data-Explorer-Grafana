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

## Phase 2 — Data
_TODO_

## Phase 3 — KQL Forecasting
_TODO_

## Phase 4 — Precompute
_TODO_

## Phase 5 — Grafana Dashboard
_TODO_

## Phase 6 — Polish
_TODO_
