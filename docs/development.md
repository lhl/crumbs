# Development checks

Use Python 3.11 or newer with uv, Node.js with npm, ExifTool and ImageMagick. The browser test uses a system `chromium` if installed. Otherwise install Chromium with Playwright.

```sh
uv sync --locked --extra dev --extra places --extra shisa
npm --prefix web ci
.venv/bin/playwright install chromium
scripts/check.sh
```

The script checks the lockfile, worklog and tracked files, runs Ruff on application code, scripts and tests, runs Pyright in standard mode on the application and scripts, then exercises the Python suite, web privacy boundaries, production build and Chromium browser flow. It uses a temporary store and synthetic fixtures. No model service, personal inputs or basemap download is needed.

The core package includes offline geocoding, time zones, calendar support and Pillow for saved mask handling. The `places` extra adds OSM and Overture import support. The `shisa` extra provides the hosted decision client. Installing it alone makes no remote model requests. The optional `models` extra adds PyTorch and Transformers for local DINOv3 embedding. Install a hardware-compatible PyTorch build on the machine doing that work. Use `uv sync --inexact` when keeping extra packages already present in an environment.

After changing dependencies, run `uv lock` and review the lockfile before committing it. Use public registry URLs only. The frontend has its own npm lockfile in `web/`.

## API contract

`crumbs serve` starts FastAPI on Uvicorn with access logging, forwarded headers and the external documentation UI disabled. SQLite queries run on workers. At most four agent requests use the separate model concurrency allowance at once. The web app uses the private owner routes. Only the read routes intended for Muse appear in the generated specification. The packaged [skill](../crumbs/skills/crumbs-skill.md) is served at `/v1/skill`.

After a public route or model change, run `python scripts/export_openapi.py` and review the diff in [openapi.json](muse/openapi.json). The API tests compare the public response with that snapshot, check owner and agent boundaries over HTTP, and exercise regular reads while agent calls are blocked.
