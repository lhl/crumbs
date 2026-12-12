"""Local CPU retrieval over stored text. No model names resolved over the network."""
import hashlib
from importlib import import_module
import os
from pathlib import Path

import numpy as np

from . import config


def directory() -> Path:
    path = os.environ.get("CRUMBS_TEXT_MODEL")
    return Path(path).expanduser() if path else config.REPO_ROOT / "models" / "text"


def installed() -> bool:
    root = directory()
    return all((root / name).is_file() for name in ("modules.json", "model.safetensors", "tokenizer.json"))


def fingerprints(root):
    """Identify local weights, tokenizer, prompts and pooling independently of path."""
    keys = {p: hashlib.sha256(p.encode()) for p in ("float32", "bfloat16")}
    for path in sorted(root.rglob("*")):
        if path.suffix not in {".safetensors", ".json", ".model", ".txt"} or not path.is_file():
            continue
        with path.open("rb") as src:
            digest = hashlib.file_digest(src, "sha256").digest()
            for key in keys.values():
                key.update(path.relative_to(root).as_posix().encode() + b"\0")
                key.update(digest)
    return {p: key.hexdigest() for p, key in keys.items()}


def fingerprint(root, precision):
    return fingerprints(root)[precision]


def normalize(vectors, count):
    """Reject bad rows before any score, cache write or ranking."""
    values = np.asarray(vectors, dtype=np.float32)
    if values.ndim != 2 or values.shape[0] != count or not values.shape[1]:
        raise ValueError("Unexpected text embedding shape")
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms <= 0).any():
        raise ValueError("Invalid text embedding")
    return values / norms


class Encoder:
    """Use the checkpoint's own query and document prompts and pooling."""
    def __init__(self):
        if not installed():
            raise ValueError("Point CRUMBS_TEXT_MODEL at a trusted local Sentence Transformers snapshot")
        try:
            torch = import_module("torch")
            library = import_module("sentence_transformers")
            root = directory().resolve()
            self.model = library.SentenceTransformer(
                str(root), device="cpu", local_files_only=True, trust_remote_code=False,
                model_kwargs={"use_safetensors": True, "dtype": torch.float32})
            features = getattr(torch.cpu, "get_capabilities", lambda: {})()
            self.precision = "float32"
            if features.get("avx512_bf16"):
                self.model.to(torch.bfloat16)
                self.precision = "bfloat16"
            dimension = getattr(self.model, "get_embedding_dimension", None)
            self.dimension = dimension() if dimension else self.model.get_sentence_embedding_dimension()
            self.key = fingerprint(root, self.precision)
        except ImportError:
            raise ValueError("Install the text extra with a compatible CPU PyTorch build") from None
        except Exception:
            raise ValueError("Unable to load the local text encoder. Check the model files.") from None

    def encode(self, values, *, query=False):
        if not values:
            raise ValueError("Expected text to encode")
        try:
            run = self.model.encode_query if query else self.model.encode_document
            vectors = run(values, batch_size=48, show_progress_bar=False, convert_to_numpy=True)
        except Exception:
            raise ValueError("Local text encoding failed. Check the model and available memory.") from None
        return normalize(vectors, len(values))
