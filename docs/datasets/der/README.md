# GB distributed energy resources

The [worker](../../../src/grid2100_data/der/) began collecting independent
upstream files on 22 December 2026. No asset matching, filtering to GB,
geocoding or capacity reconciliation has been applied. The
[research note](../../der-registers.md) explains how the sources overlap.
Read the [runbook](../../operations.md#der-registers) before starting a worker.

## What is on disk

Use `raw/electricity/history/<discovery-date>/<source>/` and the corresponding
`manifests/electricity/history/` tree. The directory date is the UTC day the
file was queued. Each filename has a short hash of its source descriptor.
Read the completed manifest for the actual path, source index, edition,
licence reference, SHA-256, time of receipt, original name and validation
results. Ignore partial files. Discovery dates, source modification times,
publication dates and commissioning dates have different meanings. Publication
time remains unknown unless independently established.

| Source | Selection and checks on 22 December 2026 |
| --- | --- |
| [National ECR](../../diagnostics/der-ecr-2026-12-22.md) | November processing date. All 22,121 records retrieved. Mixed operating and proposed connections. |
| Direct ECRs | Northern Powergrid's two parts (936 and 1,913 rows), the public NGED December CSV (7,495) and SP Energy Networks' smaller band (2,662). The last was processed in August. See below for access gaps. |
| [DESNZ REPD](https://www.gov.uk/government/publications/renewable-energy-planning-database-quarterly-extract) | Q3 2026 CSV, 14,968 rows. The current release page links a single edition. Keep subsequent editions. The update history alone cannot recreate previous extracts. |
| [NESO TEC](https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register/tec_register) | 2,195 rows. Agreements can cover future or staged capacity. |
| [Ofgem accredited stations](https://rer.ofgem.gov.uk/Reports/Dashboard) | Separate RO (26,579 rows) and REGO (149,318) CSVs. The same station may appear more than once. Station DNC in kW is declared net capacity. Preserve commissioning, effective and accreditation dates individually. |
| Ofgem FiT | The sitemap yielded 61 report pages, including December 2010 and September 2026. Retain the original XLS, XLSX or compressed files. Combine parts of one edition only after checking completeness. Editions are cumulative. |
| [Sheffield Solar](https://api.pvlive.uk/capacity/) | The 17 editions list 92 files. Reuse the 53 existing GSP releases by exact URL. The other 39 cover small areas and partially aggregated lists where supplied. DC MWp, changing boundaries and aggregation thresholds matter. |
| DESNZ benchmarks | Regional statistics, ET 6.3 solar, DUKES 5.11, 5.12 and 5.16, and [heat pump deployment](https://www.gov.uk/government/collections/heat-pump-deployment-statistics) workbooks. Watch for UK totals, changes of geography and retrospective revisions. |
| [OpenStreetMap via Geofabrik](https://download.geofabrik.de/europe/great-britain.html) | One dated GB public PBF at first acquisition and an annual refresh. The whole extract includes unrelated features. Filter for power assets in a later stage. Mapping dates cannot date commissioning. |

Only the provider files are acquired here. Validation is structural. Check
CSV counts against portal metadata where available, gzip integrity, XLSX
contents and ZIP CRCs, legacy XLS signature and PBF checksum. Verify units,
row definitions and sheet contents before standardisation. A file count in
the health report excludes reused GSP files. The queue also contains index
tasks and grows as older report pages are visited.

## Coverage and access

**North West gap.** The November national CSV contains 15 distinct
`licence_area` labels. None identifies Electricity North West. There are two
London variants and both EPN and SPN suffixes for South Eastern Power
Networks. Treat North West coverage as unknown. Do not plot it as zero,
assume national completeness or sum national and direct ECRs. Prefer the
direct [North West source](https://www.enwl.co.uk/future-energy/data-and-digitalisation/data-portal/)
when available. Preserve location type, export limits and capacity basis.

Eight portal CSV exports returned a header with HTTP 200 but no records,
although metadata listed between 1 and 38,223 rows. The records APIs
returned HTTP 403. This affects UK Power Networks' two bands and LSOA
counts, SP Energy Networks' larger band and all four North West products
(including demand response and MCS substation data). SSEN's independent
portal required sign-in for the file request. The worker skips these
sources without local credentials. The initial eight attempts remain in
`waiting_access`. New installations skip their discovery entirely.
SSEN discovery selects dated monthly workbooks, excluding the rolling
latest alias. No national household-level MCS register has been established.

## Access and redistribution

The raw files include personal and connection identifiers. Keep owner-only
permissions, avoid row contents in logs and never commit or publish them.
See the [catalogue](../../../catalogue/datasets.json) for provider terms.
A public download does not establish permission to republish a map or
extract. Check the source DNO for each national ECR component, the
[Ofgem register terms](https://rer.ofgem.gov.uk/Home/TermsAndConditions),
Sheffield capacity releases separately from PV_Live and Crown copyright
exceptions. Keep OSM independent. Credit © OpenStreetMap contributors
and review [ODbL obligations](https://www.openstreetmap.org/copyright)
before using the extract. Assess privacy and disclosure risk before any
public use. No external data release is approved.
