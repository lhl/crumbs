# Crumbs — Post-Hackathon Audit

Audit date: 2026-11-06. Baseline: tag `hackathon-submission` (commit `b00f953`). Work branch: `20261106-post-hack-refactor`.

This document covers what was built during the hackathon, how well it works, which shortcuts and bugs we need to fix, and what comes next: better categorization and embeddings, hotels/stays, trips, and new sources (Foursquare/Swarm, TripIt, Flighty, Airbnb, Booking.com, email via msgvault, calendars). It is a planning document, not a claim about what is built. README.md remains the product page.

Measured figures come from the local database (`crumbs stats` plus direct SQL against the ignored `data/crumbs/crumbs.db`) and from the test run on 2026-11-06. Anything that names a file format, field, or API for a source we have not imported yet is **unverified** until we inspect a real export (AGENTS.md "Handling Blockers").

---

## 1. Snapshot

### What exists

| Layer | Modules | State |
|---|---|---|
| Photo import | `importer.py`, `exif.py` | Works: recursive scan, sha256 dedupe, exiftool batch EXIF, 1024 px analysis JPEGs via ImageMagick (HEIC first frame). Stills only (`.heic/.jpg/.jpeg/.png`). |
| Location history | `locations.py` | Wanderings GeoJSON only. Raw points stored `observed`, deduped on `(ts, lat, lon)`. Dwell stays (150 m / 20 min greedy). Track-matched camera UTC offset per photo (`tz`). Visit↔stay correlation. |
| Grouping | `group.py` | `group-v1`: 6 h time gap or 50 km GPS jump starts a new visit; a 4-day gap starts a new trip. Camera-local time. |
| Classification | `classify.py` | Glimmer triage: 5 categories + 12 evidence types + confidence. Covers the first two imports (9,669 photos), plus PE-Core and Glimmer-DE comparator runs. |
| Extraction | `extract.py` | Selective Glimmer pass: visible text, dish candidates (seen/menu/receipt), place-name candidates. Sign-text names are fuzzy-matched to registry places within 500 m. |
| Places | `places.py` | OSM Overpass lookup around food visits (network, dev-only path), cached in SQLite. Name search and nearby search are linear scans. |
| Reconcile + review | `reconcile.py`, `review.py` | Hand-weighted evidence score → strong / weak / unknown, plus one review question per weak food visit. User answers are stored as separate `created_by='user'` rows. |
| Ask | `ask.py`, `moments.py`, `agent.py`, `skills/recall.md` | Deterministic intent parser (fallback) and a Glimmer tool-calling agent with 8 tools. Citations limited to tool results. Re-reads photos at full resolution to check names. |
| API | `api.py` | stdlib `http.server`, read endpoints + review answers + current location. Token required off loopback; read-only agent token with redaction tiers. OpenAPI and skill doc for Muse. |
| UI | `spike/map-globe/` | Vite + MapLibre globe/map PWA, local PMTiles, photo heatmap, Ask panel, review answering. Still lives under `spike/`. |
| Labeling + scoring | `label_server.py`, `score.py` | Phone-friendly labeler. Scores model output against owner labels. |
| Demo tooling | `demo.py`, `demo/tools/*` | Manifest/verdict builder and video assembly scripts (slides, globe capture, intro, overlay). |
| Tests | `tests/` (5 files) | 39 tests pass (`python3 -m pytest -q tests`, 3.5 s). They cover agent, API, ask/review, demo, and model-pipeline parsing. |

### Local data state (counts only)

