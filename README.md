# Crumbs

Crumbs turns your photos, check-ins and location history into a searchable record of trips, stops and meals. Open an answer to see the photos, text and location evidence behind it.

I built Crumbs because searching a large photo library rarely helped me recommend a restaurant to a friend or remember what I ordered last time. I wanted to answer those questions on my own hardware, with control over which data leaves it. The default model setup is local. Hosted models, including [Shisa](docs/model-endpoints.md), are optional.

The original [Meta Global AI Developer Hackathon](HACKATHON.md) build is tagged `hackathon-submission`. This page describes the current checkout, including work since the event. The [submission demo](demo/DEMO.md) describes the original build.

## What you can ask

> "What was the name of the eel place I had lunch at, the day I went to that garden in Kyoto?"

The Ask agent can find the garden in visible text, follow the day's timeline to lunch, and read a sign or chopstick sleeve in the meal photos. It can cite visits and photos returned by its tools. Finding an eel dish alone cannot establish a restaurant's name.

For simpler questions like "where did I have soup dumplings in Taipei?", the built-in search works on stored evidence without a running model. Missing evidence can leave a place or date unknown.

## Explore and correct your history

- **Map and gallery** show geotagged photos, clusters, trip trails and a heatmap. Open a photo to see its stop, inspect evidence or find visually similar images using stored DINOv3 embeddings.
- **History** groups photos into stops, days and trips. Search all photos by date, labels, text and optional [captions](docs/model-endpoints.md#describe-selected-photos). Browse the [calendar](docs/history.md#source-dates), check-ins and [video keyframes](docs/pipeline.md#import-video-keyframes), including dates without a photo visit.
- **Related dishes & captions** uses an [optional local text index](docs/model-endpoints.md#index-dish-readings-and-captions) to explore similar phrases across languages. Check each suggestion against its photo and the menu, receipt or visual evidence.
- **Check-ins** groups [possible stops without a photo match](docs/foursquare.md#check-in-stops-without-a-photo-match). Find check-ins near a GPS dwell, compare repeated visits by venue or [save a shortlist](docs/history.md#saved-and-liked-venues).
- The **Trips** view shows approximate legs, overnight evidence and overlapping plans. Review home periods, [name, split or join trips](docs/history.md#trip-names) and confirm or dismiss individual stays. Scheduled travel and [document readings](docs/model-endpoints.md#read-selected-documents) remain separate from observed travel.
- **Status** shows source coverage, model settings and [import batches](docs/pipeline.md#inspect-import-batches). [Preview a file](docs/pipeline.md#preview-a-structured-file), sync Foursquare or refresh derived history locally. [Preview and remove one batch](docs/pipeline.md#remove-an-import) from the owner app or CLI.
- **Review places** presents ranked questions, supporting photos and nearby listings. Confirm a listing, reject the proposed match or supply a name. [Reopen an answer](docs/history.md#revise-an-answer-or-a-skip) or start a review from a stop in History. Answers stay linked to the photos across regrouping. Photo labels for model evaluation are separate.

The local SQLite store keeps observed records, model output, map lookups, inferred links and owner corrections distinct. Camera offsets and GPS-derived time estimates support UTC comparisons. Crumbs infers home periods from overnight locations, groups away days into trips and uses offline geographic names. A nearby hotel or a single check-in can suggest a stay. It cannot establish one.

## Run it

Use Python 3.11+, ExifTool and ImageMagick in an editable checkout. The web app also needs Node.js and npm. See [development setup](docs/development.md) for a locked environment and the full test suite.

```sh
pip install -e '.[places,shisa]'
crumbs init-db
crumbs run ~/Pictures/export --no-inference
crumbs status
```

This creates or migrates the ignored store under `data/crumbs/`, imports still photos, builds analysis images and groups the available evidence. Use [`crumbs verify-photos`](docs/pipeline.md#verify-the-photo-archive) to check copies and available originals offline. Add any relevant sources before running again. You can [preview a structured export](docs/pipeline.md#preview-a-structured-file) with `crumbs import-file SOURCE PATH`.

```sh
crumbs sources
crumbs import-locations exports/wanderings.json
crumbs import-timeline exports/timeline.json
crumbs import-videos exports/clips  # optional, requires FFmpeg
crumbs import-places data/places/region.osm.pbf
crumbs import-places data/places/region.parquet
crumbs import-tripit exports/travel.ics
crumbs import-calendar exports/calendar.ics
crumbs import-flighty exports/flights.csv
crumbs sync-foursquare
crumbs run --no-inference
```

Each source is optional. [Foursquare setup](docs/foursquare.md) covers importing an existing user token into the ignored `.env` and syncing independently of a legacy service. The first sync reads available history. Later syncs are incremental. You can also [compare and backfill a Swarm download](docs/foursquare.md#compare-a-personal-swarm-download) offline. [Google Timeline](docs/pipeline.md#google-timeline-visits) imports visit estimates into Calendar. [Offline places](docs/offline-places.md) covers OSM and Overture formats, licenses and coverage.

For local inference, [start Muse Glimmer](docs/model-endpoints.md#run-glimmer-locally) at `GLIMMER_URL` (default `http://127.0.0.1:18080`). For [DINOv3 embeddings](docs/pipeline.md#embed-photos-locally), install the `models` extra and set `DINOV3_MODEL` to a local checkpoint directory.

```sh
crumbs run
crumbs ask "where did I have soup dumplings in Taipei?"
crumbs ask --agent "what did I eat in Kyoto?"
crumbs serve
```

In a second terminal, follow the [web app guide](web/README.md). `crumbs status` shows coverage and pending work. `crumbs runs` lists recent runs. `crumbs run` fills missing model reads and refreshes stale stages. `--no-inference` leaves model work pending. An older store can recover recorded camera offsets with `crumbs backfill-time` when originals are available.

### Try Shisa

Start with [a generated archive](docs/development.md#build-a-synthetic-archive) to exercise sync history, travel plans, overnight evidence and the model pipeline without personal inputs.

With `SHISA_API_KEY` in the environment, `crumbs-shisa check-models` exercises decision, vision and Ask roles with **synthetic** inputs. It makes hosted requests. `crumbs-shisa` enables the Shisa profile and remote access for that command. It defaults to `data/crumbs-shisa/` unless you explicitly set a data directory or database. Verify the selected store with `crumbs-shisa status` before sending photos. See [model configuration](docs/model-endpoints.md) for the equivalent exports, role overrides and scoring.

## Models and measurements

| Model | Role | Parameters | Size (GB) | Precision | License |
|---|---|---|---|---|---|
| **Muse Glimmer 30B** | Classifies photos, reads menus & signs, plans Ask lookups | 30B | 18.2 with vision projector | Q4_K_M GGUF (llama.cpp) | Apache 2.0 |
| **DINOv3 ViT-L/16** | Photo embeddings: near-duplicates, similarity | 303M | 1.21 | FP32 | DINOv3 License |
| SAM 3.1 *(tested)* | Masks for signs, menus, receipts, dishes | 848M | 1.68 | BF16 | SAM License |
| PE-Core L14 / G14 *(tested)* | Zero-shot photo labels | 0.32B / 1.88B vision | 2.6 / 9.1 | FP32 | Apache 2.0 |

In the local archive, 53,652 photos have classifications and embeddings. The 17,736 active readings include four [individually selected photos](docs/pipeline.md#read-selected-photos). All passed [format checks](docs/pipeline.md#check-stored-photo-readings), though 7,941 contain clues alongside an explicit model abstention. Crumbs groups 51,518 photos into 6,638 stops and identifies 48 trips. Another 30 photos with local times lack reliable [UTC offsets](docs/pipeline.md#camera-clocks-and-gps) and remain in Calendar.

Across 11,315 imported check-ins, 962 stops link to a single compatible venue under the [time and distance rules](docs/foursquare.md#compare-place-guesses). These are inferred matches. Among 562 food stops with a reference, the top-ranked guess agrees with the check-in name and location for 92. The [benchmark](docs/foursquare.md#compare-place-guesses) breaks out shared Foursquare data in the directory.

Earlier benchmarks used AMD Strix Halo (128 GB unified memory) and a 4× RTX PRO 6000 box for burst runs.

- **Food routing** on 440 labeled photos with 61 individually verified food positives gave F1 of 0.976 for Glimmer Q4_K_M on Strix Halo and 0.898 for saved Shisa DE 2.1 API predictions. Many negative labels came from model suggestions. The comparison is provisional.
- Classifying all 9,669 photos of the hackathon corpus took about 12 minutes on the PRO 6000 box. The [Strix Halo benchmark](MODELS.md) averaged 19.4 s per photo on 440 photos with the additional DFlash draft model (19.8 GB total).
- DINOv3 took about 50 ms per photo.
- As a decision model using [AnyJev](https://github.com/nokia-applied-research/AnyJev) restricted reads with no training, Glimmer scored 76.6% on JevBench and 32.60 on the Decision Index 0.3 skill index. These were experimental runs.

Full numbers, engines and caveats are in [MODELS.md](MODELS.md).

## Privacy

- Photos, metadata, location history and the SQLite store stay on your machine by default. File preview and save in Status each send the full export to the configured Crumbs API. Check the destination before previewing. A remote inference endpoint can receive image pixels, questions, text and evidence. Crumbs strips image metadata for remote calls. People, signs and addresses can still be visible.
- `sync-foursquare` and **Sync Foursquare** in Status contact Foursquare with the owner's token. `places-fetch` sends uncached search areas to Overpass. Local place imports and reconstruction work offline. Map setup downloads tiles and fonts. Selecting a hosted basemap reveals the area viewed.
- New store directories and database files are created with owner-only permissions on POSIX. Existing permissions are left unchanged. The API binds to loopback by default. Keep remote access on a trusted private network. An optional [read-only agent token](docs/muse/SETUP.md) permits private evidence, approximate locations and stripped previews. Owner history, exact map data, labels and corrections require owner access.
- Keep real inputs and exports in ignored storage. Use [Status → Storage and backups or `crumbs backup`](docs/pipeline.md#back-up-the-archive) for a checked private database snapshot. Protect backups, terminal output and browser access. Never publish your store or a build containing personal data.

## Docs

| Guide | Contents |
|---|---|
| [Processing](docs/pipeline.md) · [Development](docs/development.md) | Incremental runs, dependencies and tests |
| [Foursquare](docs/foursquare.md) · [Itineraries](docs/itineraries.md) · [Booking mail](docs/msgvault.md) · [Places](docs/offline-places.md) | Source setup, provenance, limitations and evaluation |
| [Web app](web/README.md) · [History](docs/history.md) · [Muse](docs/muse/SETUP.md) | Exploring evidence and connecting an agent |
| [Endpoints](docs/model-endpoints.md) · [Saved SAM regions](docs/regions.md) · [Model measurements](MODELS.md) | Local and hosted roles, scoring, engines and benchmarks |
| [Audit and roadmap](docs/AUDIT.md) · [Worklog](worklog/) | Current priorities and validated changes |
| [Hackathon](HACKATHON.md) · [Plan](PLAN.md) · [Checklist](IMPLEMENTATION.md) · [Research](DISCOVERY.md) | Event guide and original design records |

## How it was built

The submission covers the building period of Oct 27 – Nov 4, 2026. The worklog and audit track later commits separately.

Most of the implementation was done with Meta's **Muse Wonder Full (max)** until its credits ran out. Additional implementation models were **Claude Opus 5.5**, plus **GPT-6.1 Sol** and **DeepSeek V4.1 Flash 1017** running in our [Jouzu](https://jouzu.dev) coding harness.
