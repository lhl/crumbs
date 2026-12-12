"""Batch EXIF reads via ExifTool."""

import json
import os
import subprocess
from pathlib import Path

TAGS = [
    "-DateTimeOriginal", "-CreateDate", "-GPSLatitude", "-GPSLongitude",
    "-Model", "-ImageWidth", "-ImageHeight", "-OffsetTimeOriginal", "-OffsetTime", "-GPSDateTime",
    "-Apple:ContentIdentifier",
]
TIME_TAGS = ["-DateTimeOriginal", "-CreateDate", "-OffsetTimeOriginal", "-OffsetTime", "-GPSDateTime"]


def read_exif(files: list[Path], tags: list[str] = TAGS) -> dict[str, dict]:
    """Return {str(path): exif-dict} for the given files (numeric GPS).

    Pass each file as one absolute argument. This preserves filenames
    containing newlines and keeps them separate from ExifTool options.
    """
    cmd = ["exiftool", "-json", "-n", "-fast", *tags]
    result = {}

    def batch(paths):
        out = subprocess.run([*cmd, *paths], capture_output=True)
        try:
            rows = json.loads(out.stdout)
            if not isinstance(rows, list) or len(rows) != len(paths):
                raise ValueError
            for row in rows:
                result[paths[row["SourceFile"]]] = row
        except (ValueError, KeyError, TypeError):
            raise ValueError("ExifTool returned an invalid metadata batch") from None

    paths, size = {}, 0
    for file in files:
        absolute = str(file.absolute())
        cost = len(os.fsencode(absolute)) + 1
        if paths and size + cost > 96 * 1024:
            batch(paths)
            paths, size = {}, 0
        paths[absolute] = str(file)
        size += cost
    if paths:
        batch(paths)
    return result
