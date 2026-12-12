#!/bin/sh
# Run from a checkout prepared as described in docs/development.md.
set -eu
cd "$(dirname "$0")/.."
export PATH="$PWD/.venv/bin:$PATH"
export PYTHONPATH="$PWD"
uv lock --check
command -v exiftool >/dev/null || { echo "Install ExifTool to exercise import tests" >&2; exit 1; }
command -v magick >/dev/null || command -v convert >/dev/null || {
  echo "Install ImageMagick to exercise image processing" >&2
  exit 1
}
# Tests must never operate on a configured archive or call a live provider.
unset CRUMBS_DB CRUMBS_MODEL_PROFILE CRUMBS_ALLOW_REMOTE_MODELS CRUMBS_PRODUCTION_MODEL
unset CRUMBS_API_TOKEN CRUMBS_AGENT_TOKEN FOURSQUARE_ACCESS_TOKEN SHISA_API_KEY
unset GLIMMER_URL GLIMMER_MODEL DINOV3_MODEL CRUMBS_TEXT_MODEL
unset CRUMBS_DECISION_REPLICAS CRUMBS_VISION_REPLICAS
for role in DECISION VISION GENERAL
do
  for field in BASE_URL MODEL API_KEY_ENV PROVIDER
  do
    unset "CRUMBS_${role}_${field}"
  done
done
CRUMBS_DATA_DIR=$(mktemp -d)
export CRUMBS_DATA_DIR
trap 'python -c "import os, shutil; shutil.rmtree(os.environ[\"CRUMBS_DATA_DIR\"])"' EXIT
python scripts/worklog.py check
python scripts/check_staged_safety.py --all
git diff --check
ruff check crumbs scripts tests demo/manifest.py
pyright
python -m pytest -q
npm --prefix web test
npm --prefix web run build
python tests/browser.py
