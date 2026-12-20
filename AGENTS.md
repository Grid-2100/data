# Working on Grid 2100

Read `README.md`, `docs/data-acquisition-plan-2026-12-20.md` and
`docs/catalogue-design.md` before continuing the data work.

- Grid 2100 is independent of OCF and NGED. Never use confidential NGED electricity
  data or their site mappings. Do not import their code or derived research outputs.
- Existing projects, environments, archives and symlinks must remain unchanged.
  Existing public upstream weather data are reuse candidates only after provenance,
  licence, transformation and permission checks; inspection is not approval to adopt.
- Work on data infrastructure only for now. No training or public website work.
- No external publication, push, deployment or messages to providers are authorised.
- The initial acquisition plan is awaiting review. Do not start bulk downloads or
  install collection timers until Jack approves that next phase.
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
