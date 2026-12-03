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

## Phase 4 — Precompute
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

## Phase 5 — Grafana Dashboard
_TODO_

## Phase 6 — Polish
_TODO_
