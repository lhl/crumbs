"""Embed missing analysis images with a local DINOv3 checkpoint.

SQLite stores float32 vectors under the configured DINOV3_LABEL. The caller
must keep different checkpoints in separate embedding spaces.
"""

from heapq import nlargest
from importlib import import_module
import os
from pathlib import Path
import threading
import time

from . import config, runs

# Label stored with every vector. Defaults to the ViT-L/16 LVD-1689M checkpoint
# the corpus was embedded with; set DINOV3_LABEL when DINOV3_MODEL points at a
# different checkpoint so its vectors are kept apart.
MODEL_LABEL = os.environ.get("DINOV3_LABEL", "dinov3-vitl16-lvd1689m")


def _device(torch) -> str:
    """CUDA/ROCm when present (ROCm torch also reports as cuda), else CPU."""
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _encoder():
    root = Path(config.DINOV3_MODEL).expanduser()
    if not config.DINOV3_MODEL or not root.is_dir():
        raise ValueError("Set DINOV3_MODEL to a local DINOv3 checkpoint directory.")
    try:
        torch = import_module("torch")
        Image = import_module("PIL.Image")
        transformers = import_module("transformers")
        device = _device(torch)
        proc = transformers.DINOv3ViTImageProcessor.from_pretrained(str(root), local_files_only=True)
        model, info = transformers.DINOv3ViTModel.from_pretrained(
            str(root), dtype=torch.float32, local_files_only=True, use_safetensors=True, output_loading_info=True)
        if any(info.values()):
            raise ValueError("Incompatible model weights")
        model = model.to(device).eval()
    except ImportError:
        raise ValueError("Install the models extra with compatible PyTorch and Torchvision builds.") from None
    except Exception:
        raise ValueError("Cannot load the local DINOv3 processor or safetensors weights.") from None

    def encode(chunk):
        try:
            images = []
            for row in chunk:
                with Image.open(config.ANALYSIS_DIR / f"{row['content_hash']}.jpg") as image:
                    images.append(image.convert("RGB"))
            inputs = proc(images=images, return_tensors="pt").to(device)
            with torch.no_grad():
                return model(**inputs).pooler_output.float().cpu().numpy()
        except Exception:
            raise ValueError("DINOv3 embedding failed. Check the analysis images and available memory.") from None

    return encode


def embed_all(conn, batch_size: int = 32) -> dict:
    import numpy as np

    if batch_size < 1:
        raise ValueError("Expected a positive embedding batch size")
    rows = conn.execute(
        """SELECT m.id, m.content_hash FROM media_items m
           LEFT JOIN embeddings e ON e.media_id = m.id AND e.model = ?
           WHERE e.media_id IS NULL ORDER BY m.id""",
        (MODEL_LABEL,),
    ).fetchall()
    if not rows:
        return {"embedded": 0, "seconds": 0.0, "img_per_s": None}
    encode = _encoder()
    t0 = time.monotonic()
    dim = None
    for i in range(0, len(rows), batch_size):
        chunk = rows[i : i + batch_size]
        out = np.asarray(encode(chunk), dtype="<f4")
        if (out.ndim != 2 or out.shape[0] != len(chunk) or not out.shape[1] or
                not np.isfinite(out).all() or not out.any(axis=1).all()):
            raise ValueError("Invalid DINOv3 embedding batch")
        with runs.atomic(conn) as batch:
            if dim is None:
                dim = out.shape[1]
                if batch.execute("SELECT 1 FROM embeddings WHERE model=? AND dim<>? LIMIT 1", (MODEL_LABEL, dim)).fetchone():
                    raise ValueError("Embedding dimensions differ. Check DINOV3_MODEL and DINOV3_LABEL.")
            if out.shape[1] != dim:
                raise ValueError("Inconsistent DINOv3 embedding dimensions")
            for r, vec in zip(chunk, out, strict=True):
                saved = batch.execute("""
                    INSERT INTO embeddings (media_id, model, dim, vector)
                    SELECT id,?,?,? FROM media_items WHERE id=? AND content_hash=?
                    ON CONFLICT(media_id,model) DO NOTHING
                """, (MODEL_LABEL, dim, vec.tobytes(), r["id"], r["content_hash"]))
                if not saved.rowcount:
                    raise ValueError("A photo or embedding changed during processing. Check status and rerun.")
    dt = time.monotonic() - t0
    done = len(rows)
    return {"embedded": done, "seconds": round(dt, 1), "img_per_s": round(done / dt, 1) if dt else None}


