"""Explicit hosted CLI, isolated from the default local archive."""

import os
from pathlib import Path


def main():
    # Apply the profile before importing config, which resolves paths at import.
    os.environ["CRUMBS_MODEL_PROFILE"] = "shisa"
    os.environ["CRUMBS_ALLOW_REMOTE_MODELS"] = "1"
    os.environ.setdefault("CRUMBS_DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "crumbs-shisa"))
    from .cli import main as cli

    return cli()
