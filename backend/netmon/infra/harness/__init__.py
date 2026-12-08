"""[infra-F0] F0-10 load harness (architecture § IT.3.10, design § 3.9, decision D20).

`netmon infra-harness --database-url … --profile small --out DIR` starts NetworkMonitor in this
process against a **throw-away** database (it refuses a database that already has users), with
`NETMON_LOAD_HARNESS=1` so the `synthetic` kind is available, creates synthetic devices with
bindings of two synthetic service templates (plus optional ordinary `ping` sensors against
127.0.0.1), opens WebSocket clients (half `filtered`) and a dashboard-data client, runs a
warm-up and a measured period, and writes `report.json` + `report.md` to the output directory.

Modules: `profiles` (profiles and the synthetic templates), `probes` (process / PostgreSQL /
event-loop samplers, percentiles), `report` (schema, verdict, Markdown), `run` (orchestration).
"""
