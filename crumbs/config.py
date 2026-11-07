"""Runtime configuration from environment, with repo-local defaults.

CRUMBS_DATA_DIR  - ignored directory holding the local database and derived
                   images (default: <repo>/data/crumbs)
CRUMBS_DB        - explicit SQLite path (default: CRUMBS_DATA_DIR/crumbs.db)
GLIMMER_URL      - llama-server base URL for classification/extraction
GLIMMER_MODEL    - when set, requests carry this model id and the vLLM
                   json_schema dialect (for an OpenAI-compatible vLLM
                   endpoint instead of llama.cpp); unset = llama.cpp
DINOV3_MODEL     - local DINOv3 checkpoint directory (embedding stage)
CRUMBS_PRODUCTION_MODEL - model whose classifications/extractions the app
                   reads (default muse-glimmer-30b); comparator models'
                   rows stay stored but never reach product output
"""

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.environ.get("CRUMBS_DATA_DIR", REPO_ROOT / "data" / "crumbs"))
DB_PATH = Path(os.environ.get("CRUMBS_DB", DATA_DIR / "crumbs.db"))
ANALYSIS_DIR = DATA_DIR / "analysis"  # downscaled copies models actually read
GLIMMER_URL = os.environ.get("GLIMMER_URL", "http://127.0.0.1:18080")
GLIMMER_MODEL = os.environ.get("GLIMMER_MODEL", "")
GLIMMER_CHECKPOINT = GLIMMER_MODEL or "gguf-q4_k_m+mmproj"
DINOV3_MODEL = os.environ.get("DINOV3_MODEL", "")
PRODUCTION_MODEL = os.environ.get("CRUMBS_PRODUCTION_MODEL", "muse-glimmer-30b")


def glimmer_body(messages, max_tokens: int, schema: dict) -> dict:
    """Chat-completions body for either server dialect (see GLIMMER_MODEL)."""
    # Sampling is deliberate: greedy decoding (temperature 0) loops on this
    # model, measured on the 440 labeled photos as 171 failed reads and food
    # F1 0.653 against 0.935 at 0.8 (AUDIT BUG-22).
    body = {
        "messages": messages,
        "max_tokens": max_tokens, "temperature": 0.8, "top_p": 0.95, "top_k": 64,
        "chat_template_kwargs": {"reasoning_effort": "none"},
    }
    if GLIMMER_MODEL:
        body["model"] = GLIMMER_MODEL
        # The FP8 checkpoint template uses reasoning_strength and otherwise
        # defaults to high. Continue an assistant-to-user message so constrained
        # decoding starts in the answer, not in the recipient/reasoning header.
        body["chat_template_kwargs"] = {"reasoning_strength": "none"}
        body["messages"] = [*messages, {"role": "assistant", "content": ""}]
        body["add_generation_prompt"] = False
        body["continue_final_message"] = True
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "crumbs", "schema": schema},
        }
    else:
        body["response_format"] = {"type": "json_schema", "schema": schema}
    return body
