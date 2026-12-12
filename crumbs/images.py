"""JPEG handling shared by ingestion, previews and model requests."""

import base64
import re
import shutil
import tempfile
import subprocess
from pathlib import Path

from . import config


# ImageMagick 7 and 6 use different executable names.
MAGICK = shutil.which("magick") or shutil.which("convert") or "magick"


def model_image(path: Path, target) -> str:
    """Build the data URL at the point of use, including for older stores.

    The local importer used to retain EXIF and XMP in analysis copies. For
    a non-loopback destination, re-encode in memory without source metadata.
    Never fall back to the input when sanitization fails.
    """
    data = path.read_bytes()
    if not target.local:
        try:
            process = subprocess.run(
                [MAGICK, "jpeg:-[0]", "-auto-orient", "-strip", "-quality", "95", "jpeg:-"],
                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Cannot strip metadata for an off-machine image request") from None
        data = process.stdout
        if not (data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")):
            raise ValueError("Image conversion did not produce a complete JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")

PREVIEW_SIZES = {
    "thumb": (256, 70, "previews-256"),
    "small": (640, 68, "previews"),
    "large": (1024, 82, "previews-1024"),
}


def ensure_preview(content_hash: str, size: str = "small") -> Path | None:
    """Share only complete, metadata-stripped previews. Never serve a source file."""
    if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", content_hash):
        return None
    edge, quality, directory = PREVIEW_SIZES[size]
    src = config.ANALYSIS_DIR / f"{content_hash}.jpg"
    dest = config.DATA_DIR / directory / src.name
    if dest.is_symlink() or src.is_symlink():
        return None
    if dest.is_file():
        return dest
    try:
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as work:
            tmp = Path(work) / "preview.jpg"
            subprocess.run(
                [MAGICK, f"jpeg:{src}[0]", "-resize", f"{edge}x{edge}>", "-strip", "-quality", str(quality), str(tmp)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True,
            )
            tmp.chmod(0o600)
            tmp.replace(dest)
        return dest
    except (OSError, subprocess.SubprocessError):
        return None