| Table | Rows | Note |
|---|---:|---|
| `media_items` | 14,847 | Three photo imports. The **third import (6,010 photos, 2026-11-05) has no embeddings, classifications, or visits yet.** |
| `classifications` | 29,708 | Glimmer FP8 (9,669), Glimmer-DE raw read (9,669), PE-Core L14 (9,665), Glimmer Q4 sample (440), plus a partial FP8 run (265). |
| `extractions` | 3,649 | Covers 3,275 distinct photos. |
| `visits` / `trips` | 590 / 20 | All `group-v1`. 6,572 photos are in no visit (the third import, plus untimed photos). |
| `places` | 1,619 | All `osm-overpass`. |
| `visit_place_candidates` | 6,502 | **Only 8 have `signage-text` evidence.** The rest are GPS proximity. |
| `visit_resolutions` | 590 | 8 strong, 80 weak, 502 unknown. 0 user answers. |
| `review_questions` | 335 | All open. |
| `location_records` / `stays` | 25,165 / 554 | 59 visit↔stay links. |
| `labels` | 590 | Owner labels from the labeler. |
| `embeddings` | 9,669 | DINOv3 only. |

**Main finding:** the reconstruction layer barely resolves places. 8 of 590 visits (1.4%) reach `candidate-strong`, and every one of those depends on a sign-text match. Most of the demo's value comes from the Ask agent reading extracted text and photos directly, not from resolved places. Better place resolution (more sources, better matching, real check-ins) gives the most room for improvement.

---

## 2. Correctness bugs

Ordered by severity. Each item lists the file, the defect, and the fix.

### P0: data loss or provenance violations

1. **Re-running `group` deletes user answers.** `group.py:66-69` deletes every `visit_resolutions` and `review_questions` row for `group-v1` visits, with no `created_by` filter. That includes `created_by='user'` confirmations and answered questions. There are none yet (0 user rows), so nothing has been lost, but the first re-group after real review use would wipe them. This breaks the non-negotiable rule that derived data never overwrites confirmations.
   *Fix:* user corrections must survive regrouping. Store them against stable keys (media ids, place ids), not `visit_id`. Visits are regenerated, so a user answer should attach to *the photos it was about* and be re-projected onto whichever visit contains those photos after regrouping. Short-term guard: refuse to regroup while user rows exist, unless `--force`.

2. **Timezone handling in `reconcile._track_near_visit` corrupts offset-aware timestamps.** It parses `started_at`, subtracts the estimated offset, then calls `.replace(tzinfo=timezone.utc)`. For an aware timestamp (e.g. `+09:00`) that silently shifts the instant by the offset. Only 1 stored timestamp is aware today, but any newer iPhone export with `OffsetTimeOriginal` would trigger it. `correlate()` handles this correctly; reconcile does not.
   *Fix:* one shared `to_utc(captured_at, tz_estimate)` helper used by group, correlate, reconcile, moments, and ask, with tests on aware, naive, and DST-boundary cases.

3. **"Latest classification" ignores which model wrote it.** `ask.py:133`, `api.py:268/325`, `export_spike.py`, `label_server.py`, `score.py`, and `demo.py` pick `MAX(id)` across *all* models. `places.food_visits`, `reconcile` (food count), and `api.py:368` match `category='food'` from *any* model, PE-Core included. On the verified food slice PE-Core scored precision 0.735 and F1 ≈ 0.53, against Glimmer's 0.976. Today the latest row per photo happens to be Glimmer, but the next comparator run would silently change categories everywhere.
   *Fix:* a `classification_current` view (or config) naming the production model and checkpoint. Every reader uses it, and comparator runs never affect product output.

### P1: wrong or misleading behavior

