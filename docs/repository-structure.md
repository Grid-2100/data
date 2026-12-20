# Repository responsibilities

Decision recorded 20 December 2026. GitHub organisation: **Grid-2100**, display name
**Grid 2100**. Jack created [Grid-2100/data](https://github.com/Grid-2100/data),
verified as public. Its URL is the local checkout's `origin` remote. Publishing
the prepared local commit still requires Jack's go-ahead under his original
no-publication instruction. No GitHub billing, visibility or Actions settings
have been changed.

| Repository | Responsibility |
| --- | --- |
| `data` | Provider adapters, acquisition and recovery, validation, catalogue, reusable standardisation and data access, provenance and operating documentation. |
| `research` (later) | Experiments, evaluation, analysis, model code and scientific reports. Pin dataset versions and Icechunk snapshots. |
| `website` (later) | Public site and forecast explorer, consuming explicitly published data/API products. |

The current `data` checkout is sufficient; create the others when they have work
to contain. GitHub stores code and small metadata, not archives, credentials,
SQLite state or caches. Downloads run on the workstation, not GitHub Actions.
No paid resources are permitted. A software licence has not yet been selected;
upstream dataset licences are recorded separately and remain applicable.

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
