# OCF UK PV

Our [upstream snapshot](https://huggingface.co/datasets/openclimatefix/uk_pv/tree/02f17566e1b1a56dc8fd25cfabec67f065066e07)
contains 263 files at revision `02f17566e1b1a56dc8fd25cfabec67f065066e07`.
We retain the original Parquet files, `metadata.csv`, `bad_data.csv` and
supporting documentation. Access to the public distribution is gated.

| Series | Files span | Interpretation |
| --- | --- | --- |
| Thirty-minute | November 2010–April 2025 | Interval energy in Wh, labelled at the end. Multiply by two for mean W. |
| Five-minute | January 2018–November 2024 | Scaled instantaneous samples. The provider specifies multiplication by twelve to recover W. |

Summing five-minute samples need not reproduce the half-hourly energy.
Check for missing midnight rows at month boundaries before joining files.
Preserve the provider's bad-data annotations and distinguish absent readings
from measured zero generation. File coverage does not imply continuous
operation of any individual installation.

See the [snapshot inventory](../../data-acquisition-plan-2026-12-20.md#public-ocf-uk-pv-snapshot)
for the source record and file counts.
