# Server Capacity Forecasting with Azure Data Explorer & Grafana

[![Daily forecast](https://github.com/Aadarsh-Praveen/Server-Capacity-Forecasting-with-Azure-Data-Explorer-Grafana/actions/workflows/daily-forecast.yml/badge.svg)](https://github.com/Aadarsh-Praveen/Server-Capacity-Forecasting-with-Azure-Data-Explorer-Grafana/actions/workflows/daily-forecast.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

This project forecasts VM CPU utilization and database storage growth with KQL time-series functions in Azure Data Explorer. A scheduled GitHub Actions pipeline precomputes the forecasts every day, and a Grafana operations dashboard, provisioned as code, shows them. For every database it answers two questions: when will it run out of space, and how far can the forecast be trusted?

**Project status:** complete. The daily pipeline keeps running and keeps adding to the live accuracy record.

![Database Capacity dashboard](docs/images/database-capacity-overview.png)

**Highlights**
- Forecasts storage exhaustion 54 days ahead, with a 0.30% backtest MAPE at 30 days.
- A daily GitHub Actions pipeline stores every forecast and scores it against the actuals that arrive later.
- Calibrated CPU forecast bands: 94.2% coverage of held-out hours, against 83.9% for naive in-sample bands.
- Dashboards, data source and alerts are all provisioned as code, and it runs for $0.

**Stack:** Azure Data Explorer (KQL) · Python · GitHub Actions · Grafana · Docker · Entra ID

## Contents
- [Architecture](#architecture)
- [Key results](#key-results)
- [Data sources](#data-sources)
- [Design decisions](#design-decisions)
- [How to run](#how-to-run)
- [Project structure](#project-structure)
- [Cost](#cost)
- [Limitations and future work](#limitations-and-future-work)
- Detailed docs: [setup](docs/setup.md) · [forecasting methods and backtests](docs/forecasting.md) · [daily pipeline](docs/pipeline.md) · [dashboards](docs/dashboards.md)

## Architecture
```mermaid
flowchart LR
    subgraph sources["Data"]
        APD["Azure Public Dataset V2<br/>VM CPU traces (real)"]
        GEN["Synthetic DB growth<br/>(seeded generator)"]
    end
    subgraph adx["Azure Data Explorer — ForecastDB (free cluster)"]
        RAW[("VmCpu · VmInfo · DbSize")]
        FC["Forecast functions<br/>series_decompose_forecast · growth_rate"]
        RES[("Forecast result tables<br/>append-only, one RunId per day")]
        DASH["Dashboard + accuracy functions<br/>(all query logic in KQL)"]
    end
    subgraph gha["GitHub Actions · daily 06:17 UTC"]
        PIPE["daily_pipeline.py<br/>simulate next day → run forecasts"]
    end
    subgraph graf["Grafana OSS in Docker"]
        INF["Infinity plugin<br/>ADX REST API, OAuth2 (Viewer app)"]
        DB1["Database Capacity"]
        DB2["VM CPU Forecast"]
        AL["Alert: database full<br/>within 30 days"]
    end
    APD -- "prepare + ingest" --> RAW
    GEN -- "ingest" --> RAW
    PIPE -- "new DbSize day (Ingestor app)" --> RAW
    RAW --> FC
    FC -- "query (Viewer app)" --> PIPE
    PIPE -- "ingest forecasts" --> RES
    RAW --> DASH
    RES --> DASH
    DASH -- "one-line function calls" --> INF
    INF --> DB1 & DB2 & AL
```

**Flow:**
1. Raw data lands in three tables.
2. Every day the pipeline adds the next simulated database day, runs the forecast functions and appends the results with a `RunId`.
3. Grafana calls one stored function per panel. The dashboards hold no query logic, and the repository holds no secrets: Grafana and the pipeline read credentials from `.env` and GitHub secrets.

## Key results
**Ground-truth test: growth_rate recovers the known answer.** Because the database sizes are synthetic, the true time to full is known: at the first run (2026-12-03) the generator's own formula put telemetry about 54 days from full, around 2027-01-26. growth_rate recovered it (54 days), while linear methods (decompose, line fit) said 63–73 days because they miss accelerating growth. Across the six daily runs since, its predicted full date has stayed within 2027-01-25 to 2027-01-27. As of 2026-12-08, telemetry is at 567 of 800 GB (70.9%), and growth_rate has it full on **2027-01-26, 49 days out**. (The pipeline updates these figures daily.) The dashboard marks it *Watch* (< 60 days), and the alert fires for each database once it drops below 30 days.

**Database size: backtest (mean across 5 databases).** Training on history, scoring on held-out days ([full ranking](docs/forecasting.md#database-size-method-and-backtest)):

| Method | MAPE, 30-day holdout | MAPE, 60-day holdout |
|---|---|---|
| **growth_rate, all days** (chosen) | 0.30% | **0.68%** |
| growth_rate, last 90 days | **0.27%** | 0.88% |
| decompose, last 30 days | 0.73% | 10.6% |
| fit_poly2 (quadratic), last 30 days | 0.54% | 53.9% |

**Error grows with the horizon.** Rolling-origin backtest, 30 origins (as of 2026-12-08; the rolling window moves daily):

| Horizon | MAPE | Points |
|---|---|---|
| 1–7 days | 0.29% | 1,050 |
| 8–30 days | 2.01% | 3,450 |
| 31–90 days | 9.19% | 9,000 |

The longer-horizon figures are mostly one event: crm's one-off 85 GB migration load. Without crm they are 0.72% (8–30 days) and 2.62% (31–90 days).

**VM CPU: decompose (auto seasonality, avg trend).** On a 3-day holdout it has a mean MAE of 4.19 points, against 5.32 for "repeat last day", and it beats that baseline on 9 of 10 VMs ([details](docs/forecasting.md#cpu-method-and-backtest)). The dashboard's Compute row shows the real Azure traces it works from: average CPU by hour of day for each VM, CPU over the 30-day trace, and average load per VM.

![Compute row: CPU by hour of day, CPU by VM, VM load](docs/images/compute-cpu-by-hour.png)

**Band coverage.** The 95% CPU band is sized from out-of-sample backtest error, and it covers **94.2%** of held-out hours. A band built from in-sample residuals covered only 83.9% (as low as 28% on one VM).

**Live accuracy.** Every daily run is kept, so the dashboard's **Accuracy** row scores the stored forecasts against the actuals that arrive later. It shows MAPE by run, MAPE by horizon, and the share of actuals inside the band. This record builds up from the first run on 2026-12-03, and the dashboard labels it separately from the backtest.

Early live results (6 daily runs, 2026-12-03 to 2026-12-08): **0.13% MAPE at 1–7 days** over 75 scored points, with **97%** of actuals inside the 95% band. That is consistent with the 0.29% backtest at the same horizon. The sample is small and the horizons are short (at most 5 days so far); the 8–30-day and 31–90-day buckets fill in over the coming weeks.

![Accuracy row](docs/images/accuracy-row.png)

## Data sources
| Data | Source | Real or synthetic |
|---|---|---|
| VM CPU utilization | [Azure Public Dataset V2](https://github.com/Azure/AzurePublicDataset): 10 VMs, 5-minute readings, 30 days | **Real** workload traces; timestamps shifted so the trace ends 2026-12-03 |
| Database sizes and capacity | `scripts/generate_synthetic_db_growth.py`, extended daily by the pipeline | **Synthetic** (seeded; includes one-off loads and simulated capacity expansions) |
| Forecasts, days until full, accuracy | KQL in ADX (`series_decompose_forecast`, growth_rate), precomputed daily | **Computed** from the data above |
| Pipeline metrics (runs, rows, age) | `GeneratedAt` / `RunId` of the forecast result tables | **Real** (the actual daily pipeline runs) |

## Design decisions
- **growth_rate for storage.** Database size is usually a running total of daily growth, so the method models the growth itself:
  1. Fit a line to the daily increments, after removing one-off loads (outlier score > 3).
  2. Sum that line forward from the last actual size.

  The result follows accelerating growth, but a single migration can't bend it. It won both backtests. Per-database method selection and plain quadratics overfit. `decompose_30d` stays available as a comparison line (**Compare methods = On**). [More](docs/forecasting.md#database-size-method-and-backtest)
- **Infinity instead of the ADX Grafana plugin.** In September 2026 the ADX plugin's documentation began describing it as Enterprise-only, while its code and releases still say Apache-2.0. A public repository shouldn't depend on that ambiguity. Infinity (Apache-2.0, maintained by Grafana Labs) calls the ADX REST API directly with OAuth2 client credentials. The cost: no KQL editor in Grafana, raw HTTP errors, and explicit column types per query. [More](docs/dashboards.md#why-infinity-instead-of-the-adx-plugin)
- **Precompute instead of forecasting on every dashboard load.** The daily pipeline appends each run's forecasts to tables with a `RunId`:
  - Dashboards read small tables.
  - Every panel shows the same run.
  - Past forecasts are kept, which is what makes live accuracy tracking possible.

  Runs are idempotent per UTC day, and the pipeline uses two least-privilege apps (Viewer queries, Ingestor ingests). [More](docs/pipeline.md)
- **Simulated capacity expansion.** When a database passes 90% of its capacity, the simulator raises the capacity by 50% from that day on, as an operator would. This keeps the data realistic as the simulation runs for months. It also exercises the dashboard's step-changing risk zones and its *Capacity expansions* panel. The first expansion, telemetry passing 90% of its 800 GB, is forecast for around 2027-01-09 (to 1,200 GB). Until then the *Capacity expansions* panel stays empty by design.
- **Logic in KQL, not in dashboard JSON.** Every panel is a one-line call such as `DashDbSeries('${database:csv}', from, to)`. The functions are versioned in `kql/` and testable on their own, and the dashboards stay thin.

## How to run
You need Docker, Python 3.10+, an ADX cluster (the free cluster works) and two Entra ID app registrations (Viewer and Ingestor on `ForecastDB`). Full guide: [docs/setup.md](docs/setup.md).

1. Configure:
   ```bash
   cp .env.example .env          # fill in your values; .env is git-ignored
   python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
   ```
2. In the ADX web UI, as database admin, run `kql/01`, `06`, `07`, `08`, `09` and `10`, one command at a time.
3. Load the data and write the first forecast run:
   ```bash
   python scripts/prepare_azure_vm_trace.py
   python scripts/generate_synthetic_db_growth.py
   python scripts/ingest.py --table all
   python scripts/daily_pipeline.py
   ```
4. Start Grafana and open http://localhost:3001 (user `admin`, password from `.env`):
   ```bash
   docker compose up -d
   ```
   The plugin, data source, dashboards and alert rule are provisioned automatically. To run a second copy alongside, use `GRAFANA_PORT=3011 docker compose -p other up -d`.
5. For daily runs, add the GitHub Actions secrets listed in [setup](docs/setup.md#5-daily-pipeline-on-github-actions).

## Project structure
```
├── .github/workflows/daily-forecast.yml   # daily pipeline (06:17 UTC + manual)
├── data/                                  # git-ignored except the pinned VM picks and trace anchor
├── docs/                                  # setup, methods and backtests, pipeline, dashboards, images
├── grafana/
│   ├── dashboards/                        # Database Capacity, VM CPU Forecast (JSON)
│   └── provisioning/                      # Infinity data source, dashboard provider, alert rule
├── kql/
│   ├── 01_create_tables.kql               # tables
│   ├── 02–05                              # validation, forecast exploration, backtests
│   ├── 06_create_functions.kql            # forecast functions
│   ├── 07_create_forecast_tables.kql      # result tables + Latest*() functions
│   ├── 08, 09                             # dashboard and alert functions
│   └── 10_accuracy_functions.kql          # live and backtest accuracy
├── scripts/                               # data prep, generator, ingestion, daily pipeline
├── docker-compose.yml                     # Grafana 13.3.2 + Infinity 4.1.8
└── .env.example                           # every variable, placeholders only
```

## Cost
Running cost is $0:
- **Azure Data Explorer:** the free cluster; the whole dataset is a few MB.
- **GitHub Actions:** one short job a day (about a minute), free for public repositories.
- **Grafana:** the OSS image, running locally in Docker.
- **Entra ID:** the app registrations cost nothing.

## Limitations and future work
**Limitations**
- **Database sizes are synthetic.** growth_rate matches the generator's structure (a linearly changing daily rate with a weekly cycle), which flatters its accuracy. Real databases, with purges, compression and retention changes, need the backtests re-run.
- **One-off loads can't be forecast.** crm's migration drives the long-horizon error. growth_rate ignores such jumps when fitting, but it can't anticipate them.
- **The VM CPU trace is static** (30 days, not extended), so the CPU forecast is the same every run and there is no live CPU accuracy.
- **Live accuracy is new.** It needs weeks of daily runs before the 8–30-day bucket fills, and 31+ days before the 31–90-day bucket fills. Until then the headline numbers are backtests, and they are labelled as such.
- **Infinity trade-offs:** there is no KQL editor in Grafana, and ADX errors surface as raw HTTP 400 responses. That is fine for small results (the largest panel returns about 1,800 rows) but not for heavy ad-hoc exploration.
- **Per-database colours are fixed** in the dashboard JSON. A new database falls back to Grafana's palette.

**Future work**
- Real storage metrics (for example Azure SQL or Azure Monitor) and live CPU telemetry in place of the synthetic and static data.
- A MAPE tile sparkline backed by live per-run accuracy once enough runs exist, and band recalibration from the live "in band" rate.
- Known future events (planned loads) as forecast inputs.
- Notification channels provisioned by default (a template is in `grafana/provisioning/alerting/`), and an Azure Managed Grafana deployment option.
- ADX update policies or materialized views in place of part of the external pipeline.

## License
[MIT](LICENSE)

## Author
Aadarsh Praveen
