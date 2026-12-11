# Crumbs

Crumbs turns the photos and location history you already have into a searchable database of where you went and what you ate. Every model runs on your own hardware.

Crumbs was built to solve a specific problem - with very large photo libraries (thousands, tens of thousands of food photos), the default photo search is basically useless for search and retrieval, eg trying to give a friend a reocmmendation, remembering where you went, or what you ate/ordered last time you were there. At the ame time, I wanted to have advanced AI-driven functionality *without* having to upload all of my photos and location to a third party, hence why Crumbs is backed by local AI for its functionality.

Crumbs was built for the [Meta Global AI Developer Hackathon](HACKATHON.md) (Oct 27 – Nov 4, 2026). It covers food first; hotel stays and trip stories are next.

## What you can ask

> "What was the name of the eel place I had lunch at, the day I went to that garden in Kyoto?"

The Ask agent (Muse Glimmer, running locally) answers in steps:
1. It finds the garden in the text of your photos.
2. It reads that day as a timeline of meals and stops.
3. It picks the lunch with the eel.
4. It takes a closer look at the sign and chopstick sleeve in those photos to read the restaurant's name.

The answer comes back with the photos it used as evidence.

It also answers single-lookup questions such as "where did I have soup dumplings in Taipei?" and "what did I eat in Kyoto?". For "have I been to Paris?", when there's no record, it says so instead of guessing.

## How it works

```
photos ─► import (EXIF, HEIC→JPEG) ─► visits & trips ─┐
location history (GeoJSON) ─► stays ──────────────────┤
                                                       ├─► evidence store (SQLite) ─► Ask agent ─► PWA / API / Muse
Muse Glimmer: classify every photo, read menus/signs ─┤        ▲
DINOv3: embeddings, near-duplicates ──────────────────┤        └─ your answers to review questions
OpenStreetMap places (cached) ─► place candidates ────┘
```

- **Provenance:** records are marked *observed* (EXIF, GPS), *inferred* (a model read it), *lookup* (map data), or *confirmed* (you said so). 
- **Visits, days, and trips:** a visit is one stop (photos within an hour and 300 m). Crumbs works out where home is from where you spend your nights, and a trip is a run of days more than 75 km from home, named offline ("Hakone · Japan"). Photo times are compared in UTC, using the offset the camera recorded or one estimated from GPS.
- **Review questions:** when the evidence is thin, Crumbs asks you ("Was this X?", or "A photo here reads 'X'. Was that the place?"). The open questions are ranked, so the most informative ones come first. Your answer is stored next to the model's guess.
- **Citations:** the Ask agent plans lookups with tool calls and cites the visits and photos the tools returned. Any citation no tool returned is removed.

### Location data

Crumbs reads GPS from each photo's EXIF data. It uses OpenStreetMap for the place registry and for local vector basemaps (PMTiles), and it adds location history from GeoJSON exports (I have years of it from Wanderings). Trip names and the labeling UI reverse-geocode offline with GeoNames data, and GPS-to-timezone lookups use offline boundary data. Each source is recorded as its own import, so check-ins, trip itineraries, or other sources can be added the same way.

## Models

| Model | Role | Parameters | Size (GB) | Precision | License |
|---|---|---|---|---|---|
| **Muse Glimmer 30B** | Classifies photos, reads menus & signs, plans Ask lookups | 30B | 19.8 | Q4_K_M GGUF (llama.cpp) | Apache 2.0 |
| **DINOv3 ViT-L/16** | Photo embeddings: near-duplicates, similarity | 303M | 1.21 | FP32 | DINOv3 License |
| SAM 3.1 *(tested)* | Masks for signs, menus, receipts, dishes | 848M | 1.68 | BF16 | SAM License |
| PE-Core L14 / G14 *(tested)* | Zero-shot photo labels | 0.32B / 1.88B vision | 2.6 / 9.1 | FP32 | Apache 2.0 |

Everything runs on an AMD Strix Halo box (128 GB unified memory); a 4× RTX PRO 6000 box handled burst runs. Results, measured on my photos:

