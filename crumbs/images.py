"""JPEG handling shared by ingestion, previews and model requests."""

import base64
import io
import re
import shutil
import tempfile
import subprocess
import struct
from pathlib import Path

from PIL import Image, ImageOps

from . import config


# ImageMagick 7 and 6 use different executable names.
MAGICK = shutil.which("magick") or shutil.which("convert") or "magick"


def webp_frame(stream):
    """Decode the oriented first frame, including animated WebP EXIF and transparency."""
    try:
        stream.seek(0, 2)
        if stream.tell() > 128 * 1024**2:
            raise ValueError("WebP file too large")
        stream.seek(0)
        with Image.open(stream, formats=["WEBP"]) as image:
            if image.width * image.height > 65_000_000:
                raise ValueError("WebP frame too large")
            image.seek(0)
            ImageOps.exif_transpose(image, in_place=True)
            clean = Image.new("RGB", image.size, "white")
            clean.paste(image, mask=image.getchannel("A") if "A" in image.getbands() else None)
            return clean
    except (SyntaxError, KeyError, IndexError, TypeError, struct.error, Image.DecompressionBombError) as exc:
        raise ValueError("Cannot read WebP frame") from exc


def scaled_jpeg(frame: Image.Image, quality: int):
    frame.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    result = io.BytesIO()
    frame.save(result, format="JPEG", quality=quality)
    return result.getvalue()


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


def jpeg_status(path: Path, edge: int) -> str:
    """Decode the bounded first frame and identify ancillary JPEG metadata."""
    try:
        if path.is_symlink():
            return "symlink"
        if not path.is_file():
            return "missing"
        with path.open("rb") as source:
            return jpeg_stream_status(source, edge)
    except OSError:
        return "invalid"


def jpeg_stream_status(source, edge: int) -> str:
    """Check a seekable file or in-memory preview before serving it."""
    try:
        if source.read(2) != b"\xff\xd8":
            return "invalid"
        source.seek(-2, 2)
        if source.read() != b"\xff\xd9":
            return "invalid"
        source.seek(0)
        with Image.open(source, formats=["JPEG"]) as image:
            if max(image.size) > edge:
                return "oversized"
            metadata = any(marker in ("APP1", "APP13", "COM") for marker, _ in getattr(image, "applist", ()))
            image.load()
            return "metadata" if metadata else "ok"
    except (OSError, ValueError, SyntaxError, struct.error, IndexError, Image.DecompressionBombError):
        return "invalid"


def ensure_preview(content_hash: str, size: str = "small") -> Path | None:
    """Share only complete, metadata-stripped previews. Never serve a source file."""
    if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", content_hash):
        return None
    edge, quality, directory = PREVIEW_SIZES[size]
    src = config.ANALYSIS_DIR / f"{content_hash}.jpg"
    dest = config.DATA_DIR / directory / src.name
    if dest.is_symlink() or src.is_symlink():
        return None
    if jpeg_status(dest, edge) == "ok":
        return dest
    try:
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as work:
            tmp = Path(work) / "preview.jpg"
            subprocess.run(
                [MAGICK, f"jpeg:{src}[0]", "-resize", f"{edge}x{edge}>", "-strip", "-quality", str(quality), str(tmp)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True,
            )
            if jpeg_status(tmp, edge) != "ok":
                return None
            tmp.chmod(0o600)
            tmp.replace(dest)
        return dest
    except (OSError, subprocess.SubprocessError):
        return None
