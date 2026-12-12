"""Owner-only, on-demand crops from immutable region and photo identities."""
from hashlib import sha256
import math
from pathlib import Path
import re
import subprocess

from . import config
from .images import MAGICK


def list_regions(conn, media_id):
    """Return normalized coordinates in the oriented analysis image."""
    return [dict(r) for r in conn.execute(
        """SELECT id,model,prompt,score,coverage,x0*1.0/width AS x,y0*1.0/height AS y,
                  (x1-x0)*1.0/width AS width,(y1-y0)*1.0/height AS height
           FROM current_regions WHERE media_id=? ORDER BY score DESC,prompt""", (media_id,))]


def _bounds(start, end, span, length):
    pad = (end - start) * .08
    lo = max(0, math.floor((start - pad) * length / span))
    hi = min(length, math.ceil((end + pad) * length / span))
    return lo, hi - lo


def _render(data, coder, row, *, center=False):
    # Use the same frame and orientation as photo import. Older HEICs can
    # report unrotated EXIF dimensions even for a rotated first frame.
    cmd = [MAGICK, "-limit", "thread", "2", "-limit", "width", "16384", "-limit", "height", "16384"]
    source = [f"{coder}:-[0]", "-auto-orient", "+repage"]

    def convert(*args):
        return subprocess.run([*cmd, *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, timeout=30).stdout

    # A metadata-only read does not apply -auto-orient to JPEG dimensions.
    width, height, orientation = convert("-ping", source[0], "-format", "%w %h %[orientation]", "info:").split()
    w, h = int(width), int(height)
    if orientation in (b"RightTop", b"RightBottom", b"LeftBottom", b"LeftTop"):
        w, h = h, w
    if min(w, h) < 1 or w * h > 65_000_000:
        return None
    if abs(w * row["height"] - h * row["width"]) > max(w, h):
        return None
    x, width = _bounds(row["x0"], row["x1"], row["width"], w)
    y, height = _bounds(row["y0"], row["y1"], row["height"], h)
    if center:
        x, y, width, height = w // 4, h // 4, max(1, w // 2), max(1, h // 2)
    jpeg = convert(*source, "-crop", f"{width}x{height}+{x}+{y}", "+repage",
                   "-resize", "1024x1024>", "-strip", "-quality", "92", "jpeg:-")
    if jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"):
        return jpeg
    return None


def crop(conn, media_id, region_id, *, center=False):
    """Prefer a hash-verified original. Never substitute another region or the full file."""
    row = conn.execute(
        """SELECT r.*,m.source_path,m.content_hash FROM current_regions r JOIN media_items m ON m.id=r.media_id
           WHERE r.media_id=? AND r.id=?""", (media_id, region_id)).fetchone()
    if row is None or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", row["content_hash"]):
        return None
    original = Path(row["source_path"])
    preview = config.ANALYSIS_DIR / (row["content_hash"] + ".jpg")
    paths = [(original, "original")]
    if not original.is_absolute():
        paths.append((config.REPO_ROOT / original, "original"))
    paths.append((preview, "analysis"))
    for path, origin in paths:
        coder = {".jpg": "jpeg", ".jpeg": "jpeg", ".heic": "heic", ".png": "png"}.get(path.suffix.lower())
        if not coder:
            continue
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024**2:
                continue
            data = path.read_bytes()
            if origin == "original" and sha256(data).hexdigest() != row["content_hash"]:
                continue
            payload = _render(data, coder, row, center=center)
            if payload:
                return payload, origin
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None
