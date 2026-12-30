# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A working prototype of a production-line dashboard for a horseshoe line (Kerckhaert): TimescaleDB + Grafana, with a Python simulator filling the database until real integrations (IO-Link master ifm AL1306 via MQTT/REST, Hitachi PLC via OPC UA, through Node-RED) replace it. All user-facing text, SQL comments, dashboard titles and the README are in **Dutch**; keep new content in Dutch.

There is no build step. Python is formatted and linted with ruff (`ruff.toml`). Everything runs through Docker Compose. Tests: `test/kpi_test.py` (KPI layer) and `test/koppeling_test.py` (PLC → Node-RED → DB chain, against the PLC emulator).

## Commands

```bash
docker compose up -d                 # start; http://localhost:3000 (admin/admin)
docker compose down -v && docker compose up -d   # wipe all data and re-run DB init + 14-day history
docker compose logs -f simulator     # watch history generation / live simulation
docker compose up -d --build simulator   # after editing simulator/*.py
ruff format . && ruff check .        # Python style (ruff.toml)
psql postgresql://postgres:lijn_admin@localhost:5433/lijn   # query the DB directly (localhost only)
docker compose run --rm -v "$PWD":/repo -w /repo simulator python test/kpi_test.py   # KPI test (separate DB lijn_test)

# line mode with the PLC emulator (own project 'kerckhaert-emulator', own DB volume, test passwords in
# test/emulator.env; same ports, so `docker compose stop` the demo first). Editor on localhost:1880 (admin/test_admin).
docker volume create kerckhaert-emulator_db-data   # once; to reset: `down`, then `docker volume rm` it
docker compose --env-file test/emulator.env up -d --build
docker compose --env-file test/emulator.env \
    run --rm -v "$PWD":/repo -w /repo plc-emulator python test/koppeling_test.py   # ~2 min, emulator only
```

- `db/init/*` only runs on an **empty** `db-data` volume. Any schema/seed change requires `down -v` (demo) or removing the external volume (line mode, where `down -v` deliberately keeps the DB).
- Dashboard JSON in `grafana/dashboards/` is file-provisioned and reloaded every 30 s; no restart needed. UI edits are allowed but are stored in Grafana only. Export them back to JSON to keep them in git.
- Running the simulator outside Docker: set `DATABASE_URL`; `LIVE=0` generates history and exits; `SEED` makes runs reproducible.

## Architecture

**Data flow:** `simulator` → TimescaleDB (`lijn` DB) → Grafana (datasource uid `timescale`, read-only role `grafana_reader` created by `04_grafana_user.sh`). The simulator deliberately writes to exactly the tables a future Node-RED integration would write to. Treat the schema as the contract between the integration and the dashboards.

**Data model (`db/init/01_schema.sql`)**, a hybrid model:
- Generic registry: `device` (one active row per `tag`, enforced by a partial unique index; replacements create a new row via `fn_replace_device()`, and history stays on the old device) and `signal` (unit, kind `analog|counter|binary|state`, source address, **warn/alarm limits**).
- One measurement table `measurement_1m` (min/avg/max/last/samples per signal per minute). How to interpret it depends on the kind: counter → `last`, binary → `avg` = fraction of the minute the signal was on, state → `max` = worst state.
- Per-event tables: `machine_state`, `cycle`, `alarm`/`alarm_def`, `calibration`/`calibration_attempt`/`calibration_value`/`calibration_reference`, `device_event`/`event_code`, `parameter_change`, `maintenance_log`.
- Helpers used heavily by dashboards: `v_signal` (signal + device, with `is_current`, `device_label`), `v_signal_latest`, `fn_shift_start()` (8 h shifts 06/14/22 Europe/Amsterdam), `fn_state_intervals(t0, t1)`.
- Times are `timestamptz` stored in UTC; shift logic uses Europe/Amsterdam.

**Timescale layer (`02_timescale.sql`):** hypertables `measurement_1m` and `cycle`, compression after 7 days, continuous aggregates `measurement_1h` and `cycle_1h` (real-time, `materialized_only = false`), 2-year retention on the raw tables.

**Limits live in the database, not in Grafana.** Maintenance notifications, the "current values and limits" table and threshold lines in graphs all read `signal.warn_*`/`alarm_*`. Don't hardcode thresholds in panels.

**KPI layer (`05_kpi.sql`, documented in `KPI_SCHEMA.md`):** the PLC keeps cumulative persistent counters/timers (`plc/GVL_KPI.st`), stored as `counter` signals on device `PLC` (`kpi_*` keys). Always compute with `fn_kpi_increase` / `fn_kpi_series` (reset-aware toename; whole hours from `measurement_1h`), never with raw `last` differences. `fn_kpi_deltas` is PL/pgSQL with `EXECUTE` on purpose: as a SQL function it got a generic plan and was ~100× slower. There are no orders: a "run" (`v_run`, `fn_run(0)` = current) is a period with one product. OEE = `fn_kpi_oee(t0, t1)` with ideal time from `product.nominal_cycle_s`; kalibratie counts as planned downtime. Tools are `device_class = 'tool'`; a tool change goes through `fn_replace_device()`, life = strokes since `installed_at` (`v_tool_life`). Alert thresholds live in `kpi_setting`; alerts are provisioned in `grafana/provisioning/alerting/kpi_alerts.yml` (contact point is a placeholder; Grafana reloads alerting/datasources only on restart).

