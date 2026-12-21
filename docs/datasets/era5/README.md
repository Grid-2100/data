# ERA5 for GB and surrounding seas

We combine ECMWF ARCO single-level fields with CDS GRIB selections for the
remaining fields, pressure levels and static geography. The initial hourly
selection spans 1 January 2001 to 14 December 2026 inclusive on a 0.25° grid
with 51 × 55 centres in `gb_large` (49–61.5° N, 10° W–3.5° E). This is the **planned** extent. Use the
[coverage-aware reader](../../operations.md#icechunk-layout-and-access) to
check individual windows. Hourly solar energy in J/m² divided by 3,600 gives
mean W/m² over the hour ending at the timestamp.

## Regional archive

The `gb_large` stores have independent snapshot histories. We reused the
original ARCO cache and cropped three checksum-verified, wider GRIB files.
All eight static fields matched the original subset exactly, as did low
cloud cover and temperature at all eight pressure levels on 1 January 2016.
In the new store the static snapshot is `QAXPB2ZVCFVMCTVT7550` and the
first pressure snapshot is `F98VT5CF1RX1F0JZBSC0`.
We also compared 29–31 December 2025 hourly temperature, skin temperature,
10 m U wind, total cloud cover and gusts from the cached ARCO objects.
All five fields matched the original 51 × 55 subset exactly.

An ARCO time object can change as ECMWF adds hours. On 21 December 2026
`time/18` acquired 24 timestamps beyond the original shape. The worker
allows appends after verifying every timestamp within the pinned extent.

## Sea surface temperature over land

Many sea surface temperature (SST) cells are naturally missing over land.
The [Zarr v2 specification](https://zarr-specs.readthedocs.io/en/latest/v2/v2.0.html)
allows a whole chunk of fill values to be omitted. In the ECMWF
[geographically chunked store](https://arco.datastores.ecmwf.int/cadl-arco-geo-002/arco/reanalysis_era5_single_levels/sfc/geoChunked.zarr/.zmetadata),
the [SST metadata](../../diagnostics/arco-pilot-metadata-2026-12-20.json)
specifies NaN as the fill value and a chunk shape of 67,584 hours × 4 × 4.

On 21 December 2026 we checked the patch over Ireland at 52–52.75° N,
9–8.25° W. Coordinates here are cell centres. The initial download stopped
because our HTTP client treats every 404 as an unavailable source object.

| Read-only check | Observation |
| --- | --- |
| ECMWF `sst/{7,8,9,10,11}.142.171` | HTTP 404 in all five time blocks intersecting the backfill |
| ECMWF `t2m/11.142.171` | HTTP 200, all 16 cells populated for the 18,840 available hours |
| ECMWF `sst/11.142.170` and `sst/11.142.172` | HTTP 200, respectively 3 and 2 populated cells per available hour |
| Local ERA5 land–sea mask | Land fractions range from 0.818 to 1.000 across the 16 cells |
| [Google ARCO ERA5](https://github.com/google-research/arco-era5) at 00:00 UTC on 1 January in 2001, 2006, 2012, 2020 and 2025 | All five samples have 3, 0 and 2 populated cells in the west, centre and east patches respectively |

To reproduce the cross-check, select `sea_surface_temperature` from Google's
`ar/full_37-1h-0p25deg-chunk-1.zarr-v3` in `gcp-public-data-arco-era5`.
Use latitude 52–52.75° and longitude 350–352.75° east, then split the twelve
longitude columns into three groups of four. Check the coordinate arrays
directly because the stores differ in latitude order and longitude convention.

The evidence strongly supports an intentionally sparse representation of
masked SST here. The two archives distribute the same reanalysis and the
Google comparison samples five hours. A 404 alone cannot establish a mask.
The worker accepts a missing SST object only for the verified grid and
NaN fill convention when all cells of the entire source chunk are masked in
all five reference hours. It records the 404, observation time and reference
object receipts. Check `sparse_fill` in the task manifest for these decisions.
An unexpected missing object is quarantined. This sampled check cannot
exclude every historical change to a coastline or lake mask.

## January 2016 pressure data

For the original, wider `gb-surroundings` store only, use snapshot `59Z1WFNDH8ADZ9NZY2Q0` or a descendant. We corrected three
900 hPa geopotential values in our converter after identifying a collision
with a numeric placeholder. The original GRIB retained the correct values.
See the [verification record](../../downloader-review-2026-12-20.md).
