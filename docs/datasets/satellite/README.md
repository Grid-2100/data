# Satellite imagery for gb_large

Feasibility assessment, 22 December 2026. Only public catalogues, documentation
and service capabilities were queried. No pixels retrieved, accounts created,
jobs submitted or acquisitions authorised. The selection is 49–61.5° N,
10° W–3.5° E. Dates below refer to the advertised collection or the date
range searched, with gaps possible.

## Start with the explorer

For a future pilot, try one summer and one winter day of European HRV RGB
in daylight and IR 10.8 µm overnight. That gives 96 time slots per UTC day.
Check the five-minute option on a day with fast-moving cloud. A daily polar
image gives a detailed view of the same weather system. Keep that layer
out of the continuous animation.

The [EUMETView WMS capabilities](https://view.eumetsat.int/geoserver/ows?service=WMS&version=1.3.0&request=GetCapabilities)
advertise JPEG and PNG map requests with a bounding box, time and image
dimensions. These can avoid transporting full satellite scans. For WMS
1.3.0 and EPSG:4326 the latitude-first box is `49,-10,61.5,3.5`.
The following are **alternatives**. The estimates assume one rendered
frame per slot at about 900 × 1,450 pixels, 50–200 kB per JPEG and one
successful response every 1–5 seconds, through 21 December 2026 inclusive.
Neither compression nor throughput was measured. Times assume permitted
automated retrieval. They are not advertised rate limits.

| WMS layer | First advertised date | Step | JPEG archive | Serial elapsed time |
| --- | --- | --- | ---: | ---: |
| SEVIRI `msg_fes:rgb_natural` or `msg_fes:ir108` | 2020-09-01 | 15 min | 10–41 GiB each | 2.6–13 days each |
| [European HRV RGB](https://user.eumetsat.int/catalogue/EO%3AEUM%3ADAT%3AMSG%3AEVIEW) `msg_fes:rgb_eview` | 2022-03-29 | 15 min | 8–31 GiB | 2–10 days |
| SEVIRI `msg_rss:rgb_natural_nrt` | 2020-08-01 | 5 min | 31–125 GiB | 8–39 days |
| FCI `mtg_fd:rgb_geocolour` | 2024-09-23 | 10 min | 5.5–22 GiB | 1.4–7 days |

European HRV RGB combines high-resolution visible detail with thermal
information. Substituting IR at night within the same 15-minute sequence
still gives about 166,000 frames since March 2022, roughly 5–19 MB per day.
A hybrid of natural colour and IR can extend back to September 2020.
Check access, historical retention, bulk caching and terms before planning
an exhaustive WMS mirror. For sparse use consider caching requested days
only. EUMETView metadata advertises the layers, but Data Store searches
for the RGB products MSG:EVIEW and 0175 returned HTTP 404. The services
are different. No historic GetMap response was tested.

**Timing risk.** All four checked WMS examples (E-View, IR10.8, rapid natural
colour and Geo Colour) advertise `nearestValue=1`. A requested timestamp
cannot prove a matching observation. Require independent time evidence or
show the time as unverified. Check for repeated, blank or partial frames,
especially near service outages and at the northern edge. Label fallback
sources and frame age explicitly. Never use a future frame in a replay.

## Scientific archives

The [SEVIRI guide](https://user.eumetsat.int/resources/user-guides/msg-high-rate-seviri-level-1-5-data-guide)
and [instrument description](https://user.eumetsat.int/s3/eup-strapi-media/pdf_ten_040024_seviri_solcalib_cdeb793eb1.pdf#page=6)
describe 11 standard channels and one high-resolution visible channel
(HRV). Sampling at the sub-satellite point is 3 km and 1 km respectively.
HRV has three times the sampling density along each axis, nine times as
many pixels over the same area. At the centre of gb_large, the 0° view
samples roughly every 3.2 km east–west and 7.1 km north–south in the
standard bands, about 1.1 × 2.4 km for HRV. These are projected sample
spacings, not effective optical resolution.

| Collection and footprint | Availability | Search hits | Indicative transfer of whole products | At 100–300 Mbps sustained |
| --- | --- | ---: | ---: | ---: |
| [MVIRI 0° release 2](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3A0880?format=json) | 1982-08-11 to 2006-07-19, 30 min | 52,396 for **2001 to SEVIRI start only** | ~1–3 TB | ~0.3–3 days |
| [SEVIRI 0°](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3AMSG%3AHRSEVIRI?format=json) | Since 2004-01-19, 15 min | 838,723 | ~130 TB | 40–120 days |
| [SEVIRI rapid scan, 9.5° E](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3AMSG%3AMSG15-RSS?format=json) | Since 2008-05-06, 5 min | 1,750,324 | ~86 TB | 27–80 days |
| [MTG FCI normal resolution](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3A0662?format=json) | Since 2024-09-24, 10 min | 115,287 | ~90 TB | 28–84 days |
| [MTG FCI high resolution](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3A0665?format=json) | Since 2024-09-24, 10 min | 115,222 | ~96 TB | 30–89 days |

The [Data Store FAQ](https://user.eumetsat.int/resources/user-guides/frequently-asked-questions-for-data-store)
specifies 5 TB/day, ten parallel connections and 30 requests/s. Even with
a dedicated 1 Gbps link this means about 26 days for full-disc SEVIRI
or 17 days for rapid scan at the volume ceiling. The estimates above
allow for slower delivery but exclude interruptions, processing and
competition with other acquisitions. Do not plan on storing whole scans.

- MVIRI's visible, infrared and water vapour bands could bridge the start
  of the demand history. At [2.5 and 5 km nominal spacing](https://user.eumetsat.int/s3/eup-strapi-media/pdf_d4_6_ass_fid_fcdr_5c08d60543.pdf#page=11)
  the three-band crop for this bridge is about 13 GiB at two bytes per sample.
- [Rapid scan outages](https://user.eumetsat.int/s3/ope-eup-strapi-media/SEVIRI_Rapid_Scanning_Atmospheric_Motion_Vectors_Climate_Data_Record_Release_1_Quality_Evaluation_Report_6b360ef6b0.pdf#page=9)
  include scheduled interruptions. Only about 89% as many products as
  possible five-minute slots were returned. The two SEVIRI services use
  different viewing grids. Prefer the quarter-hourly view for a long
  record and use rapid scan for selected periods. For recalibration work
  also evaluate [rapid scan climate release 1](https://data.eumetsat.int/product/EO%3AEUM%3ADAT%3A0962)
  covering 2008-05-06 to 2021-09-17.
- [FCI](https://user.eumetsat.int/s3/ope-eup-strapi-media/MTG_FCI_ATBD_for_Global_Instability_Indices_Product_06806fba75.pdf#page=7)
  offers eight bands at 1 km and eight at 2 km. Four are repeated at
  finer sampling (two at 500 m, two at 1 km). The normal set alone
  would occupy about 1.16 TiB cropped as uint16. The higher-resolution
  four would add roughly another 1.16 TiB. Individual scan chunks can
  be requested. Verify which contain GB before considering full products.
- A smaller weather layer is the [SEVIRI cloud mask](https://api.eumetsat.int/data/browse/collections/EO%3AEUM%3ADAT%3AMSG%3ACLM?format=json).
  Since 2004-01-29, about 829,000 products at roughly 0.55 MB give
  ~460 GB transfer, ~47 GiB cropped at one byte per class before
  compression. At one response every 1–5 seconds allow 10–48 days.
  It gives cloud classification without visible texture or thermal detail.

### What would fit on disk?

For storage planning, project the boundary onto each native geostationary
grid, retain its enclosing rectangle and mask outside the box. Using an
ellipsoid of radii 6378.169 and 6356.584 km, satellite height 35785.831 km
and the two central longitudes gives spans of about 926 × 590 and
1,018 × 611 km in projection coordinates. Allow approximately 310 × 198
and 340 × 205 standard pixels. Verify alignment, HRV window shifts and
edge coverage from real navigation metadata before fixing any arrays.

| Native crop per catalogue hit | Full disc history | Rapid scan history |
| --- | ---: | ---: |
| VIS0.6 and IR10.8 retained in uint16 | 192 GiB | 454 GiB |
| HRV for half the slots plus IR10.8 continuously, uint16 | 527 GiB | 1,250 GiB |
| Same daylight assumption, 8-bit display planes | 264 GiB | 625 GiB |
| All 12, uint16 | 1.87 TiB | 4.44 TiB |
| All 12, ideal 10-bit packing | 1.17 TiB | 2.77 TiB |
| All 12, lossy uint8 | 0.94 TiB | 2.22 TiB |

These are dense payload estimates. For all bands multiply standard width
× height × (11 + 9) × hits × bytes per sample. Ten-bit packing is a
reference, not a measured compression ratio. Half the slots is an annual
daylight approximation. Twilight and partly lit crop edges will change it.
Allow additional room for calibration, quality flags, provenance, staging,
filesystem overhead and snapshots. Disk free space was 6.5 TiB, but
**3 TiB is the shared project cap**, including the existing collections.
Even at eight bits, both complete SEVIRI histories together exceed it.

For science, retain the 10-bit source counts in uint16 with per-scan
calibration, navigation and quality metadata. Test lossless bitshuffle
and Zstd in Icechunk. Use separate grids per service and resolution,
with short time chunks, e.g. one hour per band for a map sequence.
Test compressed sizes in summer, winter, day and night. Reserve uint8,
contrast stretches and JPEG for display. Reducing counts to eight bits
merges roughly four levels into one. A separately stretched image each
frame can introduce false temporal variations.

### Acquisition evidence and timing

[Example Data Store count query](https://api.eumetsat.int/data/search-products/1.0.0/os?pi=EO%3AEUM%3ADAT%3AMSG%3AHRSEVIRI&dtstart=2004-01-01T00:00:00Z&dtend=2026-12-22T00:00:00Z&c=1&format=json).
We used `totalResults` up to 2026-12-22 00:00 UTC, except MVIRI
(2001-01-01 to 2004-01-19). Hits are a workload proxy. Full-disc hits
exceed the roughly 804,000 possible quarter-hours. Deduplicate by
platform, cycle and edition after investigation. The FCI FAQ also
warns of preview-only products.

Treating `productInformation.size` as approximately KiB, mean sizes
for full UTC days ranged from 152,302–156,603 units for SEVIRI full
disc and 45,299–50,388 for rapid scan. Sample dates were 2005-09-18
(full only), 2010-03-15, 2017-06-15, 2025-12-15 and 2026-06-21.
FCI normal had 767,164 on 2025-12-15, high resolution 798,183–813,942
across the last two dates. MVIRI estimates use a few night and midday
examples only. No transfer rates were measured.

Data Store spatial searches select intersecting products. Do not infer
that they crop the pixels. Before a scientific backfill, check Data Tailor
support for the exact service, native grid, HRV and band selection.
The hosted service allows three concurrent jobs and 20 GB workspace.
Even at a hypothetical 10–60 seconds per scan across three workers,
839,000 jobs would take 32–194 days. Compare against local cropping,
streaming bounded batches and retaining only validated regional data
plus source identities and receipts. A one-day full-disc pilot would
transfer about 15 GB, with ~225 MiB of VIS0.6 and IR10.8 values.

Keep nominal cycle, scan start/end, line time where known, provider
publication and local receipt separate. For example the 2026-12-16
12:45 full scan ran from 12:45:09 to 12:57:42 UTC. Labelling it available
at 12:45 would leak information. Account for cloud parallax when comparing
to surface PV. Visible darkness is not clear sky.

## Polar imagery

[NASA GIBS](https://nasa-gibs.github.io/gibs-api-docs/access-basics/)
offers bounding-box maps. Its [daily layer metadata](https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/1.0.0/WMTSCapabilities.xml)
listed these corrected-reflectance true-colour JPEG mosaics on a nominal
250 m display grid. Dates refer to GIBS layers, not instrument lifetimes.
There are gaps within these ranges.

| Instrument | First to last advertised day |
| --- | --- |
| MODIS Terra | 2000-02-24 to 2026-12-02 |
| MODIS Aqua | 2002-07-03 to 2026-12-22 |
| VIIRS Suomi NPP | 2015-11-24 to 2026-11-02 |
| VIIRS NOAA-20 | 2018-01-05 to 2026-12-22 |
| VIIRS NOAA-21 | 2023-02-10 to 2026-12-22 |

At 0.2–1 MB per roughly 1,000 × 1,600 preview, one image a day across
2001–2026 needs about 2–9 GiB and 3–13 hours at 1–5 seconds per image.
A roughly 3,500 × 5,600 view at 2–8 MB would need 18–71 GiB. Multiple
tiles per day increase request time. Mosaics stitch different passes.
They cannot locate a cloud at a specific half-hour. For overpass timing
use geolocated swaths, which may only cover part of the region.

For comparison, [NASA CMR](https://cmr.earthdata.nasa.gov/search/granules.json?collection_concept_id=C2105091501-LAADS&bounding_box=-10,49,3.5,61.5&temporal=2024-06-01T00:00:00Z,2024-06-30T23:59:59Z&page_size=1)
returned 255 intersecting six-minute VIIRS VNP02IMG granules in June
2024 averaging ~206 MB, about 53 GB for that month. Sustained for a
year that is ~0.64 TB (~5–14 hours at 100–300 Mbps), before companion
geolocation or moderate bands. The five 375 m imagery bands at uint16
would take ~29 GiB/year for one complete equivalent GB view per day
on a 375 m grid, proportional to actual coverage and pass count. Terra
MOD021KM (C1378227407-LAADS) gave 230 × ~133 MB, roughly 31 GB for the
same month. Granule duration is not the local revisit interval.
[Sentinel-3 OLCI](https://www.esa.int/ga/articles/about-us/directorates/earth-observation-programmes/copernicus/sentinel-3/facts-and-figures)
is another option for detailed daytime scenes from the 2016 mission
onwards. Prefer an initial GIBS comparison before adding swath archives.

## Rights and release checks

The [EUMETSAT data policy](https://www-cdn.eumetsat.int/files/2026-02/44253%20-%20Basic%20Documents.pdf#page=211)
(articles 4–7, 12 and 14) distinguishes hourly Core products from
sub-hourly Recommended Level 1 data. Historical access at least one
hour behind is free. Check registration and licence acceptance. Original
sub-hourly numerical values are restricted for redistribution, including
a lossless crop on Source Cooperative. Check the exact product class
and terms separately for rendered maps, cache use, advanced composites
and climate records. Credit EUMETSAT, platform, distribution year and
modifications. For NASA follow the [GIBS acknowledgement](https://nasa-gibs.github.io/gibs-api-docs/#data-use-guidance-and-acknowledgements)
and each layer's source terms. No external release has been cleared.