- **Glimmer accuracy:** food F1 of 0.976 on 61 hand-verified food photos (Q4_K_M on Strix Halo).
- **Throughput:** classifying all 9,669 photos of the hackathon corpus took about 12 minutes on the PRO 6000 box. On Strix Halo it runs at 19.4 s per photo.
- **DINOv3:** about 50 ms per photo.
- **Glimmer as a decision model (side quest):** using [AnyJev](https://github.com/nokia-applied-research/AnyJev) restricted reads with no training, Glimmer scored 76.6% on JevBench and 32.60 on the Decision Index 0.3 skill index. These are not leaderboard submissions.

Full numbers, engines and caveats are in [MODELS.md](MODELS.md).

## Privacy

- **Stays on your box by default:** photos, EXIF/GPS, location history, the database, and model inference. The map uses local PMTiles. Post-hackathon builds can [opt in to hosted models](docs/model-endpoints.md), which receive model inputs.
- **What you choose to share:** the optional [Muse bridge](docs/muse/SETUP.md) lets a Muse agent ask Crumbs questions over your private tailnet, using a read-only token capped at a redacted privacy tier. The full archive stays on the box; only the answers to those questions go out.
- **Network lookup (opt-in):** `places-fetch` asks OpenStreetMap's Overpass service for restaurants in the ~1 km grid cells around your food visits. Each cell is cached locally and never queried again. That reveals the areas queried, but no photos or history. Everything after that (`candidates`, `reconcile`) runs offline from the cache. An offline map-data importer is planned.

## Run it

Requires Python 3.11+, exiftool, ImageMagick, and Node.js for the PWA. By default, `llama-server --jinja` serves Glimmer at `GLIMMER_URL` (`http://127.0.0.1:18080`). See [model endpoints](docs/model-endpoints.md) to use Shisa API or configure your own endpoints.

```bash
pip install -e .                       # add .[models] on the box that runs DINOv3, .[dev] for tests
crumbs init-db                             # creates or migrates the store (schema version)
crumbs import-photos ~/Pictures/export     # EXIF, timestamps + UTC offsets, 1024 px analysis copies
crumbs import-locations ~/wanderings.json  # optional location history (GeoJSON)
crumbs tz                                  # UTC offsets for photos whose camera recorded none
crumbs group && crumbs stays && crumbs embed
crumbs classify && crumbs extract          # Muse Glimmer passes
crumbs places-fetch                        # optional, online: cache OSM places for uncached areas
crumbs candidates && crumbs reconcile      # offline: place candidates + review questions
crumbs ask --agent "where did I have soup dumplings in Taipei?"

crumbs serve                               # local API on 127.0.0.1:8770
cd spike/map-globe && npm install && sh tools/fetch-tiles.sh && npm run dev   # PWA on :5173
```

Your data lives in the git-ignored `data/` directory. `crumbs --help` lists every stage and `crumbs runs` shows what each recent run did. A store imported before 2026-11-07 gets the recorded UTC offsets of its photos with `crumbs backfill-time` (reads the originals again). Run the tests with `pytest`.

## Docs

| Doc | What's in it |
|---|---|
| [MODELS.md](MODELS.md) | Every model: size, precision, engine, memory, measured speed and accuracy |
| [PLAN.md](PLAN.md) · [IMPLEMENTATION.md](IMPLEMENTATION.md) | Product plan and the build checklist with status notes |
| [DISCOVERY.md](DISCOVERY.md) | Model and data research behind each choice |
| [demo/DEMO.md](demo/DEMO.md) | The demo's measured numbers and pipeline |
| [docs/muse/](docs/muse/) | Connecting a Muse agent: skill doc and setup |
| [spike/map-globe/README.md](spike/map-globe/README.md) | The globe/map PWA and fully local tiles |
| [docs/AUDIT.md](docs/AUDIT.md) | Post-hackathon audit: known bugs, stubs, and the roadmap for new sources, stays, and trips |
| [worklog/](worklog/) | Immutable per-unit records of what was built, measured, and decided |
| [HACKATHON.md](HACKATHON.md) | The hackathon participant guide: rules, judging, deadlines |

## How it was built

The hackathon submission is the git tag `hackathon-submission`; everything up to it was built during the building period (Oct 27 – Nov 4, 2026). Work after the hackathon happens on later commits and is listed in the progress table of [docs/AUDIT.md](docs/AUDIT.md). That work includes UTC capture times, visits as stops, home-based trips, ranked review questions, and the photo gallery. The worklog records each unit with its validation.

Most of the implementation was done with Meta's **Muse Wonder Full (max)** until its credits ran out. Additional implementation models were **Claude Opus 5.5**, plus **GPT-6.1 Sol** and **DeepSeek V4.1 Flash 1017** running in our [Jouzu](https://jouzu.dev) coding harness.