4. **The classifier samples at temperature 0.8** (`config.glimmer_body`, shared by classify; extract overrides it to 0.2). A classifier should be deterministic (temperature 0, or the DE-style restricted readout) so re-runs reproduce and agreement numbers mean something.
5. **"Visits" are really day segments.** With a 6 h gap, a whole day of sightseeing and three meals becomes one visit (median visit ≈ 15 photos). `moments.py` (20 min gap) was added to work around this for Ask, but reconcile, places, and review still work at the day level. That is one reason place resolution is weak: a single "visit" center averages several venues. *Fix:* see §5.1 (two-level grouping).
6. **Trips are time gaps, not travel.** A 4-day photo gap ends a trip, and nothing knows where home is, so 20 "trips" mix everyday life with travel. Trip names are always NULL. *Fix:* see §5.3.
7. **Whole-hour timezone offsets only** (`estimate_timezones` searches −12…+14 in whole hours). Places such as India (+5:30) and Nepal (+5:45) are misfit. The tz estimate is also per-photo and never smoothed per trip, so one noisy photo gets its own offset.
8. **Review questions are created only for food visits**, and each visit gets at most one, worded around the top GPS candidate. 502 unknown visits produce no follow-up. No question asks for the visit split, the trip, or a hotel.
9. **The city lookup is a hard-coded list of 7 cities** (`ask.AREAS`: Kyoto, Arashiyama, Tokyo, Taipei, Seattle, Sapporo, Okinawa). The agent's tool spec tells the model it can only resolve these. Any other city fails. GeoNames data is already used offline by the labeler. *Fix:* a GeoNames-backed gazetteer (cities, admin areas, countries), shared by Ask, trip naming, and the UI.
10. **Signage matching is the only path to a strong place, and it hits 8 times.** `SequenceMatcher` over Latin-normalized names misses CJK/romaji pairs, chain branches, and receipts that print legal company names. *Fix:* transliteration-aware matching (kana↔romaji, simplified↔traditional), token-set similarity, OSM `name:*` / `alt_name` tags, plus Foursquare venue names once check-ins are imported (§4.1).
11. **The API server is single-threaded** (`HTTPServer`, not `ThreadingHTTPServer`). One agent Ask call (tens of seconds) blocks every other request, including photo previews for the same answer.
12. **Current location is an in-memory global** (`api.CURRENT`). It is lost on restart and shared by every client.

### P2: hygiene and performance

13. `embed.similarity_report` runs a Python double loop over n²/2 pairs (≈46M at 9,669 photos). Use a numpy upper-triangle mask, or an ANN index.
14. `embed.py` hard-codes `"cuda"` and its `MODEL_LABEL` constant must be kept in sync with `DINOV3_MODEL` by hand. Derive the label from the checkpoint config.
15. `places.nearby` scans all places for every call. Add a bounding-box pre-filter or the SQLite R*Tree module.
16. The schema has no version or migrations (`CREATE TABLE IF NOT EXISTS` only). Any column change (needed for §5) requires a migration story first.
17. `source_imports.kind` and `location_records.source` comments promise `foursquare | google`. The schema cannot represent a check-in: there is no venue id, venue name, or event type, and lat/lon are NOT NULL.
18. `captured_at_source` is documented as `exif | filename | file_mtime`, but only `exif` and `none` are implemented. Untimed photos (≈760) are dropped from grouping instead of falling back.
19. The importer skips videos, Live Photo pairs, `.webp`, `.dng`, and screenshots by type. Screenshots (boarding passes, booking confirmations, maps) are high-value travel evidence (§3.2).
20. Packaging: `pyproject.toml` declares no runtime deps, but `similar` needs numpy, and `[models]` lacks numpy. There is no `testpaths`, so a bare `pytest` also collects tests under the ignored `data/` tree (21 unrelated failures). The checked-out `.venv` points at the repo's old path and is broken.
21. CLI dispatch is one long `if/elif` chain in `cli.py`. A subcommand table would make the growing stage list (more importers) manageable.
22. No tests for `group`, `locations` (stays, tz, correlate), `reconcile`, `places`, or `importer`. These are the core reconstruction stages, and this audit's P0 bugs are all there.

### Stubs, temporary paths, and hard-codes

