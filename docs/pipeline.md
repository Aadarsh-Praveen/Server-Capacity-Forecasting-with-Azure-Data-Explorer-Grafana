# Daily precompute pipeline

A daily pipeline runs the forecast functions ([forecasting.md](forecasting.md)) and appends their forecast rows to result tables, so dashboards read small precomputed tables.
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
    L --> G["Grafana"]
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

## Data freshness
- **`DbSize`** grows by one simulated day per day. Each database continues its synthetic pattern (trend, acceleration, weekly batch days, noise) from its last value in ADX.
  - Noise is seeded by (seed, database, date), so a day always gets the same value.
  - No jumps are added unless listed in `PLANNED_LOADS`.
  - **Capacity expansion:** when a database passes 90% of its `CapacityGB`, the simulator raises its `CapacityGB` by 50% from that day on and logs the expansion (`expansion: …` in the run output). The current capacity is read from the latest `DbSize` row, so the expansion is deterministic and happens once per crossing, however often the script runs. With the current growth rates, telemetry (800 GB) crosses 720 GB on 2027-01-09 and moves to 1,200 GB. It expands again on 2027-03-13 (to 1,800 GB) and 2027-05-29 (to 2,700 GB). After an expansion, the forecast functions use the new capacity.
- **`VmCpu` is static.** It is a fixed 30-day historical trace from the Azure Public Dataset (2026-11-03 → 2026-12-03 after re-anchoring) and is not extended. The CPU forecast therefore stays the same from run to run, always covering the 3 days after the trace ends.

## Idempotency
- **`simulate_new_data.py`** only generates dates after the latest `DbSize` day. Each day is ingested with the tag `DbSize/sim/<date>` and `ingest-if-not-exists`, so a second run on the same day adds nothing, even before the first run's rows have landed.
- **`run_forecasts.py`** uses the UTC date as `RunId` (for example `2026-12-03`). A table that already has a run from today is skipped. Ingestion is tagged `Forecast/<table>/<RunId>`.
- **`--force`** (or `--force-forecast` on the pipeline) adds an extra run with a time-stamped `RunId`, such as `2026-12-03T141500Z`.

## Run locally
```bash
python scripts/simulate_new_data.py --dry-run                          # what would be added today
python scripts/simulate_new_data.py --end-date 2026-12-10 --dry-run    # preview future days (dry-run only)
python scripts/run_forecasts.py --dry-run                              # query functions, show rows, ingest nothing
python scripts/daily_pipeline.py                                       # the full pipeline
```

GitHub Actions secrets: see [setup.md](setup.md#5-daily-pipeline-on-github-actions).
