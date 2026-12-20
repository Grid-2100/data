# Download review and field checks, 20 December 2026

Two rounds of adversarial review covered source selection, all downloaders and
probes, storage, credentials, conversion, readers, recovery, catalogue and
systemd deployment. Three reviewers independently examined each round. The second
round reviewed the working implementation after the first set of changes.

## Findings that affected saved data

**Three ERA5 geopotential pixels were wrong.** The original converter treated
ecCodes' numeric missing-value placeholder, 9999, as missing even when the GRIB
message had no bitmap. Three valid 900 hPa geopotential values in January 2016
were lost this way. The new decoder uses the bitmap and checks the missing count.

The [correction](diagnostics/era5-bitmap-repair-2026-12-20.json) restored exactly
those three cells from the retained, checksum-verified GRIB. The repair compared
all 206,593,920 values in January against the original payload before and after
the change. Use pressure snapshot `59Z1WFNDH8ADZ9NZY2Q0` or a later descendant.
The original snapshot `WEXJGCDJHQYXQ4C8TVC0` remains readable for audit. No
corresponding collisions were found in the acquired static or single-level GRIBs.
No replacement provider request was needed.

**CAMS contains genuine gaps.** We checked the [initial two GB months](diagnostics/cams-gb-2026-12-20.json)
against the native ZIPs, including the missing-value codes. The counts below
are quarter-hours with no valid pixel anywhere in the selected rectangle.

| Month | All-sky GHI, BHI and DHI, each | All-sky DNI | All four simultaneously | Clear sky, each |
| --- | ---: | ---: | ---: | ---: |
| January 2005 | 44 | 40 | 40 | 0 |
| June 2025 | 0 | 0 | 0 | 0 |

Each field had 6,710 of 13,800 pixels masked throughout each checked month.
In June 2025, the grid cells near Lerwick, Kirkwall, Stornoway, Newport on the
Isle of Wight, Cardiff, Edinburgh and London had all 2,880 all-sky GHI values.
The nearest cell to Hugh Town on the Isles of Scilly (49.95° N, 6.35° W) was
masked throughout both months in all eight fields. In June the nearest populated
centre was about 26 km away. No spatial or temporal imputation has been applied.
A bounding box alone does not imply island coverage. Check masks for the actual
field and months of any study.

The GB grid uses ascending latitude 49.55…61.45 and longitude −8.95…2.45.
All eight June arrays agreed with the independently requested Shetland pilot
for every overlapping value, including masks, over 2,880 × 14 × 16 points per
field. Per-month manifests retain the NetCDF source label and creation date.
Both initial months reported CAMS McClear 3.6 and CAMS Radiation Service 4.6
within ADS product 4.6_rev2. Publication times are unknown.

February 2024 subsequently passed the full worker path with 2,784 intervals,
including February 29, in snapshot `8ZBTTGYMX65HAHZCG9GG`. These three
months test the start of the archive, a leap month and the pilot overlap.

## First round

| Failure scenario | Change and verification |
| --- | --- |
| Separate ADS and CDS workers race to submit, or a crash loses a job | One shared Copernicus lock covers submission through download, including direct ARCO transfers. A durable submission intent and saved request ID support reconciliation. A real CAMS service restart during January 2005 reconnected to the same ADS request, which completed successfully. |
| Full response replaces an HTTP range during restart, mixing two objects | Discard stale bytes durably before publishing a replacement validator. Verify content range and byte counts. Recover completed partials and pending receipts locally, including with an expired remote job. |
| A mount is replaced between verification and confinement | Landlock uses the archive descriptor opened by the UUID and device check. Tests replace paths before and after confinement. Budget checks include allocated blocks and sparse logical size. |
| Metadata drift or shifted timestamps corrupt coordinates | Check ERA5 grid, level type, field identity, steps, time vectors and pre-existing coverage. Check every CAMS ZIP member, CF packing, monthly timestamp, sky and coordinate. Compare each written CAMS slab before committing and record component closure and missing counts. |
| A probe changes the pinned PV input or a retry clears a live job | Fresh probes report to scratch. Verify the pinned fleet, object identities and file count. Retry only blocked IDs. Record previous job identity on reset. |

## Second round

| Failure scenario | Change and verification |
| --- | --- |
| A worker finishes during a disk scan | Capture other reservations before starting either scan. Scan through the pinned directory descriptor. Retry failed scans up to three times, then pause on persistent failure. A transient scan failure occurred during the live run. The tests simulate concurrent release, rename and failure. |
| A replay certifies different source bytes against an old snapshot | New ERA5 markers bind the original manifest, including source hashes and receipt clocks. Existing completed manifests are preserved. Legacy commits require their original evidence. CAMS checks its raw SHA-256, selection and snapshot. |
| A redirect or an SDK link sends the API token elsewhere | Restrict API sessions to the selected HTTPS origin, validate job identifiers and suppress unsafe credential parsing errors. Fetch signed result bytes separately. Synthetic redirect tests exercised the installed SDK. No exposure was observed. |
| Rate limiting is bypassed by the next task or the other worker | Save provider cooldowns in SQLite under the shared lock, honour Retry-After and distinguish rejected submissions from ambiguous connection failures. |
| A torn partial has a plausible ETag | Resume bytes only with a provider checksum. Otherwise restart the single object using its saved job. Completed months and other chunks remain reusable. |
| Mutable ARCO metadata changes, or writes overlap chunks unnecessarily | Compare live consolidated metadata and coordinate objects with the pinned selection on first use and periodically. Check hourly coordinate slices. Align writes to existing weekly chunk boundaries. |
| A zero-length coverage slice passes a completeness check | Validate coverage shape and the actual time vector. CAMS reads require complete interval coverage and preserve native missing pixels. ERA5 accumulated fields expose interval bounds. |

## Verification and limits

The full workstation run passed 74 tests, including real hourly CDS fixtures,
synthetic leap-month and interruption cases, kernel confinement and mocked
provider failures. The suite does not contact live providers. Ruff and catalogue
validation were run separately. See [operations](operations.md) for monitoring
and fresh-install commands.

This is a fixed historical backfill. Future data updates, ERA5T reconciliation
and archive backups are separate work. A real reboot, physical USB disconnect
and power-loss test were not performed. Severe faults can still require manual
inspection. In particular, an ambiguous interrupted submission without a unique
match among recent account jobs deliberately stops new submissions. Inspect the
queue before authorising a replacement. The reviews do not establish that every
remaining upstream month is available, complete or scientifically consistent.
