# Grafana dashboards

The Grafana data source, the dashboards and the alert rule are all provisioned as code. A fresh clone plus a filled-in `.env` gives the full setup with `docker compose up -d`, once the KQL functions from `kql/08`, `kql/09` and `kql/10` exist in `ForecastDB` ([setup.md](setup.md#3-adx-tables-and-functions)).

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

![Database Capacity](images/database-capacity-overview.png)

## Why Infinity instead of the ADX plugin
Grafana's own Azure Data Explorer data source would be the natural choice. In September 2026, however, its documentation started describing it as an **Enterprise plugin** that requires a Grafana Enterprise licence or a Cloud Pro/Advanced plan. At the same time, its source code, every release, and its grafana.com catalog entry still declare **Apache-2.0**, and no official page names a version cutoff. A public repo shouldn't depend on that ambiguity, so this project uses the **Infinity** plugin instead (`yesoreyeram-infinity-datasource`): Apache-2.0, signed and maintained by Grafana Labs, and free on Grafana OSS. Infinity calls the ADX REST API directly.

Trade-offs:
- **Editing:** no KQL editor, autocomplete or schema browser in Grafana.
- **No ADX-specific settings or macros:** no query consistency, ADX query caching, or `$__timeFilter`. The time range is passed as function parameters instead.
- **Each query declares its column types,** and Infinity returns columns in alphabetical order, so the tables reorder them with an "Organize fields" transformation.
- **ADX errors appear as raw HTTP 400 responses** from the REST API.
- **Not built for large results.** This is fine here: the largest panel (CPU by VM) returns about 1,800 rows.

If you can use **Azure Managed Grafana**, it includes the native Azure Data Explorer data source as part of the Azure service. You could point that plugin at the same functions.

## Query pattern
All query logic lives in stored functions (`kql/08` and `kql/09`, folder `Dashboard`; `kql/10`, folder `Accuracy`). Each panel body is one line, sent as `POST <cluster>/v1/rest/query`:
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
| `AccuracyBacktest(databases, origins)` | Accuracy: forecast error by backtest date |
| `AccuracyByRun(databases)` | Accuracy: live accuracy by run |
| `AccuracyByHorizon(databases)` | Accuracy: error by horizon (backtest and live) |
| `AlertDaysUntilFull()` | Alert rule |

To change what a panel shows, change the function (`.create-or-alter function` in `kql/08`–`10`, run as admin) rather than the dashboard JSON.

## How provisioning works
- **Data source.** `docker-compose.yml` passes `ADX_CLUSTER_URI`, `ADX_DATABASE`, `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` from `.env` into the container. `adx-infinity.yaml` references them as `${VAR}`, so no committed file contains a secret.
  - **Base URL:** the cluster URI. Panels use the relative path `/v1/rest/query`, so the dashboard files don't contain your cluster address.
  - **Auth:** OAuth2 client credentials for the Viewer app (token URL `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`, scope `<cluster>/.default`).
  - **"Save & test"** runs `print ok = 1`.
  - Grafana stores the client secret encrypted in its own database (the `grafana-data` volume). Anyone who can run `docker inspect` on the Grafana container can still read it from the container environment.
  - The data source is read-only in the UI; change `adx-infinity.yaml` and restart instead.
- **Plugin.** Pinned to `yesoreyeram-infinity-datasource@4.1.8` and installed before Grafana starts (`GF_PLUGINS_PREINSTALL_SYNC`).
- **Dashboards.** A file provider loads every JSON file in `grafana/dashboards/` into the **Capacity Forecasting** folder and rechecks every 30 seconds. They are read-only in the UI (`allowUiUpdates: false`), so the JSON files stay the source of truth.
- **Alert rule.** `capacity-alerts.yaml` creates *Database full within 30 days* in the **Capacity Alerts** folder.
  - It runs `AlertDaysUntilFull()` hourly. That gives one series per database, labelled `DatabaseName`, and the rule fires for each database below 30 days. A database that won't fill within 90 days reports 999, so it never fires.
  - Annotation templates use `.Labels` and `.Values` instead of `$labels` and `$values`, because Grafana expands `$VARIABLES` from the environment in provisioning files.

## Dashboards
- **Database Capacity.** A dense operations dashboard on live data, in collapsible rows. Default range `now-120d` → `now+90d`. Every panel has a description (ⓘ) naming the function behind it.
  - **Variables:** `$database` (multi-select, All, most at risk first), **Compare methods** (Off/On), and two hidden ones: `$hero` (`DashMostAtRisk()`, the most at-risk database) and `$vmshift` (see Compute).
  - **Overview:** eight compact tiles, most with sparklines.
    - **Needs attention:** databases with status Watch or At risk (full within 60 days); green background when none, amber otherwise.
    - **Earliest full:** days until the first database fills, named under the value; red background < 30 days, amber < 60.
    - **Storage used** and **Capacity:** fleet totals, sparklines over 90 days.
    - **Growth / day:** 30-day average. **In 90 days:** forecast total with the change from today.
    - **MAPE:** forecast error of a 30-day growth_rate backtest, as a plain number. It has no sparkline because a backtest isn't a history; live per-run accuracy is in the Accuracy row.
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
  - **Accuracy:** backtest and live accuracy, labelled separately ([forecasting.md](forecasting.md#accuracy-tracking)).
    - **Forecast error by backtest date (backtest):** rolling-origin MAPE per origin date, per database (its colour) and overall (white). The panel's time range is fixed to the 30 origins.
    - **Live accuracy by run:** MAPE of each stored daily run against the actuals that have arrived since: days 1–7 (like-for-like) and all scored days, with evaluated points as bars. It shows "Builds up as daily runs accumulate" until 3 runs have scored days.
    - **Error by horizon (MAPE):** 1–7, 8–30 and 31–90 days, backtest next to live, each with its evaluated points and the share of live actuals inside the 95% band. Live cells read "pending" until a bucket has data.
  - **Collapsed rows:** **Capacity table** (risk-sorted, % used as in-cell gauge), **All databases** (one chart per database) and **About these forecasts**.
  - **Compare methods = On** adds the decompose_30d forecast (dashed light blue) to the charts and a "Days (decompose)" column to the capacity table.
    - How it works: the variable shows Off/On, and its value is a field-name pattern (`.*Decompose30d` when Off, `none` when On) that a "Filter fields by name" transformation excludes. The KQL is the same in both modes.
  - **No shared crosshair:** hover dots appear only in the chart under the mouse. A shared crosshair would put a red hover dot on every chart's capacity line, which looks like a predicted-full marker.
  - **Sorting:** tables and bar gauges sort on `RiskRank` from `DashCapacityTable()` with a Grafana "Sort by" transformation, then hide that column.
  - Grafana 13 has no option to centre panel titles; titles are kept short instead.
- **VM CPU Forecast.** The per-VM drill-down, same style. Static trace ending 2026-12-03, fixed range 2026-11-26 → 2026-12-06. Variable `$vm` (defaults to vm-02).
  - **Tiles** for the selected VM: average and peak CPU, forecast average and peak (next 3 days), seasonal pattern.
  - **Time series:** hourly actual CPU (gradient fill), forecast (dashed orange) with its out-of-sample 95% band, hourly peak (gray) and its forecast (dotted); legend table with min/max/mean/last.
  - **All VMs:** overview table with in-cell gauges; click a VM to switch to it. **About this data** (collapsed) explains the trace.

![Growth patterns and compute](images/growth-patterns-and-compute.png)

![Per-database charts with risk zones](images/per-database-risk-zones.png)

![Accuracy row](images/accuracy-row.png)

![VM CPU Forecast](images/vm-cpu-forecast.png)

## Edit a dashboard
Provisioned dashboards can't be saved from the UI, so the workflow is:
1. Open the dashboard → **Edit**, and make your changes.
2. Choose **Export → Export as JSON**. Leave "Export the dashboard to use in another instance" **off**, so the data source stays referenced by uid `adx-forecastdb`. Copy or download the JSON.
3. Replace the file in `grafana/dashboards/` (keep its `uid`), then discard the unsaved changes in the UI.
4. Grafana reloads the file within 30 seconds. Commit the JSON.

## Notifications
The alert uses Grafana's default notification policy and contact point (`grafana-default-email`). Without SMTP that contact point can't send anything, but firing alerts still appear under **Alerting → Alert rules**. To add email or Slack:
1. Copy `grafana/provisioning/alerting/contact-points.yaml.example` to `contact-points.yaml` and keep the receivers you want.
2. Put the values in `.env`: `ALERT_EMAIL_TO`, or `SLACK_WEBHOOK_URL` (a Slack incoming webhook). For email, also set the SMTP settings `GF_SMTP_ENABLED=true`, `GF_SMTP_HOST`, `GF_SMTP_USER`, `GF_SMTP_PASSWORD` and `GF_SMTP_FROM_ADDRESS`.
3. Add those variables to the `environment:` list in `docker-compose.yml`, then run `docker compose up -d`.
