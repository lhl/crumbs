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

When a file displaces an earlier listing for the same provider ID, Crumbs retains the earlier fields with their batch ID. This also preserves a preceding Overpass listing. Later Overpass fetches leave the offline listing's aliases intact. For archives created before schema version 42, replaying an older file can fill in missing prior fields without changing the newer listing. The original file must match the saved hash.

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

Each declared cell records all distinct input batches in the import command, including files with no matching places. Supply the complete file set when reapplying a manifest. Replaying only one file with the manifest would attribute the full coverage claim to that file.

## Prepare a local Overture extract

When an Overture Places release is too large to keep, Crumbs can select points from one or more local files before importing. Run photo grouping first. Choose a separate, initially empty directory for each release.

```sh
crumbs slice-places data/places/selected data/places/download/part-*.parquet
crumbs import-places data/places/selected/part-*.parquet
crumbs run --no-inference
```

The first command reads the exact WKB point in each row. A rounded bounding box can put a point on the wrong side of a grid line. The selection includes cells intersecting a 510 m search box around each located photo and stop. Check-ins and suggested venues have no effect. The output retains the IDs, geometry, names, category, taxonomy and provider credits used by the importer. Keep the release and attribution information with the files.

To work one file at a time, repeat `slice-places` with the same destination and another local file. Output names include the input SHA-256 hash. The command checks for a changed cell selection and refuses to replace different output. It writes only to the private output folder and leaves the place registry unchanged.

`crumbs-cells.csv` records the requested area, including empty cells. It can reveal personal travel history. It does **not** establish that the input files covered every cell. Only after checking that the whole release or another complete source for those cells was processed, run the following to mark them covered.

```sh
crumbs import-places data/places/selected/part-*.parquet \
  --covered-cells data/places/selected/crumbs-cells.csv
crumbs places-fetch --dry-run
```

## Measure directory coverage at photo stops

Run `crumbs evaluate-directory` after an offline rebuild. It compares the [check-in references](foursquare.md#compare-place-guesses) with local listings within 150 m of each photo stop. The check-in supplies the comparison name and coordinates only after the lookup. The report contains counts and leaves place rankings unchanged.

Each group uses every eligible reference as its denominator. `food_photo` requires at least one photo classified as food. `no_food_photo` includes unclassified stops. These groups describe the photos. Even a food photo can be taken in a shop or hotel.

| Count | Meaning |
| --- | --- |
| `existing_strict` | A current GPS or sign candidate has an exact normalized primary or alternate name match within 100 m of the reference venue. |
| `available`, `several` | At least one, or at least two, listings under the sector filter. |
| `nearest`, `first_page` | A strict match is first, or among the closest ten, ordered by stop distance then listing ID. |
| `strict`, `multiple_strict` | At least one, or at least two, strict matches in the search. |
| `additional` | A strict match in this search at a stop that lacked one among its current candidates. |
| `shared_id`, `strict_with_shared_id` | Any result shares the reference venue ID in whole-feature attribution. The second count also requires a strict match somewhere in that result set. |

Of 962 local reference stops, 170 had a strict match in the existing candidates. An all-sector lookup found 276, including 106 additional matches. The nearest listing agreed at 110 stops. There were 65 sets with a shared ID, including 33 with a strict match. Of the 400 stops without a food classification, 57 had a strict non-food match and 38 agreed with the nearest non-food listing. Provider overlap, density, outdated listings and ambiguous check-ins limit what these comparisons establish.

## Withdraw a file

Find the batch with `crumbs imports places` and preview it with `crumbs remove-import ID`. See [removing an import](pipeline.md#remove-an-import) for the confirmation step.

- `listings_removed` counts records that would disappear. These IDs stay retired. `listings_restored` counts those that revert to a previous file or cached Overpass record under their existing IDs. Removing a superseded file leaves newer listings in place.
- An owner answer linked to an affected listing blocks withdrawal. If `missing_fields_batches` lists earlier imports, replay the corresponding original files without a coverage manifest to recover their fields, then preview again. A legacy archive may lack an earlier online record if its fields were already overwritten.
- `coverage_cells_invalidated` includes every cell whose coverage claim needs this file. `legacy_coverage` counts the subset whose manifest predates file tracking, so Crumbs invalidates those claims for that provider too. Other providers keep their coverage. Only mark a cell covered again after verifying the complete set of inputs.
