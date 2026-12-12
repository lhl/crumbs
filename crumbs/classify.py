"""Photo triage using the configured decision model.

The default is local Glimmer. The prompt asks for a
closed category set plus evidence typing and visible text, with explicit
abstention ("unknown" / empty candidates) — per PLAN, an unknown is a valid
result and a confident guess is a defect. Responses are stored raw alongside
the parsed labels so every inference stays auditable and re-parseable.
"""

import json
import urllib.error
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .images import model_image
from . import config, model_endpoints

MODEL = config.LOCAL_MODEL

# Triage read (System-1 shape): deliberately small output. Transcription and
# dish/place candidate extraction are a separate selective pass over evidence
# photos (PLAN stage 3), not part of this per-photo read — long generations
# are what makes this stage expensive on local hardware.
SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["sightseeing", "trip", "personal", "food", "unknown"]},
        "evidence_types": {
            "type": "array",
            "items": {"type": "string", "enum": ["dish", "menu", "receipt", "sign", "storefront",
                                                 "interior", "lodging", "landmark", "people",
                                                 "nature", "document", "other"]},
        },
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    },
    "required": ["category", "evidence_types", "confidence"],
}

PROMPT = (
    "You are cataloguing one photo from a personal travel/food history. "
    "Reply with JSON only, matching the schema. Rules: category is the single best fit "
    "(sightseeing = landmark/viewpoint/tourist scene; trip = travel context like transit, hotel, "
    "street abroad; personal = people/everyday life at home; food = dish, meal, menu, receipt, "
    "restaurant food context; unknown = none fits). evidence_types lists what is visibly present. "
    "Leave the list empty rather than guessing."
)


EVIDENCE_ENUM = ["dish", "menu", "receipt", "sign", "storefront", "interior",
                 "lodging", "landmark", "people", "nature", "document", "other"]
_EVIDENCE_HINTS = [
    ("menu", "menu"), ("receipt", "receipt"), ("sign", "sign"), ("storefront", "storefront"),
    ("shop front", "storefront"), ("interior", "interior"), ("indoor", "interior"),
    ("hotel", "lodging"), ("lodging", "lodging"), ("room", "lodging"),
    ("landmark", "landmark"), ("temple", "landmark"), ("shrine", "landmark"), ("castle", "landmark"),
    ("people", "people"), ("person", "people"), ("portrait", "people"), ("selfie", "people"),
    ("nature", "nature"), ("landscape", "nature"), ("mountain", "nature"), ("beach", "nature"),
    ("document", "document"), ("ticket", "document"), ("dish", "dish"), ("food", "dish"),
    ("meal", "dish"), ("plate", "dish"),
]


def normalize_labels(parsed: dict) -> dict:
    """The server's JSON-schema mode does not constrain Glimmer's free-text
    evidence labels; map them onto the closed enum and keep the originals."""
    out = dict(parsed)
    if out.get("category") not in ("sightseeing", "trip", "personal", "food", "unknown"):
        out["category_raw"] = out.get("category")
        out["category"] = "unknown"  # closed set; invented labels (e.g. 'sighting') abstain
    raw_types = parsed.get("evidence_types", [])
    mapped = []
    for item in raw_types:
        low = str(item).lower()
        hit = next((enum for hint, enum in _EVIDENCE_HINTS if hint in low), "other")
        if hit not in mapped:
            mapped.append(hit)
    out["evidence_types"] = mapped
    out["evidence_types_raw"] = raw_types
    return out


def _extract_json(content: str) -> dict:
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in model output")
    return json.loads(content[start : end + 1])


def classify_one(image_path: Path) -> dict:
    target = model_endpoints.endpoint("decision")
    if target.provider == "shisa-de":
        from .decision import client, classify_photo

        with client(target) as decision:
            return classify_photo(decision, image_path, target)
    # reasoning_effort=none is measured to cut this read from ~51 s to ~25 s
    # on text-heavy photos; the template still emits a short reasoning trace.
    body = model_endpoints.structured_body(target,
        [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": model_image(image_path, target)}},
            {"type": "text", "text": PROMPT},
        ]}], 8192, SCHEMA)
    for budget in (8192, 32768):
        body["max_tokens"] = budget
        resp = model_endpoints.chat(target, body, timeout=900)
        choice = resp["choices"][0]
        if choice.get("finish_reason") != "length":
            break
    else:
        raise ValueError("classification exceeded output token budget after retry")
    content = choice["message"]["content"] or ""
    parsed = _extract_json(content)
    if (not isinstance(parsed, dict) or
            not all(key in parsed for key in SCHEMA["required"]) or
            not isinstance(parsed["evidence_types"], list) or
            not all(isinstance(item, str) for item in parsed["evidence_types"]) or
            parsed["confidence"] not in SCHEMA["properties"]["confidence"]["enum"]):
        raise ValueError("invalid classification fields")
    return {"parsed": normalize_labels(parsed), "raw": resp, "content": content}


def classify_all(conn, workers: int = 4, *, pending=None, labeled_only=False) -> dict:
    if workers < 1:
        raise ValueError("workers must be at least 1")
    target = model_endpoints.endpoint("decision")
    target.key()  # fail before queuing the corpus if the credential is missing
    model, checkpoint = target.storage_model, target.checkpoint
    if labeled_only and pending is not None:
        raise ValueError("The evaluation sample is determined by owner category labels")
    role = "comparator" if labeled_only else "production"
    sample = ("JOIN (SELECT DISTINCT media_id FROM labels WHERE source='user' AND field='category') l "
              "ON l.media_id=m.id" if labeled_only else "")
    rows = pending if pending is not None else conn.execute(
        f"""SELECT m.id, m.content_hash FROM media_items m {sample}
           LEFT JOIN classifications c ON c.media_id = m.id AND c.model = ? AND c.checkpoint = ? AND c.role = ?
           WHERE c.id IS NULL ORDER BY m.id""",
        (model, checkpoint, role),
    ).fetchall()

    def work(r):
        try:
            return r["id"], read(config.ANALYSIS_DIR / f"{r['content_hash']}.jpg"), None, False
        except Exception as e:  # keep the run alive; failures are counted and resumable
            lost = isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))
            return r["id"], None, f"{type(e).__name__}: {e}", lost

    done, failed = 0, 0
    from .decision import client, classify_photo

    context = nullcontext()
    if rows and target.provider == "shisa-de":
        context = client(target)
    with context as decision, ThreadPoolExecutor(max_workers=workers) as ex:
        read = classify_one if decision is None else lambda path: classify_photo(decision, path, target)
        for offset in range(0, len(rows), workers):
            unavailable = False
            for media_id, result, err, lost in ex.map(work, rows[offset:offset + workers]):
                if err is not None or result is None:
                    failed += 1
                    unavailable |= lost
                    print(f"media {media_id} failed: {err}", flush=True)
                    continue
                with conn:
                    conn.execute(
                        "INSERT INTO classifications (media_id, model, checkpoint, role, labels_json, raw_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (media_id, model, checkpoint, role,
                         json.dumps(result["parsed"], ensure_ascii=False),
                         json.dumps({"content_text": result.get("content", ""),
                                     "timings": result["raw"].get("timings", {})}, ensure_ascii=False)),
                    )
                done += 1
                if done % 20 == 0:
                    print(f"classified {done}/{len(rows)}", flush=True)
            if unavailable:
                print("Classification stopped: server unavailable. Rerun to resume.", flush=True)
                break
    conn.commit()
    return {"classified": done, "failed": failed, "pending_before": len(rows), "unattempted": len(rows) - done - failed}
