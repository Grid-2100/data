# Mapping distributed energy resources in Great Britain

Feasibility assessment, 22 December 2026. [Source acquisition](datasets/der/README.md)
has since begun. The matching and publication plans below remain proposals.

**Start with solar PV and batteries.** Build a register of identifiable larger
installations alongside monthly estimates for areas. The explorer can show
points or footprints where evidence supports them and shade areas for the
rest. These views overlap. Adding them would double count generation.
Public records cannot recover every domestic inverter, its AC rating, exact
position and commissioning date, or a complete history back to 2001.

The [Northern Powergrid national ECR](https://northernpowergrid.opendatasoft.com/explore/dataset/ecr_manual_combine_test/)
is a useful starting point. In our [22 December check](diagnostics/der-ecr-2026-12-22.md),
9,798 of 16,463 connected rows had a position, connection date and positive
connected registered capacity. In 5,802 connected rows, export and registered
capacity were both positive and different. These are row counts before
matching. Neither measure alone establishes the inverter rating.

## What to acquire separately

Use free public routes only. These are acquisition candidates. We have not
tested bulk access or cleared redistribution of all these products.

1. **Distribution connections, monthly.** Start with the national export and
   check totals, missing fields, freshness and both size bands against the
   source registers. Use the [public National Grid Electricity Distribution register](https://commercial.nationalgrid.co.uk/our-network/embedded-capacity-register),
   [SSEN](https://www.ssen.co.uk/our-services/tools-and-maps/embedded-capacity-register/),
   [Electricity North West](https://www.enwl.co.uk/get-connected/network-information/embedded-capacity-register/),
   [SP Energy Networks](https://spenergynetworks.opendatasoft.com/explore/assets/embedded-capacity-register-50kv-1mw/),
   Northern Powergrid and UK Power Networks
   ([under 1 MW](https://ukpowernetworks.opendatasoft.com/explore/dataset/ukpn-embedded-capacity-register-1-under-1mw/),
   [1 MW and above](https://ukpowernetworks.opendatasoft.com/explore/dataset/ukpn-embedded-capacity-register/)).
   Check portal login requirements. Use only independent public exports.
   Generation and storage coverage generally starts at 50 kW and includes
   accepted offers. Check independent networks for omissions and overlap.
   [SPEN documents mixed connected and contracted sites and removal of terminated projects](https://www.spenergynetworks.co.uk/userfiles/file/Embedded_Capacity_Register_SPEN_006_Methodology.pdf).
   Retain each monthly edition. A disappearance alone cannot date retirement.

2. **Planning and operation.** Save each [DESNZ REPD quarterly CSV](https://www.gov.uk/government/publications/renewable-energy-planning-database-quarterly-extract)
   and its release notes. Use project references, names, planning authorities,
   application references, coordinates, capacity, status and milestone dates.
   Filter UK records to GB and distinguish transmission projects. The threshold
   fell from 1 MW to 150 kW in 2021. Follow revised applications from Q2 2022.
   That same release needed a duplicate reference correction. Preserve file
   hashes even within one edition. Earlier releases may be replaced.
   Planning consent alone gives no operational capacity.

3. **Accredited generation.** Take all three XLSX parts of the
   [September 2026 Ofgem Feed-in Tariff report](https://www.ofgem.gov.uk/transparency-document/feed-tariff-installation-report-30-september-2026)
   together and backfill [earlier editions](https://www.ofgem.gov.uk/data/feed-tariff-installation-report-31-december-2025).
   These cumulative reports cover completed accreditations since April 2010.
   [Closure to most new capacity in April 2019](https://www.ofgem.gov.uk/sites/default/files/docs/2020/12/feed-in_tariff_annual_report_-_year_10.pdf)
   leaves a major gap. Compare technology, capacity and dates by small area,
   retaining geography editions as Ofgem changed codes. Avoid household linkage.
   For larger stations also snapshot [Ofgem RO and REGO accredited station reports](https://rer.ofgem.gov.uk/Reports/Dashboard)
   monthly. Reports refresh overnight. A station can participate in both schemes.

4. **Sheffield Solar.** Reuse our [existing PV_Live capacity selection](datasets/electricity/README.md).
   The [release index](https://api.pvlive.uk/capacity/) starts in July 2022.
   Beyond our existing selection, the November 2026 edition offers
   small-area monthly CSVs and a partly aggregated site list with a 25 MWp
   cutoff. Fetch only missing files. The [API guide](https://api.solar.sheffield.ac.uk/pvlive/gdocs)
   specifies **DC** installed capacity, excludes solar Balancing Mechanism Units
   and distinguishes installed from degradation-adjusted effective MWp.
   Compare on the same GSP boundaries and fleet definition. Treat this as an
   overlapping estimate, never extra sites.

5. **Benchmarks and smaller devices.** Use [DESNZ local authority statistics, 2014–2025](https://www.gov.uk/government/statistics/regional-renewable-statistics)
   for annual counts and MW, [ET 6.3](https://www.gov.uk/government/statistics/energy-trends-section-6-renewables)
   for monthly UK solar deployment and [DUKES 5.11 and 5.12](https://www.gov.uk/government/statistics/electricity-chapter-5-digest-of-united-kingdom-energy-statistics-dukes)
   for power stations and connection totals. Separate Northern Ireland where possible.
   Check [NESO TEC](https://www.neso.energy/data-portal/transmission-entry-capacity-tec-register/tec_register)
   for transmission agreements and staged duplicates. A TEC match alone cannot
   identify the physical connection type. For flexible demand, assess
   [UKPN local technology counts](https://ukpowernetworks.opendatasoft.com/explore/assets/ukpn-low-carbon-technologies-lsoa/),
   [DESNZ heat pump deployment](https://www.gov.uk/government/statistics/heat-pump-deployment-statistics-september-2026)
   and the [MCS dashboard](https://mcscertified.com/wp-content/uploads/2022/12/MCS-Low-Carbon-Landscapes-report-March-2020-December-2021.pdf).
   Free reusable installation-level MCS access remains unverified. Counts and
   thermal ratings cannot establish controllable electrical MW.

6. **Optional OpenStreetMap layer.** [Geofabrik](https://download.geofabrik.de/europe/great-britain/)
   offers GB PBF extracts, change files and annual snapshots from 2014.
   Preserve object type, ID, version, geometry and plant membership. A solar
   farm and its panel rows, or a wind farm and its turbines, describe different
   levels of one installation. Mapping dates record edits. See the
   [UK solar matching study](https://www.nature.com/articles/s41597-020-00739-0)
   for precedent. Keep OSM independent of the first register.

Watch [Ofgem's proposed Central Asset Register](https://www.ofgem.gov.uk/consultation/enhancing-asset-visibility-central-asset-register-proposals).
The consultation closed in December 2026 and awaits a decision. [Elexon's
flexibility register](https://www.elexon.co.uk/flexibility-markets/assets/)
targets market participation. Neither currently provides a verified open GB
installation inventory for this project.

## How to build and check the register

Follow the [existing layout](catalogue-design.md). Preserve each source file
under `raw/electricity/history/<snapshot-date>/<provider>/`, mirror it as
standardised Parquet and version derived tables under
`derived/electricity/history/<snapshot-date>/der/`. Record source URL, licence,
edition, hash, provider ID and original row locator. Keep the national ECR and
its source rows as alternative representations of the same evidence.

- Assign persistent IDs to sites, technology units or phases and grid connections
  separately. Store many-to-many links, evidence, confidence, manual decisions
  and matching version. Retain original units and capacity definitions. Separate
  DC MWp, confirmed inverter AC MW, registered MW, import and export limits,
  storage power and MWh. Leave unknowns null. A shared export limit belongs
  to the connection once, even with solar and storage behind it.
- Reconcile revisions within each provider first. Cross-match on explicit
  references after checking uniqueness and placeholder values. Otherwise find
  candidates by technology, nearby geometry and names. Check plausible
  dates, compatible capacities and network
  context. Distinguish substation, area centroid and plant locations. Require
  review for ambiguous candidates, expansions and multiple phases. Do not
  merge every record in a chain of plausible matches.
- Separate installation, commissioning, connection, accreditation, planned
  operation and retirement dates. Keep date precision and effective intervals
  alongside publication and receipt timestamps. Offer retrospective and
  as-known-at-the-time views. Exclude later revisions and matches from historical
  forecast inputs. Mark periods without contemporaneous evidence as unknown.
- Pilot one rural and one urban area. Manually check stratified samples of
  accepted, ambiguous and rejected matches, including high-MW sites. Report
  linkage precision and recall against a manually enumerated subset, unmatched
  MW, missing dates and capacity basis by DNO, year and technology. Compare
  compatible monthly totals with Sheffield and annual totals with DESNZ.
  Investigate negative residuals. Only estimate unlocated capacity by subtraction
  where coverage and units align. Shared upstream evidence limits independence.

## Before putting anything on a public map

The [REPD catalogue](https://www.data.gov.uk/dataset/a5b0ed13-c960-49ce-b1f6-3a6bbe0db1b7/repd)
and [Ofgem Crown copyright notice](https://www.ofgem.gov.uk/c-ofgem-2026)
point to the [Open Government Licence](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
Attribute covered material and check exceptions, third-party rights and
[register terms](https://rer.ofgem.gov.uk/Home/TermsAndConditions). Record map
display and bulk redistribution rights separately for each edition. Check
each DNO's terms, Sheffield capacity files separately from its API, and
[NESO attribution](https://www.neso.energy/data-portal/neso-open-licence).
Withhold uncertain sources from public products.

[OSM attribution and share-alike](https://www.openstreetmap.org/copyright/en?locale=en-GB)
can affect a merged dataset, even if OSM only fills gaps. Follow the
[OSMF guidance on independent layers](https://osmfoundation.org/wiki/Licence/Licence_and_Legal_FAQ/Community_Guidelines/Horizontal_Map_Layers_-_Guideline).
Publish household-scale results only after an [identification risk assessment](https://ico.org.uk/media2/aahlfdke/anonymisation-all-1-0-21.pdf).
Aggregate sparse cells across space or time and test whether differencing
successive releases discloses a single installation. Omit household points,
addresses, meter identifiers and personal names.
