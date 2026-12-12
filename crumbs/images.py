"""JPEG handling shared by ingestion, previews and model requests."""

import base64
import shutil
import subprocess
from pathlib import Path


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
