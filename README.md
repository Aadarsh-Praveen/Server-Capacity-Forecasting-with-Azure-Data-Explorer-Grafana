# Server Capacity Forecasting with Azure Data Explorer & Grafana

Forecast server CPU and database storage capacity using KQL time-series functions in Azure Data Explorer, visualized in Grafana.

## Data sources
| Data | Source | Real or synthetic |
|---|---|---|
| VM CPU utilization | [Azure Public Dataset V2](https://github.com/Azure/AzurePublicDataset): 10 VMs, 5-minute readings, 30 days | **Real** workload traces; timestamps shifted so the trace ends 2026-12-03 |
| Database sizes and capacity | `scripts/generate_synthetic_db_growth.py`, extended daily by the pipeline | **Synthetic** (seeded; includes one-off loads and simulated capacity expansions) |
| Forecasts, days until full, backtest error | KQL in ADX (`series_decompose_forecast`, growth_rate), precomputed daily | **Computed** from the data above |
| Pipeline metrics (runs, rows, age) | `GeneratedAt` / `RunId` of the forecast result tables | **Real** (the actual daily pipeline runs) |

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
4. The data source, both dashboards and the alert rule are provisioned automatically (see Phase 5). To check the connection, go to **Connections → Data sources → ForecastDB (ADX REST) → Save & test**.
5. The dashboards call stored KQL functions. Create the tables and functions by running `kql/01`, `06`, `07`, `08` and `09` as database admin in the ADX web UI (see Phases 2–5), and load data with the scripts from Phases 2 and 4.

## Phase 1 — Setup ✅ Complete
Project scaffold, Grafana 13.3.2 in Docker with the Azure Data Explorer plugin (replaced by the Infinity plugin in Phase 5), and a verified ADX connection to `ForecastDB`.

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

## Phase 3 — KQL Forecasting ✅ Complete
Forecasts are computed in KQL. Every query is anchored to the data's latest timestamp (`max(Timestamp)`), not `now()`, and returns flat rows that Grafana can plot: `Timestamp`, an entity column, `Actual` (null in the future), `Forecast`, and `Lower` / `Upper` bounds.

| File | What it does |
|---|---|
| `kql/03_forecast_cpu.kql` | Hourly resample, detected periods per VM, 3-day CPU forecast per VM, and an auto vs 24 h vs 168 h comparison chart |
| `kql/04_forecast_db.kql` | 90-day database size forecast, a method comparison chart, and days until full for every database × method |
| `kql/05_backtest.kql` | Backtests: CPU (last 3 days held out), CPU band calibration, DB (last 30 days held out; change to 60 days for the longer-horizon check) |
| `kql/06_create_functions.kql` | Stored functions `ForecastVmCpu`, `ForecastDbSize`, `DbDaysUntilFull` (run as admin, one command at a time) |

### Functions
```kusto
ForecastVmCpu()                       // horizon = 3d, step = 1h
ForecastVmCpu(7d, 1h)
ForecastDbSize()                      // 90 days, method = "growth_rate"
ForecastDbSize(90, "both")            // growth_rate + decompose_30d comparison line
DbDaysUntilFull()                     // same parameters as ForecastDbSize
```
The functions live in the `Forecast` folder of `ForecastDB`. Where auto-detect finds no clear period (vm-01, vm-07, vm-08, vm-09 and vm-10), the CPU forecast is a flat level with a band. In the backtest that still beat imposing a 24 h or 168 h season.

`ForecastDbSize` history rows have `Method = "actual"`. Each forecast series starts on the last actual day, so the lines join. In `DbDaysUntilFull`, a database that does not fill within the horizon has a null `DaysUntilFull` and the status "Not within 90 days".

### CPU: method and backtest
**Chosen method:** `series_decompose_forecast` with auto-detected seasonality and an `avg` trend.

**Ranking.** The last 3 days (72 hourly points) per VM were held out, and each method forecast them from the 27 days before. MAE is in CPU percentage points.

| Method | Mean MAE | Median MAPE | VMs where best |
|---|---|---|---|
| **decompose auto / avg** | **4.19** | 17.6% | 2 |
| decompose 24h / avg | 4.27 | 16.5% | 1 |
| decompose 168h / avg | 4.51 | 13.5% | 1 |
| decompose auto / linefit | 4.98 | 22.6% | 0 |
| decompose 168h / linefit | 5.07 | 23.0% | 4 |
| decompose 24h / linefit | 5.11 | 22.6% | 1 |
| baseline: repeat last day | 5.32 | 22.0% | 0 |
| baseline: same hour last week | 5.41 | 16.5% | 1 |

**Results per VM for the chosen method.**

| VM | MAE | MAPE | Baseline MAE (repeat last day) | Band coverage, in-sample band | Band coverage, out-of-sample band |
|---|---|---|---|---|---|
| vm-01 | 14.19 | 256%* | 14.89 | 95.8% | 95.8% |
| vm-02 | 2.90 | 6.5% | 5.18 | 95.8% | 98.6% |
| vm-03 | 0.54 | 6.4% | 0.90 | 65.3% | 94.4% |
| vm-04 | 5.56 | 22.4% | 7.48 | 94.4% | 97.2% |
| vm-05 | 0.31 | 0.6% | 0.30 | 98.6% | 98.6% |
| vm-06 | 4.70 | 25.7% | 5.21 | 27.8% | 70.8% |
| vm-07 | 1.28 | 21.1% | 1.47 | 65.3% | 97.2% |
| vm-08 | 10.62 | 41.7% | 15.61 | 95.8% | 95.8% |
| vm-09 | 1.43 | 17.6% | 1.71 | 100% | 100% |
| vm-10 | 0.40 | 1.0% | 0.49 | 100% | 93.1% |
| **Mean** | | | | **83.9%** | **94.2%** |

\* vm-01 idles near 0% between bursts, which inflates MAPE. Read its MAE instead.

**Why this method:**
- **An `avg` trend beats `linefit` on 9 of 10 VMs.** A straight line fitted to 27 days drifts once it is extended 3 days ahead.
- **The seasonality settings are close overall.** Auto picks the weekly period for the VMs that have one, so it adapts per VM. It beats the repeat-last-day baseline on 9 of 10 VMs; vm-05 is a tie.

**The uncertainty band** is Forecast ± 1.96 × the RMSE of an out-of-sample backtest. The same model forecasts the final `horizon` of history from the data before it, and the errors there set the width.

The in-sample residual band understated the real error: it covered only 28–65% of the held-out hours on vm-03, vm-06 and vm-07. A single scale factor didn't help, because the median ratio of out-of-sample to in-sample error was 0.99, so per-VM sizing was needed. Pooling more backtest windows made coverage slightly worse, so only the most recent window is used.

The coverage figures in the table are honest out-of-sample numbers. The band was sized on days −6 to −3 and scored on days −3 to 0 (`05_backtest.kql` query 3). vm-06 stays low because it became more volatile in the final days. The live function sizes its band on the latest window, which includes that volatility, so the vm-06 band is now about ±12 points.

### Database size: method and backtest
**Chosen method:** `growth_rate` on all days, as the default:
1. Take the daily increments.
2. Replace outlier increments (`series_outliers` with |score| > 3, such as a one-time migration load) by interpolation.
3. Fit a line to the cleaned increments with `series_fit_line`.
4. Add them up forward from the last actual size.

This makes size a quadratic that can follow accelerating growth, but a single jump can't bend it. The band is ±1.96 × the stdev of the cleaned increments × √(days ahead).

**Comparison method:** `series_decompose_forecast` on the last 30 days (weekly season, linefit trend), available as `method = "decompose_30d"` or `"both"`.

**Ranking (top methods).** Mean across the 5 databases. "Window" is the training span.

| Method (window) | MAPE, 30-day holdout | MAE (GB), 30-day holdout | MAPE, 60-day holdout | MAE (GB), 60-day holdout |
|---|---|---|---|---|
| growth_rate, last 90 days | **0.27%** | **1.04** | 0.88% | 3.58 |
| **growth_rate, all days** | 0.30% | 1.17 | **0.68%** | **2.77** |
| fit_poly2 (quadratic), last 30 days | 0.54% | 2.22 | 53.9% | 128.2 |
| series_fit_line, last 30 days | 0.72% | 3.29 | 10.9% | 27.6 |
| decompose, last 30 days | 0.73% | 3.38 | 10.6% | 26.9 |
| decompose, all days | 3.34% | 15.11 | 7.99% | 26.25 |
| series_fit_line, all days | 3.41% | 15.37 | 8.03% | 26.34 |

**Results per database for the chosen method (30-day holdout).**

| Database | MAE (GB) | MAPE | Error on final day (GB) | Days until full (live forecast) |
|---|---|---|---|---|
| analytics | 1.85 | 0.28% | +3.7 | Not within 90 days |
| config | 0.03 | 0.27% | 0.0 | Not within 90 days |
| crm | 0.33 | 0.14% | −0.1 | Not within 90 days |
| orders | 1.48 | 0.36% | +3.0 | Not within 90 days |
| telemetry | 2.17 | 0.45% | +0.8 | **54 days (2027-01-26)** |

**Why this method:**
- **Linear methods underpredict accelerating growth.** `decompose` and `series_fit_line` underpredict telemetry by about 24–28 GB at day 30. They report it full in 63–73 days; the generator's formula says about 54. The weekly season adds little, because the weekly pattern is in the daily increments rather than in cumulative size.
- **A plain quadratic is unstable.** `fit_poly2` overshoots by up to 84 GB at 60 days, and on all days it raises a false "full in 69 days" alarm for crm.
- **Choosing the best method per database did not hold up.** In a nested test (select on days 91–120, score on 151–180) it picked a quadratic for crm, which scored 62.6 GB MAE.
- **growth_rate on all days is the most robust.** It is best at the 60-day horizon and within 0.13 GB of the best at 30 days. On steady databases it errs high (+3 GB at 30 days), which is the safer direction for capacity planning.

> **Caveat:** part of growth_rate's accuracy reflects how the synthetic data was generated. Each database grows at a linearly changing daily rate, with a weekly cycle and, for crm, a one-off migration jump. growth_rate assumes exactly that structure. Real databases (with purges, compression and step changes in retention) would need these backtests re-run before trusting it. `decompose_30d` is kept as a comparison line for that reason.

## Phase 4 — Precompute ✅ Complete
A daily pipeline runs the Phase 3 functions and appends their forecast rows to result tables, so dashboards read small precomputed tables.
- **Credentials:** queries use the Viewer app and ingestion uses the Ingestor app; no new permissions are needed.
- **Nothing is overwritten.** Every run has its own `RunId` and `GeneratedAt`, so the history of past forecasts is kept for accuracy tracking.
- **Only forecast rows are stored.** History and actuals stay in `VmCpu` and `DbSize`; `CpuForecastResults` has no actual columns.

```mermaid
flowchart LR
    GH["GitHub Actions<br/>daily 06:00 UTC + manual"] --> P["scripts/daily_pipeline.py"]
    P --> S["1. simulate_new_data.py<br/>next DbSize days → today"]
    S -- "Ingestor app<br/>(queued, tagged per day)" --> DB[("DbSize")]
    P --> W["2. wait until new<br/>DbSize rows land"]
    W -. "Viewer app" .-> DB
    P --> R["3. run_forecasts.py"]
    VM[("VmCpu<br/>static 30-day trace")] --> F
    DB --> F["ForecastVmCpu()<br/>ForecastDbSize(90, 'both')<br/>DbDaysUntilFull(90, 'both')"]
    F -- "Viewer app" --> R
    R -- "Ingestor app<br/>+ RunId, GeneratedAt" --> T[("CpuForecastResults<br/>DbForecastResults<br/>DbCapacityResults")]
    T --> L["LatestCpuForecast()<br/>LatestDbForecast()<br/>LatestDbCapacity()"]
    L --> G["Grafana (Phase 5)"]
```

| File | What it does |
|---|---|
| `kql/07_create_forecast_tables.kql` | Creates the 3 result tables and the `Latest*()` functions, which return only the most recent run. Run as admin, one command at a time; the batching policies are optional. |
| `scripts/simulate_new_data.py` | Appends synthetic `DbSize` days from the last day in ADX up to today (UTC). |
| `scripts/run_forecasts.py` | Runs `ForecastVmCpu()`, `ForecastDbSize(90, "both")` and `DbDaysUntilFull(90, "both")`, keeps the forecast rows, adds `RunId` and `GeneratedAt`, ingests them and prints row counts. |
| `scripts/daily_pipeline.py` | Simulate, then wait for the new rows to land (up to 15 min by default), then run the forecasts. |
| `scripts/adx_common.py` | Shared Viewer and Ingestor clients and tagged CSV ingestion. |
| `.github/workflows/daily-forecast.yml` | Runs the pipeline daily at 06:00 UTC and on manual trigger. The manual trigger takes `dry_run` and `force_forecast` inputs. |

**Each run writes:**

| Table | Rows per run |
|---|---|
| `CpuForecastResults` | 720 (10 VMs × 72 future hours) |
| `DbForecastResults` | 910 (5 databases × 2 methods × 91 days, including the day-0 anchor) |
| `DbCapacityResults` | 10 (5 databases × 2 methods) |

### Data freshness
- **`DbSize`** grows by one simulated day per day. Each database continues its synthetic pattern (trend, acceleration, weekly batch days, noise) from its last value in ADX.
  - Noise is seeded by (seed, database, date), so a day always gets the same value.
  - No jumps are added unless listed in `PLANNED_LOADS`.
  - **Capacity expansion:** when a database passes 90% of its `CapacityGB`, the simulator raises its `CapacityGB` by 50% from that day on and logs the expansion (`expansion: …` in the run output). The current capacity is read from the latest `DbSize` row, so the expansion is deterministic and happens once per crossing, however often the script runs. With the current growth rates, telemetry (800 GB) crosses 720 GB on 2027-01-09 and moves to 1,200 GB. It expands again on 2027-03-13 (to 1,800 GB) and 2027-05-29 (to 2,700 GB). After an expansion, the forecast functions use the new capacity.
- **`VmCpu` is static.** It is a fixed 30-day historical trace from the Azure Public Dataset (2026-11-03 → 2026-12-03 after re-anchoring) and is not extended. The CPU forecast therefore stays the same from run to run, always covering the 3 days after the trace ends.

### Idempotency
- **`simulate_new_data.py`** only generates dates after the latest `DbSize` day. Each day is ingested with the tag `DbSize/sim/<date>` and `ingest-if-not-exists`, so a second run on the same day adds nothing, even before the first run's rows have landed.
- **`run_forecasts.py`** uses the UTC date as `RunId` (for example `2026-12-03`). A table that already has a run from today is skipped. Ingestion is tagged `Forecast/<table>/<RunId>`.
- **`--force`** (or `--force-forecast` on the pipeline) adds an extra run with a time-stamped `RunId`, such as `2026-12-03T141500Z`.

### Run locally
```bash
python scripts/simulate_new_data.py --dry-run                          # what would be added today
python scripts/simulate_new_data.py --end-date 2026-12-10 --dry-run    # preview future days (dry-run only)
python scripts/run_forecasts.py --dry-run                              # query functions, show rows, ingest nothing
python scripts/daily_pipeline.py                                       # the full pipeline
```

### GitHub Actions secrets
Create these under **Settings → Secrets and variables → Actions → Secrets**. Their values are the same as in `.env`:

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

## Phase 5 — Grafana Dashboards
The Grafana data source, the dashboards and the alert rule are all provisioned as code. A fresh clone plus a filled-in `.env` gives the full setup with `docker compose up -d`, once the KQL functions from `kql/08_create_dashboard_functions.kql` and `kql/09_create_ops_dashboard_functions.kql` exist in `ForecastDB`.

```
grafana/
├── provisioning/
│   ├── datasources/adx-infinity.yaml        # Infinity data source for the ADX REST API (Viewer app), uid adx-forecastdb
│   ├── dashboards/dashboards.yaml           # loads grafana/dashboards/*.json into folder "Capacity Forecasting"
│   ├── alerting/
│   │   ├── capacity-alerts.yaml             # "Database full within 30 days" rule (folder "Capacity Alerts")
│   │   └── contact-points.yaml.example      # email / Slack template (not loaded until copied to .yaml)
│   └── plugins/                             # empty; present so Grafana doesn't log a missing-directory error
└── dashboards/
    ├── database-capacity.json               # "Database Capacity" (uid db-capacity)
    └── vm-cpu-forecast.json                 # "VM CPU Forecast" (uid vm-cpu-forecast)
```

### Why Infinity instead of the ADX plugin
Grafana's own Azure Data Explorer data source would be the natural choice. In September 2026, however, its documentation started describing it as an **Enterprise plugin** that requires a Grafana Enterprise licence or a Cloud Pro/Advanced plan. At the same time, its source code, every release, and its grafana.com catalog entry still declare **Apache-2.0**, and no official page names a version cutoff. A public repo shouldn't depend on that ambiguity, so this project uses the **Infinity** plugin instead (`yesoreyeram-infinity-datasource`): Apache-2.0, signed and maintained by Grafana Labs, and free on Grafana OSS. Infinity calls the ADX REST API directly.

Trade-offs:
- **Editing:** no KQL editor, autocomplete or schema browser in Grafana.
- **No ADX-specific settings or macros:** no query consistency, ADX query caching, or `$__timeFilter`. The time range is passed as function parameters instead.
- **Each query declares its column types,** and Infinity returns columns in alphabetical order, so the tables reorder them with an "Organize fields" transformation.
- **ADX errors appear as raw HTTP 400 responses** from the REST API.
- **Not built for large results.** This is fine here: the largest panel (CPU by VM) returns about 1,800 rows.

If you can use **Azure Managed Grafana**, it includes the native Azure Data Explorer data source as part of the Azure service. You could point that plugin at the same functions in `kql/08`.

### Query pattern
All query logic lives in stored functions (`kql/08_create_dashboard_functions.kql` and `kql/09_create_ops_dashboard_functions.kql`, folder `Dashboard`). Each panel body is one line, sent as `POST <cluster>/v1/rest/query`:
```json
{"db": "ForecastDB", "csl": "DashDbSeries('${database:csv}', datetime(${__from:date:iso}), datetime(${__to:date:iso})) | project Row = pack_all()"}
```
- **Function parameters:** variables and the time range are passed in as function parameters. A multi-select database variable is sent as CSV, and "All" is sent as `*`.
- **Row format:** `pack_all()` turns each row into a JSON object. Infinity's JSONata backend parser selects the rows with the root selector `$append([], Tables[0].Rows.$[0])` and maps each one to typed columns (string, number, timestamp). The `$append` wrapper turns an empty result into an empty table instead of a "no results found" error (e.g. no capacity expansions yet). The backend parser is required for alerting.
- **Long results:** functions return one row per entity and timestamp. Charts split them into series with a "Partition by values" transformation; the heatmap tables pivot them with "Grouping to matrix".
- **The functions:**

| Function | Used by |
|---|---|
| `DashDatabases()`, `DashVms()` | `$database` (most at risk first) and `$vm` variables |
| `DashMostAtRisk(databases)` | Hidden `$hero` variable that picks the main chart's database |
| `DashRiskHistory(databases)` | Tiles: needs attention, earliest full (sparkline = one point per forecast run) |
| `DashFleetStorage(databases, fromTime, toTime)` | Tiles: storage used, capacity; capacity line of the stacked chart |
| `DashFleetGrowth(databases)` | Tile: growth per day (last 30 days) |
| `DashFleetForecast(databases)` | Tile: storage in 90 days |
| `DashForecastAccuracy(databases, origins)` | Tile: MAPE of a 30-day growth_rate backtest (called with `origins = 1`: the latest backtest only) |
| `DashPipelineFreshness()` | Tile: hours since the last forecast run |
| `DashDbStack(databases, fromTime, toTime)` | Stacked storage by database (actual + forecast) |
| `DashDbTiles(databases, windowDays)` | Database tiles (size, sparkline, status) |
| `DashForecastPeriod()` | Forecast start (last actual day) for the *Today* annotation line |
| `DashDbDailyGrowth(databases, windowDays)` | Stacked daily growth bars |
| `DashGrowthByWeekday(databases)` | Growth-by-weekday heatmap |
| `DashCpuByHour()` | CPU by hour-of-day heatmap |
| `DashVmFleetCpu(binSize)` | CPU by VM chart and VM load tiles |
| `DashVmTraceShift()` | Hidden `$vmshift` variable (time shift to the end of the VM trace) |
| `DashPipelineRuns()`, `DashCapacityExpansions(databases)` | Pipeline row |
| `DashCapacityTable(databases)` | Utilization bar gauge, Status table, Capacity table (with `Status`, `FullDate`, `RiskRank`) |
| `DashDbSeries(databases, fromTime, toTime)` | Most-at-risk chart and per-database charts (actual, both forecasts, range, capacity, full-date marker, risk-zone bounds) |
| `DashVmSeries(vm, fromTime, toTime)` | VM CPU time series (actual, forecast, band, peaks) |
| `DashVmTable()` | VM overview table and the VM tiles of the drill-down |
| `AlertDaysUntilFull()` | Alert rule |

To change what a panel shows, change the function (`.create-or-alter function` in `kql/08` or `kql/09`, run as admin) rather than the dashboard JSON.

### How provisioning works
- **Data source.** `docker-compose.yml` passes `ADX_CLUSTER_URI`, `ADX_DATABASE`, `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` from `.env` into the container. `adx-infinity.yaml` references them as `${VAR}`, so no committed file contains a secret.
  - **Base URL:** the cluster URI. Panels use the relative path `/v1/rest/query`, so the dashboard files don't contain your cluster address.
  - **Auth:** OAuth2 client credentials for the Viewer app (token URL `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`, scope `<cluster>/.default`).
  - **"Save & test"** runs `print ok = 1`.
  - Grafana stores the client secret encrypted in its own database (the `grafana-data` volume). Anyone who can run `docker inspect grafana` on the host can still read it from the container environment.
  - The data source is read-only in the UI; change `adx-infinity.yaml` and restart instead.
- **Plugin.** Pinned to `yesoreyeram-infinity-datasource@4.1.8` and installed before Grafana starts (`GF_PLUGINS_PREINSTALL_SYNC`).
- **Dashboards.** A file provider loads every JSON file in `grafana/dashboards/` into the **Capacity Forecasting** folder and rechecks every 30 seconds. They are read-only in the UI (`allowUiUpdates: false`), so the JSON files stay the source of truth.
- **Alert rule.** `capacity-alerts.yaml` creates *Database full within 30 days* in the **Capacity Alerts** folder.
  - It runs `AlertDaysUntilFull()` hourly. That gives one series per database, labelled `DatabaseName`, and the rule fires for each database below 30 days. A database that won't fill within 90 days reports 999, so it never fires.
  - Annotation templates use `.Labels` and `.Values` instead of `$labels` and `$values`, because Grafana expands `$VARIABLES` from the environment in provisioning files.

### Start or restart
```bash
docker compose up -d                       # first start, or after changing docker-compose.yml / .env
docker compose restart grafana             # after changing provisioning YAML (dashboards reload by themselves)
docker compose logs -f grafana | grep -iE "provision|error"
```
Then open http://localhost:3001 → **Dashboards → Capacity Forecasting**.

If a dashboard shows "data source not found" errors straight after a restart, hard-reload the browser tab (Cmd/Ctrl+Shift+R). A tab that was open before the restart still has the old data-source list.

### Dashboards
- **Database Capacity.** A dense operations dashboard on live data, in collapsible rows. Default range `now-120d` → `now+90d`. Every panel has a description (ⓘ) naming the function behind it.
  - **Variables:** `$database` (multi-select, All, most at risk first), **Compare methods** (Off/On), and two hidden ones: `$hero` (`DashMostAtRisk()`, the most at-risk database) and `$vmshift` (see Compute).
  - **Overview:** eight compact tiles, most with sparklines.
    - **Needs attention:** databases with status Watch or At risk (full within 60 days); green background when none, amber otherwise.
    - **Earliest full:** days until the first database fills, named under the value; red background < 30 days, amber < 60.
    - **Storage used** and **Capacity:** fleet totals, sparklines over 90 days.
    - **Growth / day:** 30-day average. **In 90 days:** forecast total with the change from today.
    - **MAPE:** forecast error of a 30-day growth_rate backtest, as a plain number (no sparkline; a real accuracy history is planned for Phase 6).
    - **Pipeline age:** hours since the last forecast run; green background < 30 h, red otherwise (a missed run).
    - The Needs attention and Earliest full sparklines have one point per daily run, so they fill in over time.
    - **Databases:** one tile per database, most at risk first: size, 90-day sparkline, background by status (green Healthy, amber Watch, red At risk).
  - **Storage:** stacked area of size by database (actual solid, forecast faint and dashed) against total capacity; stacked bars of daily growth per database (last 60 days); the most at-risk chart (actual, forecast with range, capacity, predicted-full marker). Legends are tables with min/max/last.
    - **Risk zones** on the most-at-risk and per-database charts: background bands green < 75% of capacity, amber 75–90%, red > 90%. `DashDbSeries()` returns the bounds per day (`Zone75`, `Zone90`, `ZoneTop`), so they step up with a capacity expansion.
    - **Today:** a thin dashed vertical line on the last actual day (where the forecast starts), drawn by the *Today* annotation (`DashForecastPeriod()`, toggle in the top bar) on the storage, most-at-risk and per-database charts. A line rather than a tinted region, so the risk zones stay visible in the forecast half.
  - **Colours per database** are fixed (in the dashboard generator) and used everywhere a database appears: stacked area and bars, the actual line (with gradient fill) of the most-at-risk and per-database charts, weekday heatmap columns and database names in the tables. Status and capacity keep their semantic colours (green/amber/red). A database not in the list falls back to Grafana's palette.
  - **Growth patterns:** average growth by weekday × database as a coloured table (each column in its database's colour, more intense = more growth relative to that database; one-off loads excluded), the utilization bar gauge and the Status table.
  - **Compute:** average CPU by hour of day × VM (0–100% colour scale), CPU by VM over the trace (legend with min/max/mean), and one load tile per VM. Clicking a VM opens it in *VM CPU Forecast*.
    - The VM trace is static, so these panels use a panel time range of 30 days shifted by `$vmshift` (`DashVmTraceShift()`: hours from the trace end to now). They always show the trace, however old it gets.
  - **Pipeline:** rows written per forecast run and result table, and capacity expansions (empty until the first one).
  - **Collapsed rows:** **Capacity table** (risk-sorted, % used as in-cell gauge), **All databases** (one chart per database) and **About these forecasts**.
  - **Compare methods = On** adds the decompose_30d forecast (dashed purple) to the charts and a "Days (decompose)" column to the capacity table.
    - How it works: the variable shows Off/On, and its value is a field-name pattern (`.*Decompose30d` when Off, `none` when On) that a "Filter fields by name" transformation excludes. The KQL is the same in both modes.
  - **No shared crosshair:** hover dots appear only in the chart under the mouse. A shared crosshair would put a red hover dot on every chart's capacity line, which looks like a predicted-full marker.
  - **Sorting:** tables and bar gauges sort on `RiskRank` from `DashCapacityTable()` with a Grafana "Sort by" transformation, then hide that column.
  - Grafana 13 has no option to centre panel titles; titles are kept short instead.
- **VM CPU Forecast.** The per-VM drill-down, same style. Static trace ending 2026-12-03, fixed range 2026-11-26 → 2026-12-06. Variable `$vm` (defaults to vm-02).
  - **Tiles** for the selected VM: average and peak CPU, forecast average and peak (next 3 days), seasonal pattern.
  - **Time series:** hourly actual CPU (gradient fill), forecast (dashed orange) with its out-of-sample 95% band, hourly peak (gray) and its forecast (dotted); legend table with min/max/mean/last.
  - **All VMs:** overview table with in-cell gauges; click a VM to switch to it. **About this data** (collapsed) explains the trace.

### Edit a dashboard
Provisioned dashboards can't be saved from the UI, so the workflow is:
1. Open the dashboard → **Edit**, and make your changes.
2. Choose **Export → Export as JSON**. Leave "Export the dashboard to use in another instance" **off**, so the data source stays referenced by uid `adx-forecastdb`. Copy or download the JSON.
3. Replace the file in `grafana/dashboards/` (keep its `uid`), then discard the unsaved changes in the UI.
4. Grafana reloads the file within 30 seconds. Commit the JSON.

### Notifications
The alert uses Grafana's default notification policy and contact point (`grafana-default-email`). Without SMTP that contact point can't send anything, but firing alerts still appear under **Alerting → Alert rules**. To add email or Slack:
1. Copy `grafana/provisioning/alerting/contact-points.yaml.example` to `contact-points.yaml` and keep the receivers you want.
2. Put the values in `.env`: `ALERT_EMAIL_TO`, or `SLACK_WEBHOOK_URL` (a Slack incoming webhook). For email, also set the SMTP settings `GF_SMTP_ENABLED=true`, `GF_SMTP_HOST`, `GF_SMTP_USER`, `GF_SMTP_PASSWORD` and `GF_SMTP_FROM_ADDRESS`.
3. Add those variables to the `environment:` list in `docker-compose.yml`, then run `docker compose up -d`.

### Screenshots
_TODO (Phase 6): Database Capacity and VM CPU Forecast screenshots._

## Phase 6 — Polish
_TODO_