**PLC integration (Node-RED, documented in `KOPPELING.md`):** `docker-compose.lijn.yml` is an override with top-level `name: kerckhaert-lijn` (separate containers/volumes; the simulator gets a profile so it never runs there). Node-RED (`nodered/`) reads OPC UA every second and writes `measurement_1m`, `machine_state`, `alarm`, `cycle`, and calls `fn_replace_device()` on a tool change. No NodeIds or codes live in the flows: everything comes from the DB via `fn_koppeling_config()` (`06_koppeling.sql`: `plc_node`, `plc_status_code`, `alarm_def.plc_index`, plus `signal.address` for `source = 'opcua'`). It writes as role `koppeling` (`07_koppeling_user.sh`, `statement_timeout` 30 s). State, alarms and cycles are written through idempotent functions (`fn_koppeling_write_state/_alarms/_cycles`); Node-RED (and the simulator, for state) re-sends the current state every minute and the DB only stores changes. A TimescaleDB job (`fn_connection_job`, every minute, not in the first 5 min after a DB start) inserts state `GEEN VERBINDING` from the last contact when no `opcua` measurements arrive for `kpi_setting.verbinding_weg_min`; it is excluded from availability and ignored by `v_run`. All queries go through one serialized in-memory write queue (function node "Schrijfwachtrij"), which retries connection errors. PLC side: `plc/GVL_Dashboard.st`, `FB_CyclusLog.st` (32-slot cycle ring buffer with PLC `TIME()` ms stamps; the slot number is written last), `PRG_Dashboard.st` (`TODO_` placeholders). `plc-emulator/` (asyncua) exposes the same NodeIds (ns=4, CODESYS-style `|var|HX.Application.…`); `ns=2;s=Emulator.Auto` = false gives manual mode for tests. Not yet integrated: IO-Link master (AL1306) and calibration data.

**Dashboards:** `01_operator.json` (uid `kh-operator`, Exor eX710 kiosk at 1280×800 with 1 GB RAM, so keep queries light; it is the Grafana home dashboard), `02_technische_dienst.json` (`kh-technische-dienst`), `03_rnd.json` (`kh-rnd`), `04_productie.json` (`kh-productie`) and `05_onderhoud.json` (`kh-onderhoud`). The last two use a datasource variable `${ds}` (`timescale` or `timescale-test`) and timezone Europe/Amsterdam. Panels are raw SQL (`rawQuery: true`, `editorMode: code`) against the `timescale` datasource. Keep the uids stable because the kiosk URL depends on them.

**Simulator (`simulator/`):** `simulator.py` (entry point: history, resume, live loop), `line.py` (the line model), `storage.py` (`Buffer`, `Registry`, `Aggregator`), `records.py` (dataclasses; field names of `Alarm`/`Calibration`/`DeviceEvent` are the column names) and `config.py` (env vars and constants). `Line.step(t, dt)` advances the line per second. `Buffer` batches inserts, `Aggregator` rolls per-second samples into minute rows, and `Registry` resolves `(tag, key)` → `signal_id`. On an empty DB it generates `HISTORY_DAYS` of history, fixes the serial sequences and refreshes the continuous aggregates. On restart, `resume()` reads counters back from `v_signal_latest` and closes open alarms, events and calibrations. It contains intentional correlations (dirty OGD550 lens → "no blank" alarms, motor heating → overload, marginal calibrations → scrap, valve V2 short circuits, V1 replaced 9 days ago). Dashboards are designed to show these, so preserve them when changing the simulator. Env: `HISTORY_DAYS`, `LIVE_IGNORE_SCHEDULE`, `DEMO_EVENT_FACTOR` (set in `docker-compose.yml`).

## Gotchas

- In time-series panels that `UNION` a `$__timeGroupAlias(...)` series with constant threshold lines, the threshold rows' time column must be `timestamptz` (e.g. `$__timeFrom()::timestamptz`), not an epoch number. Mixing the two types broke the TD dashboard (see commit 63d147a).
- New tables are readable by `grafana_reader` automatically through `ALTER DEFAULT PRIVILEGES`, but only for objects created by `postgres` after init.
- Node-RED flows live in `nodered/flows/flows.json`, bind-mounted, so a Deploy in the editor rewrites that file (commit it). The image passes `$FLOWS` on the command line, which overrides `flowFile` in `settings.js`; that's why compose sets `FLOWS`. Function code runs as an async function (top-level `await` works), but the "On Stop" (`finalize`) code does not support `await`. Extra npm modules go in `nodered/package.json` and are exposed to functions via `functionGlobalContext` in `settings.js` (offline, no runtime npm). The shared helper `warnEvery` (rate-limited warnings) lives there too; `settings.js` is only read at startup, so restart Node-RED after changing it.
- The postgres node (`node-red-contrib-postgresql`) takes credentials from env via `userFieldType/passwordFieldType: 'env'` plus `userEnv/passwordEnv`. Don't put `user`/`password` in flows.json.
- The README references `docs/datamodel_erd.png/.svg`, but there is no `docs/` directory in the repo.
- Passwords default in `docker-compose.yml` for the demo only; line mode requires all of them (`${VAR:?}`) from `.env` (see `.env.example`, which also holds the `OPCUA_*` settings). Only Grafana (3000) is published on the network; Postgres (host port 5433), Node-RED and the emulator bind to 127.0.0.1.
