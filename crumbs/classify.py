"""Photo triage using the configured decision model.

The default is local Glimmer. The prompt asks for a
closed category set plus evidence typing and visible text, with explicit
abstention ("unknown" / empty candidates) — per PLAN, an unknown is a valid
result and a confident guess is a defect. Responses are stored raw alongside
the parsed labels so every inference stays auditable and re-parseable.
"""

import json
from contextlib import ExitStack
from functools import partial
from pathlib import Path

from .images import model_image
from . import config, labels, model_batch, model_endpoints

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

CATEGORY_PROMPT = (
    "You are cataloguing one photo from a personal travel/food history. "
    "Reply with JSON only, matching the schema. Rules: category is the single best fit "
    "(sightseeing = landmark/viewpoint/tourist scene; trip = travel context like transit, hotel, "
    "street abroad; personal = people/everyday life at home; food = dish, meal, menu, receipt, "
    "restaurant food context; unknown = none fits). "
)

PROMPT = CATEGORY_PROMPT + "evidence_types lists what is visibly present. Leave the list empty rather than guessing."

LOCAL_PROMPT = CATEGORY_PROMPT + (
    "Choose evidence_types separately from category. Include only clear subjects of the photo. "
    "Use dish for visible food. Use menu, receipt or document when that item is shown as a subject. "
    "Its heading belongs to that item. Use sign for a prominent, legible place or business sign, "
    "including in travel scenes. Use storefront for a clearly shown shopfront. "
    "Other choices are interior, lodging, landmark, people, nature, other. "
    "Ignore incidental background details and inferred objects. Leave the list empty if unsure."
)

SHORT_READ = (
    "Choose a single category and confidence level. Include each visible evidence type at most once. "
    "No transcription or commentary. Keep the JSON short."
)


EVIDENCE_ENUM = list(labels.EVIDENCE)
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


def _request(target, image_url, retry=False):
    # Limit looping local replies while leaving room for the image and prompt.
    if target.local_glimmer_gguf:
        prompt = LOCAL_PROMPT
        budget = 2048 if retry else 1024
        method = "classify-v3-dry-long" if retry else "classify-v3-local"
    else:
        prompt = PROMPT
        budget = 32768 if retry else 8192
        method = "classify-v1-long" if retry else "classify-v1"
    dry = retry and target.local_glimmer_gguf
    body = model_endpoints.structured_body(target,
        [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": image_url}},
            {"type": "text", "text": prompt + " " + SHORT_READ if dry else prompt},
        ]}], budget, SCHEMA)
    if dry:
        body.update(model_endpoints.GLIMMER_DRY)
    return body, method


def classify_one(image_path: Path, *, target=None) -> dict:
    target = target or model_endpoints.endpoint("decision")
    if target.provider == "shisa-de":
        from .decision import client, classify_photo

        with client(target) as decision:
            return classify_photo(decision, image_path, target)
    image_url = model_image(image_path, target)
    for retry in (False, True):
        body, method = _request(target, image_url, retry)
        resp = model_endpoints.chat(target, body, timeout=900)
        choice = resp["choices"][0]
        if not model_endpoints.retryable_length(choice):
            break
    else:
        raise ValueError("classification exceeded output token budget after retry")
    content = model_endpoints.completed_message(choice).get("content") or ""
    parsed = _extract_json(content)
    if (not isinstance(parsed, dict) or
            not all(key in parsed for key in SCHEMA["required"]) or
            not isinstance(parsed["evidence_types"], list) or
            not all(isinstance(item, str) for item in parsed["evidence_types"]) or
            parsed["confidence"] not in SCHEMA["properties"]["confidence"]["enum"]):
        raise ValueError("invalid classification fields")
    return {"parsed": normalize_labels(parsed), "raw": resp, "content": content, "created_by": method}


def classification_targets(conn, *, target=None, labeled_only=False, cue=None):
    """Standalone commands reuse production and comparison rows separately per checkpoint."""
    target = target or model_endpoints.endpoint("decision")
    role = "comparator" if labeled_only else "production"
    sample, params = "", ()
    if cue is not None:
        # Do not include category-only photos, superseded judgments or an unsure answer.
        sample = """JOIN (SELECT media_id FROM labels WHERE value IN ('yes','no') AND id IN
                  (SELECT max(id) FROM labels WHERE source='user' AND field=? GROUP BY media_id)) l
                  ON l.media_id=m.id"""
        params = ("cue:evidence_types." + cue,)
    elif labeled_only:
        sample = """JOIN (SELECT DISTINCT media_id FROM labels WHERE source='user' AND field='category') l
                    ON l.media_id=m.id"""
    return conn.execute(
        f"""SELECT m.id, m.content_hash FROM media_items m {sample}
           LEFT JOIN classifications c ON c.media_id = m.id AND c.model = ? AND c.checkpoint = ? AND c.role = ?
           WHERE c.id IS NULL ORDER BY m.id""",
        (*params, target.storage_model, target.checkpoint, role),
    ).fetchall()


