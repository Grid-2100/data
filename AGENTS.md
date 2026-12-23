# Working on Grid 2100

Read `README.md`, `docs/operations.md`, `docs/repository-structure.md` and
`docs/catalogue-design.md` before continuing the data work. The original
`docs/data-acquisition-plan-2026-12-20.md` records the pre-implementation assessment.

- Grid 2100 is independent of OCF and NGED. Never use confidential NGED electricity
  data or their site mappings. Do not import their code or derived research outputs.
- Existing projects, environments, archives and symlinks must remain unchanged.
  Existing public upstream weather data are reuse candidates only after provenance,
  licence, transformation and permission checks; inspection is not approval to adopt.
- Work on data infrastructure only for now. No training or public website work.
- Routine GitHub pushes to this repository are authorised as described below.
  Other external publication, deployment and messages to providers require approval.
- Do not spend money or create chargeable resources. Use free provider access;
  no paid APIs, requester-pays buckets or cloud compute. Jack's BT connection is
  1 Gbps with unmetered ingress; this is not permission for provider-side charges.
- Jack approved implementing unattended workers, recovery tests and starting
  ERA5 and the public OCF UK PV snapshot on 20 December 2026. Pilot ECMWF ARCO
  first. Systemd services for these acquisitions are authorised. ENS reuse is on
  hold. Jack subsequently approved the full CAMS GB gridded 2005–2025 history.
  Its separate systemd service shares the Copernicus lock with ERA5.
  On 22 December Jack approved live electricity collection, the public backfill and
  a bounded Google ARCO pilot. The separate power timers must leave ERA5 and CAMS
  running. Check docs/datasets/electricity/README.md and the operations guide.
- The eight public price and calendar datasets were authorised on 22 December.
  Use the same stage/domain/live-or-history layout as existing tabular archives.
  Read docs/prices-and-calendars.md and check scripts/health.py before changes.
  New series workers use separate systemd timers. No external monitoring or
  SaaS billing has been authorised.
- On 23 December Jack requested frequency collection. The live power worker
  retains Elexon 15-second frequency and five-minute rolling transmission demand.
  The separate power@frequency timer archives NESO monthly files and the
  initial Elexon gap. See docs/datasets/electricity/README.md for clock caveats.
- On 22 December Jack approved the full historical and continuing EUMETView
  JPEG collection for gb_large. See docs/datasets/satellite/README.md. Use
  grid2100-eumetview.timer and the dedicated .venv-eumetview environment.
  Keep original JPEGs once and preserve pilot paths referenced by daily indexes.
  Polar satellite imagery remains a research proposal.
- On 22 December Jack approved acquisition of independent DER source files.
  See docs/datasets/der/README.md and the DER runbook. No matching or
  de-duplication yet. Keep raw personal and connection details private.
  Do not print data rows or publish files. Use only public upstream services
  and separate user-configured keys for gated portals.
- Save reusable gridded weather arrays in tidy Icechunk stores with documented
  chunking, coordinates, units, source revisions and acquisition manifests.
  Jack clarified that tabular UK PV should retain its sensible upstream Parquet
  layout; Icechunk is not required for every dataset. Retain native sources and
  tabular metadata where useful for provenance.
- Include ERA5 irradiance; prefer CAMS in future ML experiments.
- Consider Dynamical.org for NWP and Google ARCO ERA5, including chunk-transfer costs.
- Use the isolated uv environment, configurable roots and Polars for tabular work.
  No pandas or DuckDB workflows, and no MLflow.
- Never display or commit credentials. `/tmp` is RAM-backed: no substantial data there.
- Proposed budgets: 3 TiB HDD, 150 GiB data SSD, including partial files and caches.
  Verify the actual mount and expected UUID before writes; stop if unavailable.
- Preserve valid/observation time, forecast initialisation/issue time, provider
  publication time, and actual receipt time separately. Unknown times remain null.
- Keep findings and decisions in version-controlled Markdown and catalogue records.
- The planned historical GB demand explorer is a future use case only. For
  each dashboard-relevant issue, update the dataset guide with affected fields,
  dates, area, edition, evidence and implications for comparisons. Update
  catalogue licence, attribution and reuse notes as evidence changes. Link
  cross-dataset caveats from docs/demand-explorer.md.
- ERA5 and CAMS run under user systemd. UK PV's pinned snapshot is complete. Check
  `grid2100 status` before touching the queue. Preserve stored provider
  job IDs and Icechunk snapshots; never blindly reseed new editions or clear state.
- The local checkout stays at `/home/jack/dev/grid-2100`: services use that path.
  `origin` is `https://github.com/Grid-2100/data.git`, currently public. Jack authorised
  routine pushes of reviewed code and documentation to this repository on
  21 December 2026. Keep datasets, private information and credentials out of Git.
- Do not update the live environment or writer layout while acquisition runs.
  Stop only the relevant Grid 2100 service/timer before a production upgrade,
  validate the change and then resume it; leave other projects' services alone.