| Item | Where | Status |
|---|---|---|
| Overpass network lookup | `places.py` | Self-described dev path. The planned product path, POIs from local PMTiles/OSM extracts, is not built. README discloses it. |
| Hard-coded city list | `ask.AREAS`, agent tool spec | Temporary (see #9). |
| Stopword/intent parser | `ask.py` | Deterministic fallback for the agent. Keep it as the no-model path, but stop growing it. |
| PWA under `spike/` | `spike/map-globe/` | It is the product UI now. Move it to `web/` or `app/` and drop the spike README framing. |
| Synthetic generator in the PWA | `spike/map-globe/src/data.js` | Used when the real export is absent. Good for public demo/testing, but make it explicit fixture data. |
| `export-spike` | `export_spike.py` | Static GeoJSON dump for the PWA, superseded by the API. Fold it into API-backed loading. |
| Sample-only Glimmer Q4 rows and the partial FP8 run (265) | DB | Comparator residue. Covered by fix #3. |
| SAM 3.1 outputs | dev box files, not in DB | Measured but not integrated (§3.1). |
| PE-Core vectors | not stored | Only PE labels were kept. Text-aligned search needs the vectors (§3.3). |
| Glimmer-DE readout | `classifications` rows | No-training probe results. Not used by the pipeline. |

### Docs drift

- `IMPLEMENTATION.md` checkboxes are almost all unchecked, though many items are built (IMP-01, IMP-02 for Wanderings, IMP-03 v1, EMB-01, REC-01/02/07, AGT-01/02/04, API-01/02/05/08/09, PWA-05/06/09/10). Inline notes carry the real status. Either reconcile the checkboxes or retire the file in favor of a post-hack roadmap (§6).
- `PLAN.md` and `BRAINSTORMING.md` still read as hackathon-period planning documents. `BRAINSTORMING.md` should become the post-hack direction once §6 is agreed.
- The README says 9,669 photos. The DB now holds 14,847, and 6,010 of them are unprocessed. That is correct for the submission, but README must not claim the newer import until it has been processed.

---

## 3. Models: SAM 3.1, categorization, embeddings

### 3.1 SAM 3.1: what we know and what to do

**Measured:** bf16, about 1.7 GB of weights. On Strix Halo it takes ≈0.5 s per text prompt (2.83 s/photo for 5 prompts). On the dev box, 3 servers handle ≈12.6 photos/s at 640 px. It covered the full corpus (9,672 output rows) with the prompts sign / menu / receipt / dish / storefront. One sign mask was visually confirmed.

**Not measured:** whether SAM crops improve Glimmer extraction (EXT-04 was never run). The masks are not in the DB and no stage reads them.

Where SAM can earn its place, in priority order:

1. **Crop-and-zoom for text.** Signs, menus, receipts, and chopstick sleeves are small in a 1024 px analysis image. The agent already re-reads at full resolution (`look_at_photos`), which shows resolution matters. A SAM crop taken from the *original* resolution and sent to Glimmer is the targeted version of that. This is the EXT-04 experiment: on the food/evidence photos with owner labels, compare extraction text recall and place-name matches for whole-image vs SAM crop. Adopt it only if it wins.
2. **Routing.** "Does this photo contain a sign/menu/receipt mask above threshold" is a cheap (≈0.5 s/prompt) router for the expensive extraction pass. Today routing depends on Glimmer evidence types, which miss text photos (MODELS.md notes this). Measure: extraction recall at fixed extraction budget.
3. **Dish crops for embeddings.** Embedding a dish crop instead of a whole table makes same-dish matching ("I've had this before") much cleaner (§3.3).
4. **Privacy redaction for sharing.** SAM can mask faces, people, and license plates for share cards and the public demo subset. This supports the public-repo/demo rules directly.
5. **Lodging evidence.** Prompts such as "hotel room", "bed", "key card", "lobby sign" can tag lodging photos for §5.2.

*Schema:* a `regions` table (media_id, model, prompt, score, bbox, mask RLE or path in data dir, created_by). Store boxes always. Store masks only where a downstream stage uses them.

### 3.2 Categorization: what to add

The current triage read is deliberately small: 5 categories (sightseeing / trip / personal / food / unknown), 12 evidence types, and a confidence value. That was right for the hackathon budget. Its limits:

- **No caption.** A photo with no extracted text has no searchable words at all. A one-sentence factual description per photo (what is visible, not where) makes non-text photos findable ("the photo of the bamboo forest", "the ramen with the egg") and gives text embeddings something to embed. It costs one more short generation per photo, which can share the triage call (same image prefill).
- **`trip` vs `sightseeing` is fuzzy** and overlaps with what the grouping layer should decide. Category should describe *the photo* (food, place/scenery, people, document/screenshot, transport, lodging, other), and trip membership should come from reconstruction.
- **Proposed v3 per-photo read** (multi-label, each field abstainable):
  - `subject`: food · drink · scenery/landmark · street/storefront · interior · lodging · transport (plane/train/station/airport/car) · people · document/screenshot · other
  - `food_detail` when food: dish names, cuisine, course/meal cue, setting (restaurant / street stall / home / convenience store / market), packaged vs plated
  - `text_present` + `text_kind` (sign, menu, receipt, ticket, boarding pass, booking confirmation, map, label). This drives extraction routing, combined with SAM (§3.1.2).
  - `lodging_detail`: room / lobby / exterior / view / amenity
  - `transport_detail`: mode, plus any visible flight or train number, which links to Flighty/TripIt (§4)
  - `privacy`: people_visible, faces, plates, screen-with-personal-info. This gates sharing and demo use.
  - `caption`: one factual sentence
- **Screenshots and documents are their own pipeline.** Boarding passes, hotel confirmations, map screenshots, and receipts carry exact names, dates, and confirmation codes. Route them to a structured extraction schema per document type, and treat the result as `observed`-grade text evidence, not inference about the scene.
- **Meal inference** (breakfast/lunch/dinner/snack/drinks) can be derived from local time (after the tz fix) plus content, with no new model.
- **Determinism and calibration:** run the triage at temperature 0. Consider the Glimmer-DE restricted readout for closed-set fields, where its calibrated distribution gives real confidence values to threshold on (REC-06). The no-training probe showed this works mechanically. The open cost is re-paying image prefill per question, which a prefix-cached server (vLLM) removes.
- **Measure against labels before switching.** 590 owner labels exist, but only the 61 food photos are a strict ground truth. Extend the labeler to a stratified sample of each new field before claiming accuracy.

### 3.3 Embeddings

Current state: DINOv3 ViT-L/16 vectors for 9,669 photos, stored as BLOBs. **No pipeline stage reads them**; only the `similar` CLI report does. PE-Core ran zero-shot, but its vectors were not kept.

| Need | Model | Use |
|---|---|---|
| Image↔image similarity: bursts, near-duplicates, same storefront, same dish | DINOv3 (have it) | Burst collapse in the UI. Same-place linking across visits ("you've been here before") as grouping and reconcile evidence. Best-photo selection per moment. Dish crops via SAM make dish matching cleaner. |
| Text↔image search ("bamboo forest", "the blue door café") | PE-Core L14 (0.14 s/photo, measured) or Meta CLIP 2 for multilingual queries | A semantic photo search tool for the agent, independent of OCR. Keep the vectors this time. |
| Text↔text over extractions and captions | A small multilingual text embedding model (local) | Semantic search over menus, signs, and captions. Handles "eel" ↔ "unagi" ↔ "鰻" better than substring matching. |
| Vector index | sqlite-vec (named in the INF-02 ADR as the revisit point) | One file, per-model tables, with metadata filters (date, area, category). Replaces BLOB scans. |

Embeddings should be keyed by `(media_id, model, region_id NULL)` so crop embeddings sit beside whole-image ones.

---

## 4. New sources

Common rules for every importer (from BRAINSTORMING and AGENTS):

- **Inspect a real export first** and write an inspection note: fields, timestamps/timezones, IDs, precision, coverage. Everything about formats below is our expectation and is *unverified*.
- **Raw layer first:** keep every source record verbatim (`source_records`: import_id, source, source_record_id, raw_json, content hash), then normalize. Re-import is idempotent on `(source, source_record_id)`.
- **Provenance per kind:** a check-in is the user's own `observed` claim to be at a venue. A booking is `observed` *intent*, and the stay still needs corroboration (a booking can be cancelled or moved). A calendar event is weak intent.
- **Local only:** exports are files the user hands us. Direct account connections or email API scraping come later, if ever, and require consent.
- **Fixtures:** synthetic only, written to match the inspected schema shape, never real records.

### 4.1 Foursquare / Swarm check-ins (highest value, do first)

- **Gives:** venue name, Foursquare venue id, venue category, lat/lon, check-in time with a timezone offset, sometimes a shout/comment and photos. Expected source: the Foursquare/Swarm personal data export, probably JSON.
- **Why first:** it directly addresses the main weakness (§1). A check-in is a named venue at a known instant. Matching check-ins to photo moments by time (±30 min) and distance turns `candidate` into `observed check-in`, the strongest non-user evidence. It also gives **ground truth for evaluating** the GPS/signage reconciler wherever both exist. Check-ins without photos become "dark visits".
- **Also:** the check-in's tz offset is an independent timezone anchor (fixes §2 #7 for those days). Venue categories give hotels, airports, stations, and restaurants directly.
- **Mapping:** `checkins` → events (kind `checkin`). Each venue → a `places` row (`source='foursquare'`, `external_id='fsq:<id>'`), linked to an OSM place via a `place_links` table when name and distance match.

### 4.2 Flighty

- **Gives (expected):** a CSV of flights with airline, flight number, origin/destination airports, scheduled and actual departure/arrival times, maybe seat and aircraft. Verify the timezone semantics of the time columns.
- **Use:** flights are the hardest trip boundaries. "Left home airport → returned to home airport" is a trip. A flight also explains GPS jumps and the camera clock changing offset mid-trip. Airport photos and boarding-pass screenshots link to the flight by number and date.
- **Mapping:** events of kind `flight` (start/end instants and airports as places). Airport coordinates come from an offline airport table (OurAirports is public domain). Check the license before vendoring it, or fetch it into `data/`.

### 4.3 TripIt

- **Gives (expected):** trips with segments for flights, lodging, rail, car, restaurants, and activities, with confirmation numbers and addresses. Export paths to inspect: the iCal feed (VEVENTs per segment, descriptions carrying details) and the account data export. The TripIt API needs OAuth and should be avoided for v1.
- **Use:** pre-assembled trips with lodging. This is the fastest route to hotel stays and trip names for travel that TripIt saw (it auto-imports from booking emails). It overlaps with Flighty, Airbnb, and Booking, so dedupe on confirmation number, then on (kind, date, name).

### 4.4 Airbnb and Booking.com

- **Gives (expected):** reservations with listing/property name, address or approximate location (Airbnb hides exact addresses before booking, so check what the export holds), check-in/out dates, guests, and price. Source: each service's personal-data request (GDPR-style export), format to inspect. Confirmation emails are a second path (§4.5).
- **Use:** lodging stays (§5.2). Booking dates plus the overnight dwell from location history plus room photos give a corroborated stay, which can be named.
- **Privacy:** prices, guest names, and host names are personal data. Keep them in the raw layer, and don't surface them in Ask or agent tiers by default.

### 4.5 Email via msgvault

- msgvault is a local-first email archive: it keeps the mailbox offline in a local database and searches it. Before building on it, confirm its storage format, query interface, and whether it exposes an MCP or CLI we can call. Its local-first design fits our privacy line.
- **Use:** booking confirmations (hotels, flights, trains, restaurant reservations via OpenTable/Tabelog/Resy, tours/tickets) for any provider without a usable export. This backfills years TripIt never saw.
- **Approach:** select candidate messages by sender domain and subject patterns (deterministic). Parse schema.org JSON-LD (`FlightReservation`, `LodgingReservation`, `FoodEstablishmentReservation`) where present, since many confirmation emails embed it. Only fall back to Glimmer text extraction for messages without structured data, with a strict schema and the source message id kept for audit.
- **Scope guard:** only travel/booking messages are imported, never the full mailbox, and the selection rules are logged in the import scope.

### 4.6 Calendars

- **Gives:** ICS exports (Google Calendar, Apple Calendar) with titles, times (with tz), locations, and sometimes flight/hotel events auto-added from email.
- **Use:** weak intent evidence. It helps name trips ("Tokyo offsite") and corroborate dates, and it is often the only record of a restaurant reservation. Never treat it as proof of attendance.
- **Mapping:** events of kind `calendar`, provenance `observed` (intent), linked to bookings by time overlap and text.

### 4.7 Also worth considering

- **Google Takeout (Timeline / Semantic Location History):** BRAINSTORMING already names it. It includes place visits with Google place ids. Inspect which format the user has (Google moved Timeline on-device, so old Takeout and new device exports differ).
- **Apple Photos metadata** (album names, people/places from the Photos library, via osxphotos or an export): free human-made groupings for trips. Inspect it before promising anything.
- **Videos and Live Photos:** the importer currently skips them (§2 #19).

### Suggested source order

1. Foursquare/Swarm (place resolution, evaluation ground truth, tz anchors)
2. Flighty (trip boundaries, cheapest import)
3. TripIt (trips + lodging)
4. Airbnb + Booking.com exports (lodging)
5. msgvault booking emails (backfill)
6. Calendars (naming, weak corroboration)

---

## 5. Reconstruction model: hotels, trips, and events

### 5.1 Data model changes

The current schema is photo-centric (`visits` are photo clusters). Multi-source travel needs one timeline of **events** that every source feeds:

```
source_records   raw verbatim record per source (immutable)
events           kind: photo_moment | checkin | flight | lodging_booking | rail | reservation | calendar | dwell
                 start_utc, end_utc, tz, place_id?, source_record_id?, provenance, created_by
places           + source/external_id per provider; place_links (osm ↔ fsq ↔ google ↔ booking) with match reasons
moments          short photo runs (promote moments.py from query-time to a stored stage)
visits           one venue/stop: moments + check-ins + dwells merged by time and distance
stays            lodging stays (renamed from today's `stays`, which become `dwells`)
trips            away-from-home spans, bounded by flights/rail/lodging, named from geography + sources
corrections      user answers keyed to stable ids (media, place, source record), re-projected after regrouping
```

Required alongside it: schema migrations (§2 #16), a single UTC/tz helper (§2 #2), and the production-classification view (§2 #3).

### 5.2 Hotels and stays

A **lodging stay** is a multi-night span with an overnight base. Evidence, strongest first:

1. A user confirmation.
2. A booking (Airbnb, Booking.com, TripIt lodging segment, or email) with property name and dates.
3. A Foursquare check-in at a hotel-category venue.
4. Overnight dwells (location points between about 00:00 and 06:00 local, several nights at one spot).
5. Lodging photos (room, lobby, exterior, key card, view) and lodging text (hotel name on a key card or amenity).
6. A nearby OSM `tourism=hotel|guest_house|hostel|apartment` place (lookup, candidate only).

The output is a `stays` row with nights, name and source, confidence tier, and linked photos. Answers it enables: "which hotel did we stay at before the ferry?" and "where did we stay in Lisbon?" Lodging also anchors daily routes: days start and end at the stay, which helps place resolution in between.

### 5.3 Trips

- **Home detection:** the most frequent overnight location over a rolling window, allowing moves over years. Store it as derived home periods, keep it private (never exposed via the agent tier), and let the user confirm it.
- **Trip = an away-from-home span** (over 100 km, or a different metro area, or an overnight elsewhere), bounded by flights/rail when known. Short gaps inside a trip don't split it. Local outings stay outside trips but remain visits.
- **Naming:** generated from the gazetteer (e.g. "<City> & <City>, <Mon YYYY>"), overridable by a TripIt trip name, a calendar title, or the user. Provenance is kept per name.
- **Trip view:** days → stays → visits → moments, with flights as connectors. This is the "put together that entire trip" use case from BRAINSTORMING.

### 5.4 Reconcile v2

- Move scoring from day-level visits to moment-level, so venues aren't averaged.
- Add evidence kinds: check-in (+strongest non-user), booking/reservation at that venue and time, DINOv3 same-place match to a previously resolved visit, transliteration-aware sign match.
- Learn or calibrate weights against Foursquare-overlap ground truth instead of hand-set +50/+25/+10.
- Widen review questions beyond food: "was this a hotel stay?", "is this one trip or two?", "is this home?". Rank them by information gain and keep a strict question budget (AGT-06).

---

## 6. Proposed roadmap

### Phase 0: Hardening (before any new feature)

1. Fix P0 #1–#3 with tests (user rows survive regroup; one tz helper; production classification view).
2. `pyproject`: deps, `testpaths = ["tests"]`, recreate `.venv`. Add tests for group/locations/reconcile/places/importer using synthetic fixtures.
3. Schema version table and migrations.
4. `ThreadingHTTPServer`; persist current location.
5. Process the third photo import (embed → classify → group → extract → reconcile) so the DB is whole again.
6. Reconcile `IMPLEMENTATION.md` status, or replace it with this roadmap.

### Phase 1: Better per-photo understanding

1. Triage v3 schema (§3.2) with a caption, at temperature 0. Re-label a stratified sample in the labeler and score it.
2. EXT-04: SAM crop vs whole-image extraction on labeled evidence photos. Adopt it for routing and/or crops only on a measured win. Store regions.
3. Keep PE-Core (or Meta CLIP 2) vectors. Add sqlite-vec. Add `search_photos(text)` and `similar_photos(id)` agent tools. Use DINOv3 for burst collapse and same-place links.
4. Offline gazetteer (GeoNames) replaces `AREAS`. Offline POIs from OSM extracts replace Overpass as the default.

### Phase 2: Multi-source events

1. Raw `source_records` layer + `events` table + `place_links`.
2. Foursquare/Swarm importer → check-in evidence in reconcile + evaluation report (reconciler accuracy where check-ins exist).
3. Flighty importer → flights as events, airport places.

### Phase 3: Stays and trips

1. Moments as a stored stage; visits v2 (moment + check-in + dwell merge).
2. Home detection; trip v2 (away-from-home, flight-bounded, named).
3. Lodging stays from overnight dwells + lodging photos + check-ins. Then TripIt / Airbnb / Booking.com importers add named bookings.
4. Trip view in the PWA (days → stays → visits).

### Phase 4: Backfill and polish

1. msgvault booking-email importer (JSON-LD first, Glimmer fallback).
2. Calendar ICS importer.
3. Background organizer (watch folder → incremental stages), taste profile, contextual surfacing, share cards with SAM-based redaction.
4. Move the PWA out of `spike/`.

---

## 7. Questions for the lead

1. **Foursquare export:** do we have the Swarm data export locally already, and from which years? It decides whether Phase 2 can start right after Phase 0.
2. **Flighty / TripIt / Airbnb / Booking:** which exports have actually been requested or downloaded? Inspection should start with those in hand.
3. **msgvault:** is it already set up with a synced mailbox, and should Crumbs read its database directly or go through its CLI/MCP interface?
4. **Visits vs moments:** OK to redefine "visit" as one venue/stop (moment-level) and drop day-level visits from the product model? This changes the API's `visit_id` semantics.
5. **Overpass:** keep it as an opt-in online lookup, or remove it once offline OSM POIs land?
6. **Hardware:** is the dev 4× PRO 6000 box still available for full-corpus re-runs (triage v3, SAM, PE vectors), or should we plan around Strix Halo throughput?