def comparison_pending(conn):
    """Count each alternative selection with the same cache and label rules as the command."""
    target = model_endpoints.endpoint("decision")

    def count(cue=None):
        return len(classification_targets(conn, target=target, labeled_only=True, cue=cue))

    return {"category": count(), "cues": {cue: count(cue) for cue in labels.EVIDENCE}}


def classify_selected(conn, photos) -> dict:
    """Fill missing or explicitly recovered classifications for individual photos."""
    ids = model_batch.selection(photos)
    if not ids:
        raise ValueError("Select individual photos for classification")
    rows = conn.execute("""
        SELECT m.id,m.content_hash,c.id AS decision,c.model,c.labels_json,c.raw_json,c.recovered_prefix
        FROM media_items m LEFT JOIN current_classification c ON c.media_id=m.id
        WHERE m.id IN (SELECT value FROM json_each(?)) ORDER BY m.id
    """, (json.dumps(ids),)).fetchall()
    if len(rows) != len(ids):
        raise ValueError("Unknown photo ID in selection")
    targets = [r for r in rows if r["decision"] is None or r["recovered_prefix"]]
    summary = {"selected": len(rows), "cached": len(rows) - len(targets),
               "recovered_before": sum(r["decision"] is not None for r in targets)}
    if not targets:
        return {**summary, "classified": 0, "failed": 0, "unattempted": 0, "pending_before": 0}
    model = model_endpoints.endpoint("decision").storage_model
    if model != model_endpoints.production_models()[0] or any(
            r["model"] is not None and r["model"] != model for r in targets):
        raise ValueError("Active decisions differ from the writer. Check CRUMBS_PRODUCTION_MODEL before classifying.")
    try:
        stats = model_batch.record(conn, "classify-photos", model, classify_all, workers=1, pending=targets,
                                   expected={r["id"]: r for r in targets})
    except model_batch.Incomplete as exc:
        stats = exc.stats
    return {**summary, **stats}


def classify_all(conn, workers: int = 4, *, pending=None, labeled_only=False, cue=None, run=None, expected=None) -> dict:
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if cue is not None and (not labeled_only or cue not in EVIDENCE_ENUM):
        raise ValueError("Choose a classifier cue for a labeled comparison")
    if labeled_only and pending is not None:
        raise ValueError("The evaluation sample is determined by owner labels")
    servers = model_endpoints.batch_targets("decision")
    model, checkpoint = servers[0].storage_model, servers[0].checkpoint
    role = "comparator" if labeled_only else "production"
    rows = pending if pending is not None else classification_targets(
        conn, target=servers[0], labeled_only=labeled_only, cue=cue)
    if rows:
        for server in servers:
            server.key()

    def eligible(row):
        mid = row["id"]
        if pending is not None:
            latest = conn.execute("SELECT id,labels_json,raw_json FROM current_classification WHERE media_id=?",
                                  (mid,)).fetchone()
            if expected is None:
                return latest is None
            before = expected[mid]
            return tuple(latest or (None, None, None)) == (before["decision"], before["labels_json"], before["raw_json"])
        if labeled_only:
            field = "cue:evidence_types." + cue if cue else "category"
            answer = conn.execute("""SELECT value FROM labels WHERE media_id=? AND source='user' AND field=?
                                     ORDER BY id DESC LIMIT 1""", (mid, field)).fetchone()
            if not answer or (cue and answer[0] not in ("yes", "no")):
                return False
        return not conn.execute("""SELECT 1 FROM classifications WHERE media_id=? AND model=? AND checkpoint=?
                                   AND role=?""", (mid, model, checkpoint, role)).fetchone()

    def save(media_id, result):
        conn.execute(
            "INSERT INTO classifications (media_id, model, checkpoint, role, labels_json, raw_json, created_by, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (media_id, model, checkpoint, role,
             json.dumps(result["parsed"], ensure_ascii=False),
             json.dumps({"content_text": result.get("content", ""),
                         "timings": result["raw"].get("timings", {})}, ensure_ascii=False),
             result.get("created_by"), run.id if run is not None else None),
        )

    with ExitStack() as stack:
        readers = []
        for server in servers:
            if rows and server.provider == "shisa-de":
                from .decision import client, classify_photo

                decision = stack.enter_context(client(server))
                readers.append(partial(classify_photo, decision, target=server))
            else:
                readers.append(partial(classify_one, target=server))
        stats = model_batch.process(conn, rows, workers, readers, save, "classified", run=run, eligible=eligible)
        return {**stats, "pending_before": len(rows)}
