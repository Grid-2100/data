# CAMS solar radiation for GB

The [ADS gridded product](https://ads.atmosphere.copernicus.eu/datasets/cams-gridded-solar-radiation)
provides global horizontal (GHI), direct horizontal (BHI), diffuse horizontal
(DHI) and direct normal (DNI) irradiation for all-sky and clear-sky conditions.
Edition `4.6_rev2` covers January 2005 through December 2025 in our archive.
The 0.1° grid has 120 × 115 centres at 49.55–61.45° N, 8.95° W–2.45° E.

Each value is energy in Wh/m² over the 15 minutes **ending** at its UTC
timestamp. Multiply by four for interval-average W/m². The
[reader](../../operations.md#icechunk-layout-and-access) selects by interval
start and returns both bounds.

## Known gaps

On 21 December 2026 we verified that all 736,320 intervals were ingested in
Icechunk snapshot `RNKX6D0R4K3RCFBG1JNG`. All 252 monthly manifests were
checked for intervals with no valid pixel anywhere in the selected area.
Only the following days had such gaps. Times are UTC interval boundaries,
including the start and excluding the end.

| Dates | All-sky GHI, BHI and DHI, each | All-sky DNI |
| --- | --- | --- |
| 11 and 12 January 2005 | 09:45–15:15 each day | 10:00–15:00 each day |
| 10 and 11 January 2006 | 09:45–15:15 each day | 10:00–15:00 each day |

That is 88 quarter-hours per horizontal component and 80 for DNI. No
clear-sky field had a whole-area gap. We checked both January ZIPs directly.
The affected NetCDF slices contain only packed codes 254 and 255, outside
the declared valid range of 0–253. Checking only the fill code 255 would
miss some gaps. Keep missing values as NaN. Zero would imply known darkness.

Individual pixels can be masked at other times too. For example, the nearest
cell to Hugh Town on the Isles of Scilly was masked throughout January 2005
and June 2025. Check local coverage before using island or coastal sites.
See the [original mask and overlap checks](../../downloader-review-2026-12-20.md).

## Getting more recent data

The grid updates annually with about six months' lag. The separate
[point time series](https://ads.atmosphere.copernicus.eu/datasets/cams-solar-radiation-timeseries)
can reach yesterday, including at 1- or 15-minute resolution.
[ECMWF's availability and quota notice](https://forum.ecmwf.int/t/cams-solar-radiation-timeseries-new-data-availability-and-request-limits-on-ads/14735)
gives a limit of 500 CAMS Radiation requests per user per day. At one request
per location, a sweep of all 16,875 centres in the proposed larger rectangle
would require at least 34 days of quota.

A future pilot could sample representative inland, coastal and island sites
daily. Keep these interpolated point series separate, record receipt times
and compare overlapping intervals with the annual grid before combining them.
For recent maps, [EUMETSAT LSA SAF MDSSFTD](https://lsa-saf.eumetsat.int/en/data/products/radiation/)
is a candidate with 15-minute instantaneous shortwave flux and diffuse
fraction. Its units and time semantics differ from CAMS interval energy.
Neither collection is running.
