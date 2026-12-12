"""Optional grouping of very similar shots within one time-based moment.

Only groups matching as a whole are folded in the owner search view. Neither
the photos nor any source, classification or inferred evidence is modified.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
import json
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from . import embed, moments

MIN_COSINE = 0.98
MAX_SPAN = timedelta(seconds=60)
MAX_FRAMES = 32


class Burst(NamedTuple):
    cover: int
    media: tuple[int, ...]
    minimum: float


@dataclass
class _Frame:
    mid: int
    stamp: datetime
    evidence: tuple
    vector: "np.ndarray"
    pixels: int
    score: float


def _vector(row):
    import numpy as np

    blob, dim = row["vector"], row["dim"]
    if not isinstance(blob, bytes) or not isinstance(dim, int) or not 0 < dim <= 65536 or len(blob) != dim * 4:
        return None
    v = np.frombuffer(blob, dtype="<f4").astype(np.float64)
    norm = np.linalg.norm(v)
    if not np.isfinite(norm) or not norm:
        return None
    return v / norm


def _group(rows):
    import numpy as np

    frames: list[_Frame] = []
    minimum = 1.0

    def finish():
        # Highest average similarity to the other shots. Resolution then
        # capture order break ties. Never rate composition or facial quality.
        best = max(frames, key=lambda f: (round(f.score, 10), f.pixels))
        return Burst(best.mid, tuple(f.mid for f in frames), round(minimum, 6))

    for row in rows:
        mid = row["id"]
        stamp = datetime.fromisoformat(row["captured_local"])
        vector = None if row["labeled"] or not row["category"] else _vector(row)
        evidence = (row["dim"], row["category"], row["types"], row["data_json"], row["description"])
        similarities = []
        if (frames and len(frames) < MAX_FRAMES and vector is not None and
                stamp - frames[0].stamp <= MAX_SPAN and frames[0].evidence == evidence):
            similarities = [min(1.0, float(np.dot(vector, f.vector))) for f in frames]
        if not similarities or min(similarities) < MIN_COSINE:
            if len(frames) > 1:
                yield finish()
            frames = []
            similarities = []
            minimum = 1.0
        if vector is not None:
            for frame, score in zip(frames, similarities):
                frame.score += score
                minimum = min(minimum, score)
            frames.append(_Frame(mid, stamp, evidence, vector, row["pixels"], sum(similarities)))
    if len(frames) > 1:
        yield finish()


def _rows(conn, ids, key):
    return {r["id"]: r for r in conn.execute("""
        SELECT m.id,m.captured_local,coalesce(m.width*m.height,0) AS pixels,b.dim,b.vector,
               json_extract(c.labels_json,'$.category') AS category,
               json_extract(c.labels_json,'$.evidence_types') AS types,e.data_json,d.data_json AS description,
               EXISTS(SELECT 1 FROM labels l WHERE l.media_id=m.id AND l.source='user') AS labeled
        FROM media_items m
        LEFT JOIN embeddings b ON b.media_id=m.id AND b.model=?
        LEFT JOIN current_classification c ON c.media_id=m.id
        LEFT JOIN current_extraction e ON e.media_id=m.id
        LEFT JOIN photo_descriptions d ON d.media_id=m.id AND d.model=? AND d.checkpoint=? AND d.created_by=?
        WHERE m.id IN (SELECT value FROM json_each(?))""", (embed.MODEL_LABEL, *key, json.dumps(ids)))}


def _ordered(conn, parts, key):
    # Keep vector blobs out of the ORDER BY. Even a very long moment
    # needs only a single bounded batch in memory at a time.
    ids = (mid for part in parts for mid in part)
    while batch := list(islice(ids, 256)):
        rows = _rows(conn, batch, key)
        for mid in batch:
            yield rows[mid]


def _batch(conn, parts, key):
    rows = _ordered(conn, parts, key)
    for part in parts:
        yield from _group(islice(rows, len(part)))


def find(conn, key):
    """Load multi-photo moments only. Never link across a moment boundary."""
    parts = []
    size = 0
    for _, _, _, offset, media in moments.partitions(conn):
        if len(media) < 2 or offset is None:
            continue
        parts.append(media)
        size += len(media)
        if size >= 256:
            yield from _batch(conn, parts, key)
            parts.clear()
            size = 0
    if parts:
        yield from _batch(conn, parts, key)


def collapse(ids, bursts):
    selected = set(ids)
    groups = {g.cover: g for g in bursts if selected.issuperset(g.media)}
    folded = {mid for cover, group in groups.items() for mid in group.media if mid != cover}
    return [mid for mid in ids if mid not in folded], groups
