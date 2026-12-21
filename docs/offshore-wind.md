# Does gb_large include offshore wind?

**Keep the current bounds.** On 21 December 2026 we compared the full
footprints of 130 published offshore wind agreement features with the
[map in the README](../README.md#choose-a-region). All were inside
49–61.5° N and 10° W–3.5° E. The tightest margin is on the east.

| Edge | Closest agreement | Extreme coordinate | Approximate margin |
| --- | --- | --- | ---: |
| East | Norfolk Vanguard East | 3.14473° E | 24 km |
| North | Stoura Offshore Wind Farm | 60.52988° N | 108 km |
| West | Spiorad na Mara | 6.97818° W | 176 km |
| South | Morlion (formerly Wave Hub) | 50.34500° N | 150 km |

Nine agreements extend east of the original CAMS boundary at 2.5° E.
These are Dogger Bank C, Sofia, East Anglia ONE, East Anglia ONE North,
East Anglia THREE, Hornsea Project 3, Norfolk Boreas and both Norfolk
Vanguard sites. The new extent provides at least one 0.25° ERA5 grid
interval east of every footprint. It leaves little room for extra upstream
weather context there.

## What we checked

- [The Crown Estate wind site agreements, England, Wales and Northern Ireland](https://services2.arcgis.com/PZklK9Q45mfMFuZs/arcgis/rest/services/WindSite_EngWalNI_TheCrownEstate/FeatureServer/0).
  The layer returned 72 features, including Celtic Sea Round 5 agreements.
- [Crown Estate Scotland offshore wind](https://services3.arcgis.com/nGV4jiurzcahJ9LV/arcgis/rest/services/Offshore_Wind_Crown_Estate_Scotland/FeatureServer/0).
  The layer returned 58 features. We converted longitudes to the −180° to
  180° convention before checking them.
- The [ScotWind offers](https://services3.arcgis.com/nGV4jiurzcahJ9LV/arcgis/rest/services/ScotWind_Offers_Crown_Estate_Scotland/FeatureServer/0) and
  [INTOG application areas](https://services3.arcgis.com/nGV4jiurzcahJ9LV/arcgis/rest/services/INTOG_Application_Areas/FeatureServer/0) also fit.
  These 20 and 13 features can overlap the main layers and are excluded
  from the count and map.

We queried each FeatureServer layer's `/query` endpoint with `where=1=1`,
`returnGeometry=true` and `outSR=4326`. We checked returned feature counts
against `returnCountOnly=true` and verified that the transfer limit was not
exceeded. The two main layers contain 14,622 polygon vertices. We compared
all vertices against the four inclusive bounds. For approximate distances
we used 111.195 km per degree of latitude and multiplied longitude differences
by the cosine of the vertex latitude.

The two main layers classified 59 features as active or operational. The
remaining 71 range from early planning to construction. Agreement boundaries
can include multiple phases, extensions or demonstration sites. They do not
establish the number of turbines, whether a project will proceed, where it
connects, or how much it contributes to GB supply.

Recheck new leases and boundary revisions, particularly after
[Offshore Wind Leasing Round 6](https://www.thecrownestate.co.uk/our-business/marine/offshore-wind/round-6).
Search areas are prospective. The map uses only the two main agreement layers.
A geometric intersection does not guarantee a useful measurement. In particular,
[gridded CAMS](datasets/cams/README.md) has offshore masks.

## Map credits

Contains data provided by The Crown Estate that is protected by copyright and database rights.

Contains public sector information, licensed under the Open Government Licence v3.0, from Crown Estate Scotland.

Land polygons from [Natural Earth](https://www.naturalearthdata.com/downloads/10m-physical-vectors/10m-land/).
The map uses [The Crown Estate open data terms](https://www.arcgis.com/home/item.html?id=22a1be6fb0c5416e9369f97743f387b1)
and [Crown Estate Scotland source terms](https://www.arcgis.com/home/item.html?id=b9c7d514362f40ceb3fe299b47aeb8b3).
These data have separate terms from the repository code.
