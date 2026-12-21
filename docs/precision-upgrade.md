# Weather storage upgrade on 21 December 2026

Layout 2 applies [variable-specific rounding to ERA5](datasets/era5/README.md#precision-of-standardised-data)
and [reversible packing to CAMS](datasets/cams/README.md#packed-storage).
The geographic selections, units, time labels and chunk shapes are unchanged.
The [runbook](operations.md#upgrading-old-weather-stores) describes the offline
conversion and how to open the original values.

## Workstation snapshots

Each row compares identical coverage. Sizes are the sum of Icechunk
`getsize_prefix(variable)` over the weather arrays of the named snapshots.
They exclude raw objects, coordinates, other snapshots and filesystem overhead.
These figures measure the effect on the data already held at migration time.
The mix of fields, seasons and source precision changes during a backfill.

| Archive | Original snapshot | Layout 2 snapshot | Original bytes | Layout 2 bytes | Reduction |
| --- | --- | --- | ---: | ---: | ---: |
| ERA5 single levels, gb_large | `22S2ADSCQ211WCWTWXEG` | `0N7Q1Y0EPQRSP37HWYB0` | 850,273,450 | 672,669,761 | 20.89% |
| ERA5 pressure levels, gb_large | `F98VT5CF1RX1F0JZBSC0` | `9JG9X603VSA06SY3SRW0` | 199,861,133 | 166,364,546 | 16.76% |
| CAMS, gb_large | `54RWX36PDDADP6XM8TMG` | `CGMBVW7ZECX6E8DJQNF0` | 300,600,380 | 136,512,440 | 54.59% |
| ERA5 single levels, gb-surroundings | `TEHDAF9HST29WGB4VSQ0` | `ZNDMMK26EWW7CM2EGDGG` | 1,351,936,324 | 1,022,037,360 | 24.40% |
| ERA5 pressure levels, gb-surroundings | `59Z1WFNDH8ADZ9NZY2Q0` | `QE6DSSFSDV89SEH2WCCG` | 390,110,161 | 325,828,613 | 16.48% |
| CAMS, original gb | `RNKX6D0R4K3RCFBG1JNG` | `1163P9VFD71ZNGG0Y0C0` | 24,822,149,432 | 11,333,756,845 | 54.34% |

At conversion the active single-level snapshot had 68 ingests, pressure levels had one
month, and CAMS had three months. For availability beyond those checkpoints
check the current snapshot's coverage. The old ERA5 pressure source includes
the [GRIB bitmap correction](datasets/era5/README.md).
Static fields, the separate diagnostic Shetland pilot, UK PV and original
downloads retain their existing representations. All old snapshots are
retained, so total disk usage increased during conversion.

## Verification

The migration used the existing verified archive mount, write confinement,
reservations and a private Icechunk branch. Each changed block was read back
before commit. CAMS had to reproduce every decoded float32 value and missing
mask exactly. ERA5 changes are bounded in physical units and the actual errors
are recorded per variable. The `checked_values` count includes missing cells
in the time slabs read for conversion. Use coverage for availability.

After committing, we compared the sets of initialised chunk coordinates and
checked the snapshot differences for changes outside the weather variables
and root attributes. We compared the first and last populated chunk of each
variable against the pinned originals and exercised the public readers over
complete windows in the active stores. Existing ingestion markers still
resolve to the original provider receipts.

The original CAMS region had 429,520 populated chunks from 252 monthly
ingests. All 81,289,728,000 decoded grid values and masks matched. Backfills
continued on the larger region. The first subsequent ERA5 tile recorded a
maximum solar energy change of 64 J/m². The first subsequent CAMS month
(December 2025) passed the exact comparison for all eight fields.
