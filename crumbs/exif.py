"""Batch EXIF reads via exiftool (one process per directory tree)."""

import json
import subprocess
from pathlib import Path

TAGS = [
    "-DateTimeOriginal", "-CreateDate", "-GPSLatitude", "-GPSLongitude",
    "-Model", "-ImageWidth", "-ImageHeight", "-OffsetTimeOriginal", "-OffsetTime", "-GPSDateTime",
]
TIME_TAGS = ["-DateTimeOriginal", "-CreateDate", "-OffsetTimeOriginal", "-OffsetTime", "-GPSDateTime"]


def read_exif(files: list[Path], tags: list[str] = TAGS) -> dict[str, dict]:
    """Return {str(path): exif-dict} for the given files (numeric GPS).

    Paths go to exiftool through an argument file (-@ -) so large trees do
    not hit the command-line length limit.
    """
    if not files:
        return {}
    cmd = ["exiftool", "-json", "-n", "-fast", *tags, "-@", "-"]
    out = subprocess.run(cmd, input="\n".join(str(f) for f in files), capture_output=True, text=True).stdout
    return {row["SourceFile"]: row for row in json.loads(out or "[]")}
