# Development checks

Use Python 3.11 or newer with uv, Node.js with npm, ExifTool and ImageMagick. The browser test uses a system `chromium` if installed. Otherwise install Chromium with Playwright.

```sh
uv sync --locked --extra dev --extra places --extra shisa
npm --prefix web ci
.venv/bin/playwright install chromium
scripts/check.sh
```

The script checks the lockfile, worklog and tracked files, runs Ruff on application code, scripts and tests, runs Pyright in standard mode on the application and scripts, then exercises the Python suite, web privacy boundaries, production build and Chromium browser flow. It uses a temporary store and synthetic fixtures. No model service, personal inputs or basemap download is needed.

The core package includes offline geocoding, time zones and calendar support. The `places` extra adds OSM and Overture import support. The `shisa` extra provides the hosted decision client. Installing it alone makes no remote model requests. The optional `models` extra adds PyTorch, Transformers and Pillow for local DINOv3 embedding. Install a hardware-compatible PyTorch build on the machine doing that work. Use `uv sync --inexact` when keeping extra packages already present in an environment.

After changing dependencies, run `uv lock` and review the lockfile before committing it. Use public registry URLs only. The frontend has its own npm lockfile in `web/`.
