# Offline place registry

Install the optional readers and put the extracts under ignored local storage. SQLite needs R*Tree support.

```sh
pip install -e '.[places]'
crumbs import-places data/places/region.osm.pbf
crumbs import-places data/places/region.parquet
crumbs run --no-inference
crumbs place-search "Gallery" --sector attraction
crumbs nearby --lat 35 --lon 135 --radius 500 --sector transport
```

The importer accepts one provider per call. It reads local files only. It keeps provider IDs, alternate names, sectors, import hashes and source attribution. Import different snapshots in chronological order. Precedence follows the order in which Crumbs first saw each distinct file, newest import first. Replaying a known file can add newly supported features and credits while preserving newer records and stable IDs. Missing features in a new extract are not deleted. A location alone never confirms a visit.

The CLI and `/v1/places` and `/v1/nearby` APIs support an optional `sector` filter. Without it searches include every imported sector. The nearby search also accepts an exact provider `kind`. The [reader](../crumbs/place_import.py) selects specific destination categories from broader provider taxonomies.

| Sector | Examples | Use |
| --- | --- | --- |
| `food` | Restaurants, cafes | GPS and sign candidates |
| `lodging` | Hotels, hostels | Overnight suggestions and sign candidates |
| `transport` | Railway and bus stations, airport terminals | Directory and check-in links |
| `attraction` | Parks, museums, monuments | Directory and check-in links |
| `shop` | Bookstores, groceries, department stores | Directory and check-in links |

All sectors are searchable and eligible for [venue links](foursquare.md#link-venues-across-sources). A station or shop beside a cafe cannot enter its food ranking through proximity or a fuzzy sign match. The opt-in online Overpass fetcher still requests food only.

- [OpenStreetMap](https://www.openstreetmap.org/copyright) regional .osm or .osm.pbf files can come from [Geofabrik](https://download.geofabrik.de/). Credit © OpenStreetMap contributors, ODbL 1.0. Crumbs uses named nodes and ways. Way locations use the center of the bounding box. Relations and incomplete ways are omitted.
- [Overture Maps Foundation, Places](https://docs.overturemaps.org/guides/places/) uses GeoParquet points and the current taxonomy. Keep the [provider attributions and licenses](https://docs.overturemaps.org/attribution/) with the extract. The November 2026 Places release includes CDLA-Permissive-2.0, Apache-2.0 and CC0-1.0 sources. Crumbs stores the sources for each imported place. A current listing does not establish that a business operated on a past date.

Regional files may cover only part of a grid cell. By default the importer leaves online lookup coverage unknown. If you have verified full coverage, pass `--covered-cells data/places/cells.csv` with the files. The CSV header is `i,j` and each row is the integer pair `floor(latitude / 0.01), floor(longitude / 0.01)` for a fully covered cell, including empty cells. This tells the optional Overpass fetcher to skip these areas. Keep the manifest private. Check remaining coverage with `crumbs places-fetch --dry-run`.
