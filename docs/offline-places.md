# Offline place registry

Install the optional readers and put the extracts under ignored local storage. SQLite needs R*Tree support.

```sh
pip install -e '.[places]'
crumbs import-places data/places/region.osm.pbf
crumbs import-places data/places/region.parquet
crumbs candidates
crumbs reconcile
```

The importer accepts one provider per call. It reads local files only. It keeps provider IDs, alternate names, food and lodging sectors, import hashes and source attribution. Import different snapshots in chronological order. Precedence follows the order in which Crumbs first saw each distinct file, newest import first. Replaying a known file can add newly supported features and credits while preserving newer records and stable IDs. Missing features in a new extract are not deleted. A location alone never confirms a visit.

- [OpenStreetMap](https://www.openstreetmap.org/copyright) regional .osm or .osm.pbf files can come from [Geofabrik](https://download.geofabrik.de/). Credit © OpenStreetMap contributors, ODbL 1.0. Crumbs uses named food amenities and common lodging types on nodes and ways. Way locations use the center of the bounding box. Relations and incomplete ways are omitted.
- [Overture Maps Foundation, Places](https://docs.overturemaps.org/guides/places/) uses GeoParquet points and the current taxonomy. Keep the [provider attributions and licenses](https://docs.overturemaps.org/attribution/) with the extract. The November 2026 Places release includes CDLA-Permissive-2.0, Apache-2.0 and CC0-1.0 sources. Crumbs stores the sources for each imported place. A current listing does not establish that a business operated on a past date.

Regional files may cover only part of a grid cell. By default the importer leaves online lookup coverage unknown. If you have verified full coverage, pass `--covered-cells data/places/cells.csv` with the files. The CSV header is `i,j` and each row is the integer pair `floor(latitude / 0.01), floor(longitude / 0.01)` for a fully covered cell, including empty cells. This tells the optional Overpass fetcher to skip these areas. Keep the manifest private. Check remaining coverage with `crumbs places-fetch --dry-run`.
