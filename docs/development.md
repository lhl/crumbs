# Development checks

Use Python 3.11 or newer with uv, Node.js with npm, ExifTool and ImageMagick. The browser test uses a system `chromium` if installed. Otherwise install Chromium with Playwright.

```sh
uv sync --locked --extra dev --extra places --extra shisa
npm --prefix web ci
.venv/bin/playwright install chromium
scripts/check.sh
```

The script checks the lockfile, worklog and tracked files, runs Ruff on application code, scripts and tests, runs Pyright in standard mode on the application and scripts, then exercises the Python suite, web privacy boundaries, production build and Chromium browser flow. It uses a temporary store and synthetic fixtures. No model service, personal inputs or basemap download is needed.

Keep original files, exports, messages and logs in ignored private directories. Credentials belong only in the environment or the ignored `.env` as described in [AGENTS.md](../AGENTS.md). Run `python3 scripts/check_staged_safety.py` after staging exact public paths. It reads the staged bytes and reports likely credentials, location exports and media metadata without printing matches. It cannot spot every export format or identify people and places in stripped images. Generate test media at runtime and review public material separately.

The core package includes offline geocoding, time zones, calendar support and Pillow for saved mask handling. The `places` extra adds OSM and Overture import support. The `shisa` extra provides the hosted decision client. Installing it alone makes no remote model requests. The optional `models` extra adds PyTorch, Torchvision and Transformers for [local DINOv3 embeddings](pipeline.md#embed-photos-locally). Use matching PyTorch and Torchvision builds for your hardware. Use `uv sync --inexact` when keeping extra packages already present in an environment.

The `text` extra adds [local cross-language retrieval](model-endpoints.md#evaluate-cross-language-retrieval) with Sentence Transformers. Select a compatible CPU build of PyTorch on the processing machine. The standard tests use deterministic vectors and require no model files.

After changing dependencies, run `uv lock` and review the lockfile before committing it. Use public registry URLs only. The frontend has its own npm lockfile in `web/`.

## CLI commands

`crumbs/cli.py` asks each module in `crumbs/commands/` to register its subcommands together with their handlers. A handler accepts `(conn, args)`. Return an exit code for partial results or raise a `ValueError` with a safe message for a usage error. The dispatcher opens and closes the selected archive by default. A command that should leave it untouched or manage its own connections uses `store=False`.

Add a source reader to `SOURCES` in `crumbs/sources/__init__.py` so its command and inventory agree. A reconstruction stage in `crumbs/pipeline.py` also gets an individual command. Add its description to `STAGE_HELP` in `crumbs/commands/stages.py`. Run `python -m pytest -q tests/test_cli.py tests/test_sources.py tests/test_pipeline.py` to check registration and dispatch.

## API contract

`crumbs serve` starts FastAPI on Uvicorn with access logging, forwarded headers and the external documentation UI disabled. SQLite queries run on workers. At most four agent requests use the separate model concurrency allowance at once. The web app uses the private owner routes. Only the read routes intended for Muse appear in the generated specification. The packaged [skill](../crumbs/skills/crumbs-skill.md) is served at `/v1/skill`.

After a public route or model change, run `python scripts/export_openapi.py` and review the diff in [openapi.json](muse/openapi.json). The API tests compare the public response with that snapshot, check owner and agent boundaries over HTTP, and exercise regular reads while agent calls are blocked.

## Build a synthetic archive

Run the following from the checkout with the `places` extra, ExifTool, ImageMagick and the DejaVu Sans font installed. Use a **new directory**. The generator refuses an existing directory, clears inherited Crumbs model and database settings for its process, and makes no network calls.

When `ffmpeg` and `ffprobe` are installed, the generator also creates and imports a four-second test pattern as a [video](pipeline.md#import-video-keyframes). It contributes four local keyframes and no additional photo stops.

```sh
.venv/bin/python scripts/make_fixture.py data/example
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs lodging
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs events 2025-03-01
env -u CRUMBS_DB CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs ask "When did I check in at Harbor Tea Room?"
```

The inputs and SQLite store stay under the destination. Locations are public station and city-center coordinates. All visits, names, flight details and bookings are fictional. Three generated text cards and one blank image carry test EXIF and GPS. The saved segmentation files contain simulated rectangles, with no model inference. The generator calls the ordinary CLI readers for photos, masks, a Wanderings track, current and historical Foursquare records, OSM, Overture, TripIt, iCalendar and Flighty. It then runs the offline stages. Expect four stops on two days, one trip, one overnight dwell and three inferred check-in associations. The earlier name Harbor Tea Room should find the Violet Harbor Cafe check-in.

The generator also imports two fictional Google Timeline estimates from `timeline.json`. Calendar shows a separate estimate for each day. The estimates overlap the café and diner photo times.

To exercise real hosted model calls on **only this generated store**, install the [Shisa extra](model-endpoints.md) and use the same destination throughout. Each command below assumes the new archive has been generated successfully and contains only the examples. Run `status` first to verify that scope.

```sh
env -u CRUMBS_DB -u CRUMBS_PRODUCTION_MODEL CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs-shisa status
env -u CRUMBS_DB -u CRUMBS_PRODUCTION_MODEL CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs-shisa run
env -u CRUMBS_DB -u CRUMBS_PRODUCTION_MODEL CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs-shisa ask --agent "Where and when did I see Cedar soup? Does the evidence show I ate it?"
env -u CRUMBS_DB -u CRUMBS_PRODUCTION_MODEL CRUMBS_DATA_DIR=data/example/store .venv/bin/crumbs-shisa serve
```

The question tests whether the answer distinguishes menu text from an order. Follow the [web app instructions](../web/README.md) to inspect the generated trip in History. The browser-only synthetic map is a separate feature.