def _blocks(conn, dim, exclude=None):
    """Read bounded blocks of valid vectors in the selected embedding space."""
    import numpy as np

    rows = conn.execute(
        """SELECT media_id,vector FROM embeddings WHERE model=? AND dim=? AND media_id IS NOT ?
           AND typeof(vector)='blob' AND length(vector)=4*dim ORDER BY media_id""", (MODEL_LABEL, dim, exclude))
    size = max(1, min(1024, (4 * 1024 * 1024) // (dim * 4)))
    while chunk := rows.fetchmany(size):
        ids = np.array([r[0] for r in chunk], dtype=np.int64)
        data = np.frombuffer(b"".join(r[1] for r in chunk), dtype="<f4").reshape(-1, dim)
        # Accumulate in double precision so even unusually large finite
        # float32 values can be normalized without overflow.
        with np.errstate(invalid="ignore"):
            norms = np.sqrt(np.einsum("ij,ij->i", data, data, dtype=np.float64))
        good = np.isfinite(norms) & (norms > 0)
        if good.any():
            yield ids[good], data[good], norms[good]


def unit_vector(dim, blob):
    """Normalize stored features, rejecting malformed, zero or non-finite data."""
    import numpy as np

    if not isinstance(blob, bytes) or not isinstance(dim, int) or not 0 < dim <= 65536 or len(blob) != dim * 4:
        return None
    ref = np.frombuffer(blob, dtype="<f4").astype(np.float64)
    norm = np.linalg.norm(ref)
    if not np.isfinite(norm) or not norm:
        return None
    return ref / norm


class SimilarityIndex:
    """One active embedding space per API process. Cache only immutable inputs."""

    def __init__(self, max_bytes=256 * 1024**2):
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.version = None
        self.blocks = None

    def read(self, conn, dim):
        revision = conn.execute("SELECT revision FROM revisions WHERE dataset='embeddings'").fetchone()[0]
        version = (conn, MODEL_LABEL, dim, revision)
        with self.lock:
            if self.version != version:
                self.blocks = self.version = None
                count = conn.execute("SELECT count(*) FROM embeddings WHERE model=? AND dim=?",
                                     (MODEL_LABEL, dim)).fetchone()[0]
                # The source is float32. Include the int64 IDs and float64 norms.
                if count * (dim * 4 + 16) <= self.max_bytes:
                    self.blocks = list(_blocks(conn, dim))
                self.version = version
            return self.blocks


def similar_photos(conn, media_id: int, limit: int = 12, *, index=None) -> dict:
    """Use a single snapshot for the reference, neighbors and their metadata."""
    if conn.in_transaction:
        # Never let a rollback leave entries in the shared cache.
        return _similar(conn, media_id, limit, None)
    conn.execute("SAVEPOINT similar_photos")
    try:
        return _similar(conn, media_id, limit, index)
    finally:
        conn.execute("RELEASE similar_photos")


def _similar(conn, media_id, limit, index):
    import numpy as np

    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    row = conn.execute("SELECT dim,vector FROM embeddings WHERE model=? AND media_id=?",
                       (MODEL_LABEL, media_id)).fetchone()
    if row is None:
        raise LookupError("No embedding for this photo under the active model")
    dim, blob = row
    ref = unit_vector(dim, blob)
    if ref is None:
        raise ValueError("Invalid reference embedding")
    best = []
    blocks = index.read(conn, dim) if index is not None else None
    if blocks is None:
        blocks = _blocks(conn, dim, media_id)
    for ids, data, norms in blocks:
        scores = np.einsum("ij,j->i", data, ref) / norms
        # Blocks are ordered by ID. Keep that order for ties and leave room
        # for the reference itself when reading a shared block.
        top = np.argsort(-scores, kind="stable")[:limit + 1]
        top = top[ids[top] != media_id]
        best = nlargest(limit, [*best, *zip(scores[top].tolist(), (-ids[top]).tolist())])
    results = []
    for score, neg_id in best:
        item = conn.execute(
            """SELECT m.id AS media_id,m.captured_precision AS precision,m.captured_at_source AS time_source,
                      CASE WHEN m.captured_precision='day' THEN substr(m.captured_local,1,10)
                           ELSE m.captured_local END AS captured_local,
                      (SELECT offset_min FROM current_media_time WHERE media_id=m.id) AS offset_min,
                      (SELECT tz_source FROM current_media_time WHERE media_id=m.id) AS tz_source,
                      json_extract(c.labels_json,'$.category') AS category,vm.visit_id,tv.trip_id
               FROM media_items m LEFT JOIN current_classification c ON c.media_id=m.id
               LEFT JOIN visit_media vm ON vm.media_id=m.id LEFT JOIN trip_visits tv ON tv.visit_id=vm.visit_id
               WHERE m.id=?""", (-neg_id,)).fetchone()
        if item:
            results.append({**dict(item), "cosine": round(min(1.0, max(-1.0, score)), 6)})
    return {"media_id": media_id, "model": MODEL_LABEL, "results": results}


def similarity_report(conn, threshold: float = 0.98, *, pair_limit=None) -> dict:
    """Near-duplicate pairs within each dimension of the active model."""
    import numpy as np

    if not -1 <= threshold <= 1:
        raise ValueError("threshold must be between -1 and 1")
    pairs = []
    total = pair_count = 0
    for dim, in conn.execute("SELECT DISTINCT dim FROM embeddings WHERE model=? AND dim>0 AND typeof(dim)='integer'",
                             (MODEL_LABEL,)):
        blocks = [(ids, (data / norms[:, None]).astype(np.float32)) for ids, data, norms in _blocks(conn, dim)]
        total += sum(len(ids) for ids, _ in blocks)
        for i, (ids, data) in enumerate(blocks):
            for j, (other_ids, other) in enumerate(blocks[i:], i):
                sims = data @ other.T
                mask = sims >= threshold
                if i == j:
                    mask = np.triu(mask, k=1)
                rows, cols = np.nonzero(mask)
                pair_count += len(rows)
                if pair_limit is not None and len(rows) > pair_limit:
                    # The CLI only prints a small sample. Keep memory bounded
                    # even for a low threshold on a large collection.
                    top = np.argsort(-sims[rows, cols], kind="stable")[:pair_limit]
                    rows, cols = rows[top], cols[top]
                for r, col in zip(rows.tolist(), cols.tolist()):
                    pairs.append((int(ids[r]), int(other_ids[col]), round(min(1.0, float(sims[r, col])), 4)))
    pairs.sort(key=lambda p: (-p[2], p[0], p[1]))
    return {"vectors": total, "threshold": threshold, "pairs": pairs[:pair_limit], "pair_count": pair_count}
