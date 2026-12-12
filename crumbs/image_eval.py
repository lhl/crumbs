"""Offline research probe for ranking labeled photos by a fixed visual cue."""
from importlib import import_module
from pathlib import Path
import re
import time

import numpy as np
from PIL import Image

from . import config, score

# One English search per shared question. No prompt tuning on owner labels.
PROMPTS = {
    "dish": "a photo of a prepared dish of food",
    "menu": "a photo of a restaurant menu with dishes and prices",
    "receipt": "a photo of a printed receipt for a purchase",
    "sign": "a photo of a sign with words on it",
    "storefront": "a photo of the storefront of a shop or restaurant",
    "interior": "a photo of the interior of a room",
    "lodging": "a photo of a hotel room",
    "landmark": "a photo of a famous landmark",
}


def _features(output, count):
    # Transformers versions return either the projection or a pooled output.
    vectors = getattr(output, "pooler_output", output).float()
    lengths = vectors.norm(dim=-1, keepdim=True)
    if vectors.ndim != 2 or vectors.shape[0] != count or not lengths.isfinite().all() or (lengths <= 0).any():
        raise ValueError("Invalid image search embeddings")
    return vectors / lengths


def _encode(root, hashes):
    if not all((root / name).is_file() for name in ("model.safetensors", "config.json", "tokenizer.json")):
        raise ValueError("Provide a trusted local CLIP directory with safetensors weights and tokenizer")
    try:
        torch = import_module("torch")
        library = import_module("transformers")
        cpu = getattr(torch.cpu, "get_capabilities", lambda: {})()
        dtype = torch.bfloat16 if cpu.get("avx512_bf16") else torch.float32
        tokenizer = library.CLIPTokenizer.from_pretrained(str(root), local_files_only=True)
        processor = library.CLIPImageProcessorPil()
        model, info = library.CLIPModel.from_pretrained(
            str(root), local_files_only=True, use_safetensors=True, dtype=dtype, output_loading_info=True)
        vision = model.config.vision_config
        if any(info.values()) or (vision.image_size, vision.patch_size, vision.hidden_size,
                                  vision.num_hidden_layers) != (224, 14, 1024, 24):
            raise ValueError("Incomplete or incompatible CLIP ViT-L/14 checkpoint")
        model.eval()
        results = []
        with torch.inference_mode():
            tokenized = tokenizer(list(PROMPTS.values()), padding=True, return_tensors="pt")
            queries = _features(model.get_text_features(**tokenized), len(PROMPTS))
            for i in range(0, len(hashes), 8):
                batch = []
                for digest in hashes[i:i + 8]:
                    if not re.fullmatch("[a-f0-9]{64}", digest):
                        raise ValueError("Invalid content hash")
                    with Image.open(config.ANALYSIS_DIR / f"{digest}.jpg") as image:
                        batch.append(image.convert("RGB"))
                pixels = processor(images=batch, return_tensors="pt").pixel_values.to(dtype)
                pictures = _features(model.get_image_features(pixel_values=pixels), len(batch))
                results.append((pictures @ queries.T).numpy())
        return np.concatenate(results), str(dtype).removeprefix("torch.")
    except ImportError:
        raise ValueError("Install the models extra with CPU PyTorch and Transformers 5") from None
    except Exception:
        raise ValueError("Cannot evaluate image search. Check the CLIP model and labeled analysis images.") from None


def _rank(media, labels, saved, matrix):
    if matrix.shape != (len(media), len(PROMPTS)) or not np.isfinite(matrix).all():
        raise ValueError("Invalid image search scores")
    fields = {}
    found, marked = set(), set()
    for col, key in enumerate(PROMPTS):
        positives = {mid for mid in media if key in labels[mid].get("evidence", ())}
        order = [media[i] for i in np.argsort(-matrix[:, col], kind="stable")]
        fields[key] = {"marked": len(positives),
                       **{f"top{k}": len(positives.intersection(order[:k])) for k in (1, 5, 24)}}
        marked.update((mid, key) for mid in positives)
        found.update((mid, key) for mid in order[:24] if mid in positives)
    comparisons = []
    for (name, checkpoint, role), rows in saved.items():
        covered = {(mid, cue) for mid, cue in marked if mid in rows}
        hits = {(mid, cue) for mid, cue in covered if cue in rows[mid]["evidence_types"]}
        extra = (found & covered) - hits
        comparisons.append({"model": name, "checkpoint": checkpoint, "role": role,
                            "photos": len(rows), "marked": len(covered), "tagged": len(hits),
                            "top24": len(found & covered), "extra_top24": len(extra),
                            "extra_by_field": {key: sum(q == key for _, q in extra) for key in PROMPTS}})
    return {"photos": len(media), "marks": len(marked), "top24": len(found), "fields": fields,
            "comparisons": comparisons}


def evaluate(conn, directory, files=()):
    # Read a consistent set and release the archive before loading any weights.
    conn.execute("SAVEPOINT image_search")
    try:
        labels = score.latest_labels(conn)
        images = {mid: digest for mid, digest in conn.execute("""
            SELECT id,content_hash FROM media_items WHERE id IN (
                SELECT media_id FROM labels WHERE source='user' AND field='category') ORDER BY content_hash""")}
        if not images:
            raise ValueError("Add category labels and visual evidence marks before evaluating image search")
        saved = score.saved_decisions(conn, files, set(images))[2]
    finally:
        conn.execute("RELEASE image_search")
    start = time.perf_counter()
    matrix, precision = _encode(Path(directory).expanduser().resolve(), list(images.values()))
    report = _rank(list(images), labels, saved, matrix)
    return {"precision": precision, "seconds": round(time.perf_counter() - start, 2), **report}
