# Free GB energy prices, school holidays and COVID restrictions

## Deployment on 22 December 2026

All eight products are in the [catalogue](../catalogue/datasets.json). The
[runbook](operations.md#price-and-calendar-timers) covers the three workers.
The price backfill is asynchronous. The dates in the research table are
provider observations. Check each manifest before assuming local coverage.

| Collection | Verified initial result |
| --- | --- |
| Live prices | Same-day and prior-day Elexon system prices and MID, the rolling NESO N2EX CSV, and current Agile import rates for 14 areas. Capture changed responses with first local observation time. |
| Elexon and Agile history | 4,064 system-price days, 537 MID windows and 5,264 Agile region/product/month windows queued through 21 December 2026. A completed request may contain partial data or no rows. |
| LCCC IMRP | 19 pages, 91,825 unique consecutive hours and no null prices from 29 June 2016 23:00 through 20 December 2026 23:00 UTC. The first settlement date is 30 June 2016. |
| ONS gas | All six annual workbook releases validated. The latest contains 3,269 daily observations with no missing dates or prices. Earlier editions overlap. |
| School holidays | Six years, 434,933 rows including GB totals. Each weighted GB total agreed within 0.0005. |
| COVID policy | Pinned UK file verified by Git blob ID. The GB selection has 3,288 rows with a unique date for each nation and no missing stay-at-home or simple average stringency entries. |

### Data issues for the explorer

- During the 23 December 2026 collection interruption around 05:42–09:31 UTC,
  intermediate GB MID, system price, N2EX and Agile changes may have escaped
  observation. The first post-interruption Elexon captures arrived at 09:32.
  The [electricity guide](datasets/electricity/README.md#live-coverage-on-23-december-2026)
  describes the implications for demand comparisons. An unchanged response
  can share an earlier receipt, so a receipt gap alone cannot prove downtime.
- The assembled first MID week starts on 12 September 2016. Its first
  observed interval is 13:30 UTC that day, earlier than the first positive
  morning probe. APXMIDP and N2EXMIDP have different missing periods.
  The first system-price day has only the period beginning at 23:30 UTC.
- The first Agile region A file contains 1,487 of the 1,488 half-hours in
  January 2017, beginning at 00:30 UTC. Five of the seven product codes
  return prices for 1–21 December 2026 in area A. Two return no rows.
  Some codes still have rates after sign-up closes, and some have historical
  rates before sign-up opened. Keep overlapping products separate. The tariff
  catalogue contains the provider's availability dates. The worker pins
  seven observed import versions. New product codes need review.
- Each live Parquet file groups distinct rows by UTC receipt date. It retains
  the earliest receipt for that version that day. A raw response is retained
  when its content changes for the requested window. Use its manifest for
  response membership. Repeated identical polls update the health check time.
  An unchanged pre-midnight capture may be the latest known value today.
- Live and historical observations overlap. Never concatenate them and sum.
  Keep the latest validated edition of each historical partition for an
  updated view. For a replay, restrict to files received by the cutoff.
  For LCCC select one revision per page and verify identifiers and
  chronological continuity across page boundaries. For gas select one
  workbook vintage. The 2022 release includes 1 January 2023 and the
  2024 release includes dates in January 2025.
- The six school files have 204, 205, 205, 206, 206 and 206 authority labels
  respectively, excluding Total. Check the authority list and multiplier
  for each edition before regional aggregation.

## Electricity

| Product | Free access verified | What the price represents |
| --- | --- | --- |
| [NESO / Nord Pool N2EX](https://www.neso.energy/data-portal/day-ahead-power-exchange-prices-nordpool) | [CSV resource](https://www.neso.energy/data-portal/day-ahead-power-exchange-prices-nordpool/_n2ex_gb_day-ahead_price), 46,057 hourly labels from 20 September 2021 22:00 to 23 December 2026 22:00 GMT | GB day-ahead auction, £/MWh. A rolling file intended to cover five years. |
| [Low Carbon Contracts Company IMRP](https://dp.lowcarboncontracts.uk/dataset/imrp-actuals) | [CKAN JSON](https://dp.lowcarboncontracts.uk/api/3/action/datastore_search?resource_id=d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e&limit=2), 91,825 rows, first and last IDs dated 30 June 2016 and 20 December 2026 | Hourly GB day-ahead reference for intermittent CfDs, weighted across indices, £/MWh. Updated daily. |
| [Elexon Market Index Data](https://www.elexon.co.uk/bsc/glossary/market-index-data/) | [MID sample](https://data.elexon.co.uk/bmrs/api/v1/datasets/MID?from=2026-01-15T00%3A00Z&to=2026-01-15T01%3A00Z), half-hourly. Partial coverage from 12 September 2016 | Short-term wholesale trading proxy. Keep price in £/MWh, volume, provider, start time, settlement day and period. |
| [Elexon System Buy and Sell Prices](https://bmrs.elexon.co.uk/system-prices) | [Settlement day sample](https://data.elexon.co.uk/bmrs/api/v1/balancing/settlement/system-prices/2026-01-15), half-hourly. First populated sample day 6 November 2015 | Imbalance prices in £/MWh. The API includes same-day indicative values and later calculations. |
| [Octopus Agile](https://octopus.energy/help-and-faqs/articles/what-is-agile-octopus-and-how-do-i-join/) | [Public tariff example](https://api.octopus.energy/v1/products/AGILE-24-10-01/electricity-tariffs/E-1R-AGILE-24-10-01-A/standard-unit-rates/?page_size=1), half-hourly, 14 regions checked | A retail signal a flexible household can actually respond to. Keep tariff version, region, effective interval and p/kWh with and without VAT. |

**Day-ahead coverage.** Use NESO CKAN package
`day-ahead-power-exchange-prices-nordpool`, resource
`4f27eea5-7038-4f73-9740-e3e4ad47c26a`. The provider specifies GMT. The
CSV had unique date/period pairs and no empty prices, but it omitted 24 hourly
starts from **11 December 2026 23:00 through 12 December 22:00 GMT inclusive**.
Flag these as missing. A gap in this copy does not establish that trading
stopped. Keep IMRP alongside N2EX as a second series. Substituting IMRP
silently would change the definition. Both LCCC CSV links returned HTTP 403
during this check. The documented DataStore JSON route worked without a key.
Page it in stable ID order and retain IMRP_Date, Settlement_Period and
IMRP_Amount. The autumn clock change on 25 October 2026 had 25 hourly periods.
Check spring days and UTC mapping before use. The latest observed LCCC date
lagged delivery, so a day-ahead label alone cannot establish time of access.

**Intraday and imbalance.** MID is a summary of short-term trades. It gives
neither an order book nor a sequence of executable intraday quotes for the
same delivery period. Sampled providers included APXMIDP and N2EXMIDP. Keep
zero volumes and avoid interpreting a placeholder zero as a free trade.
Both ends of the tested MID time window were included. The 00:00–01:00 UTC
sample on 12 September 2016 was empty. Later hours on that day have data.
Elexon's [index definition](https://bscdocs.elexon.co.uk/bsc-module/category-3-documents/market-index-definition-statement)
governs any combined measure.

The [system price endpoint](https://bmrs.elexon.co.uk/api-documentation/endpoint/balancing/settlement/system-prices/%7BsettlementDate%7D)
returns the latest calculation per period. The 5 November 2015 query was empty
and 6 November had data. Preserve systemBuyPrice, systemSellPrice,
createdDateTime and derivation fields. Elexon describes an initial indication
around 15 minutes after the half-hour ends and a next-day refresh. A same-day
sample for 11:30–12:00 UTC had a creation time of 12:18:30. Capture actual
receipt and retain the full revision sequence. The [ONS electricity workbook](https://www.ons.gov.uk/economy/economicoutputandproductivity/output/datasets/systempriceofelectricity)
offers a daily cross-check. We have not established a free continuous
half-hourly series back to 2001 or a free historical intraday trade tape.

**Retail.** Discover products through the [Octopus public catalogue](https://api.octopus.energy/v1/products/?brand=OCTOPUS_ENERGY).
Separate import, export and payment methods. The deployed selection covers 14 areas. Use the product metadata and actual
interval coverage to audit each generation. Regional exposure and customer counts cannot be inferred from the price.

## Natural gas

Use the [ONS System Average Price of gas workbook](https://www.ons.gov.uk/economy/economicoutputandproductivity/output/datasets/systemaveragepricesapofgas)
for a simple daily series. The edition released 17 December 2026 contained
daily dates from **1 January 2018 to 13 December 2026**. The edition year is
the release year. Earlier workbooks overlap and can be retained as separate
vintages. The 2021 workbook also started in 2018. Read the daily raw price
separately from the rolling seven-day average and monthly series. The native
unit is p/kWh. Multiply by 10 for £/MWh.

[National Gas](https://www.nationalgas.com/our-businesses/day-commodity-market)
describes a volume-weighted price for the delivery gas day on the On-the-day
Commodity Market. It is a realised spot reference. For earlier releases
investigate its [Gas Data Portal](https://www.nationalgas.com/our-businesses/operational-data/gas-data-portal)
and Data Item Explorer for SAP and marginal buy/sell prices. Verify the item
identifiers, units, gas-day boundaries, history and terms before automation.
[Ofgem](https://www.ofgem.gov.uk/news-and-insight/data/data-portal/wholesale-market-indicators)
also reports monthly averages of day-ahead gas contracts. These can describe
price regimes. A free daily NBP day-ahead quote history remains unverified.

## COVID restrictions

Use the [Oxford COVID-19 Government Response Tracker UK file with notes](https://github.com/OxCGRT/covid-policy-dataset/blob/main/data/subnat_fullwithnotes/OxCGRT_fullwithnotes_GBR_v1.csv).
Verified Git blob `c704ab803b59522c017f9aeb52defee569765d30`. Each of
England (UK_ENG), Scotland (UK_SCO) and Wales (UK_WAL) has **1,096 daily
STATE_TOTAL rows, 1 January 2020 through 31 December 2022**. Exclude UK_NIR
and the UK aggregate for GB. Use the [codebook](https://github.com/OxCGRT/covid-policy-dataset/blob/main/documentation_and_codebook.md)
to retain school and workplace closures, stay-at-home rules, internal travel,
scope flags, vaccination distinctions, notes and the stringency index.
A targeted restriction can apply to just part of a nation. Preserve that
distinction. Keep missing values distinct from recorded absence of a measure.

Use policy effective dates for retrospective analysis. For genuine historical
forecasts, establish announcement times separately or classify the feature
as retrospective. The final curated file incorporates later corrections.
A supplement for English local restrictions is the [ONS district tier archive](https://github.com/ONSgeo/Covid19_Tiers),
with seven dated files from 2 December 2020 through 5 January 2021. ONS flags
possible retirement of those files. This is only a short interval in England.

## School holidays

[NESO School Holiday Percentages](https://www.neso.energy/data-portal/school-holiday-percentages)
is the first choice. Discover the six CSVs through [CKAN](https://api.neso.energy/api/3/action/package_show?id=school-holiday-percentages).
All six opened anonymously. Coverage runs from 19 June 2021 to 7 June 2027
across school years 2021/22–2026/27. It excludes private schools.

- Retain Local_Authority, Multiplier, Date and School_Holiday. Keep the
  supplied Total rows separate. In 2026/27 there were 206 authority labels
  and 349 dates. Authority flags were binary and the national figure was a
  fraction between zero and one. The maximum discrepancy between the weighted
  sum and published Total was below 0.0005.
- Map names to authority codes by edition. For each region and date use
  the sum of weights for authorities on holiday divided by total regional
  weight. Flag incomplete geography or missing inputs. Preserve annual
  weights and boundary versions. These are population weights.
- Parse 2024/25 as day/month/year. The other sampled years used ISO dates.
  NESO explains that gaps **between** annual files represent no holidays.
  Validate each edition before filling such gaps. Keep unexpected internal
  gaps and years outside coverage unknown. Treat dates as British civil dates.
- For earlier years, [local councils](https://www.gov.uk/school-term-holiday-dates)
  are a possible route. [Leeds](https://ckan.publishing.service.gov.uk/dataset/school-term-times)
  lists data from 1993. A consistent GB-wide pre-2021 history remains open.
  Record exceptional COVID school closures independently of planned holidays.

## Provenance and reuse

Retain original files, stable provider IDs, checksums, licence evidence and
separate delivery/effective, issue, publication and receipt timestamps. Keep
unknown times null. A 42-hour replay must exclude prices for hours whose
auction results were unavailable at the forecast origin. Store the raw
sources separately from Parquet tables and version any weighted regional
or GB indicators as derived products.

- The [NESO licence](https://www.neso.energy/data-portal/neso-open-licence)
  requires “Supported by National Energy SO Open Data” and excludes some
  third-party rights. N2EX also carries a rights notice. Review Nord Pool
  permissions before any redistribution.
- LCCC metadata lists the UK Open Government Licence. Check the applicable
  attribution and upstream rights at release. For Elexon retain the
  [BMRS data attribution](https://www.elexon.co.uk/bsc/data/balancing-mechanism-reporting-agent/copyright-licence-bmrs-data/)
  and follow the [API terms](https://www.elexon.co.uk/bsc/data/balancing-mechanism-reporting-agent/copyright-licence-use-bmrs-api/).
- [OxCGRT](https://github.com/OxCGRT/covid-policy-dataset) is CC BY 4.0.
  Credit Oxford's Blavatnik School of Government and document modifications.
  Review [ONS terms](https://www.ons.gov.uk/help/termsandconditions), National
  Gas and Octopus permissions for their respective products. Free download
  alone does not settle redistribution rights. Publication remains disabled.
