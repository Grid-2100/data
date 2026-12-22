# Repository responsibilities

Decision recorded 20 December 2026. GitHub organisation: **Grid-2100**, display name
**Grid 2100**. Jack created [Grid-2100/data](https://github.com/Grid-2100/data),
verified as public. Its URL is the local checkout's `origin` remote. Jack authorised
the first push through commit `21ca0bb` on 20 December 2026. No GitHub billing, visibility or Actions settings
have been changed.

| Repository | Responsibility |
| --- | --- |
| `data` | Provider adapters, acquisition and recovery, validation, catalogue, reusable standardisation and data access, provenance and operating documentation. |
| `research` (later) | Experiments, evaluation, analysis, model code and scientific reports. Pin dataset versions and Icechunk snapshots. |
| `website` (later) | Public site and forecast explorer, consuming explicitly published data/API products. |

The current `data` checkout is sufficient; create the others when they have work
to contain. GitHub stores code and small metadata, not archives, credentials,
SQLite state or caches. Downloads run on the workstation, not GitHub Actions.
No paid resources are permitted. The software is [MIT-licensed](../LICENSE). Upstream dataset licences remain separate.

Keep each dataset's user-facing notes in `docs/datasets/<name>/README.md`
and link them from the root README. For each observation, record the edition
or snapshot, dates and area checked, evidence, effects on analysis and any
known resolution. Distinguish provider masks, incomplete acquisition and local
conversion issues. Keep detailed per-file receipts alongside the archive.

The local directory remains `/home/jack/dev/grid-2100` despite the remote name
`data`: systemd units reference that path. A future move must stop only Grid 2100
units, update paths, reload systemd and verify recovery first. Shared archives
remain outside source repositories. No runtime dependency points inside an OCF
or NGED checkout; external archives remain read-only reuse candidates.

Fresh sessions should read `README.md`, `AGENTS.md` and `docs/operations.md`, then
check the live queue and service status. Record decisions in Markdown; keep
detailed receipts and coverage manifests with the datasets. A future `research`
repository can depend on a released data-access package when needed, rather than
importing code through workstation-specific repository paths.

## Operating one workstation

Recommendation on 22 December 2026. Keep systemd timers for scheduling and
restart, the SQLite queue for retries and backfill progress, and the
dataset-specific checks in Python. The [runbook](operations.md#checking-the-workers)
lists the read-only human and JSON summaries. Group new tabular files using
the same layout as existing series and use the catalogue for cross-cutting
categories such as prices or demand drivers.

A worker can run successfully while a product stops updating. Check the last
valid interval, missing periods and last provider release as well as process
health. For future alerts, start with the feeds whose missed vintages cannot be
recovered. An off-host heartbeat can detect a workstation outage. [Sentry
Crons](https://docs.sentry.io/product/monitors-and-alerts/monitors/crons/getting-started/)
is one option after approval of costs, data handling and outbound telemetry.
No Sentry integration has been enabled.

Keep acquisition logic callable from Python without an orchestrator. Revisit
[Dagster partition backfills](https://dagster.io/docs/guides/build/partitions-and-backfills/backfilling-data)
when a correction routinely requires rebuilding several downstream products
or multiple operators need self-service partition selection. Before building
a custom scheduling UI, try one such workflow in Dagster and compare the
ongoing maintenance cost. Keep a single scheduler responsible for each job.
