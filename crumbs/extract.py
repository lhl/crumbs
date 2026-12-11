"""Selective extraction pass (EXT v1): long-form reads only where evidence
is likely — food-category photos and photos whose triage saw evidence types.

Output per photo (stored parsed + raw): full visible-text transcription,
dish candidates (seen vs read), place-name candidates with where the name
appeared, and explicit cannot-determine. Place names are then matched
against registry places near the photo (signage.py: normalized, specific
names within 500 m); a match creates a `signage-text` PlaceCandidate for
the photo's visit — the first
evidence kind that can promote a candidate beyond GPS proximity, though it
still does not confirm anything by itself.
"""

import base64
import json
import urllib.error
from concurrent.futures import ThreadPoolExecutor

from . import config, model_endpoints

SCHEMA = {
    "type": "object",
    "properties": {
        "visible_text": {"type": "string"},
        "dish_candidates": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "basis": {"type": "string", "enum": ["seen", "read_on_menu", "read_on_receipt"]}},
            "required": ["name", "basis"]}},
        "place_name_candidates": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "basis": {"type": "string", "enum": ["signage", "menu", "receipt", "other_text"]}},
            "required": ["name", "basis"]}},
        "cannot_determine": {"type": "boolean"},
    },
    "required": ["visible_text", "dish_candidates", "place_name_candidates", "cannot_determine"],
}

PROMPT = (
    "Extract evidence from this photo for a food/travel history. JSON only, matching the schema. "
    "visible_text: transcribe ALL legible text exactly (menus, signs, receipts, labels), preserving "
    "the original language; empty string if none. dish_candidates: dishes you can see plated or read "
    "named on a menu/receipt, with basis. place_name_candidates: business/place names that appear as "
    "TEXT in the image (signage, menu header, receipt header) with basis — never guess a place from "
    "what the food looks like. cannot_determine: true when the image holds no usable evidence."
)

EVIDENCE_EVIDENCE = {"menu", "receipt", "sign", "storefront", "dish", "document"}


def extraction_targets(conn):
    triage_model = model_endpoints.production_models()[0]
    target = model_endpoints.endpoint("vision")
    rows = conn.execute(
        """SELECT DISTINCT m.id, m.content_hash, m.gps_lat, m.gps_lon FROM media_items m
           JOIN classifications c ON c.media_id = m.id AND c.model = ?
           LEFT JOIN extractions e ON e.media_id = m.id AND e.model = ? AND e.checkpoint = ?
           WHERE e.id IS NULL ORDER BY m.id""",
        (triage_model, target.storage_model, target.checkpoint),
    ).fetchall()
    out = []
    for r in rows:
        (lj,) = conn.execute(
            "SELECT labels_json FROM classifications WHERE media_id = ? AND model = ? ORDER BY id DESC LIMIT 1",
            (r["id"], triage_model),
        ).fetchone()
        labels = json.loads(lj)
        ev = set(labels.get("evidence_types", []))
        if labels.get("category") == "food" or ev & EVIDENCE_EVIDENCE:
            out.append(r)
    return out


def validate_extraction(parsed) -> dict:
    """Reject malformed fields before they can become place/dish evidence."""
    if not isinstance(parsed, dict) or not all(key in parsed for key in SCHEMA["required"]):
        raise ValueError("extraction is missing required fields")
    if not isinstance(parsed["visible_text"], str) or not isinstance(parsed["cannot_determine"], bool):
        raise ValueError("invalid extraction text or abstention type")
    for field in ("dish_candidates", "place_name_candidates"):
        candidates = parsed[field]
        allowed = SCHEMA["properties"][field]["items"]["properties"]["basis"]["enum"]
        if not isinstance(candidates, list) or any(
            not isinstance(c, dict) or not isinstance(c.get("name"), str) or c.get("basis") not in allowed
            for c in candidates
        ):
            raise ValueError(f"invalid extraction field: {field}")
    return parsed


def extract_one(image_path) -> dict:
    b64 = base64.b64encode(image_path.read_bytes()).decode()
    target = model_endpoints.endpoint("vision")
    body = model_endpoints.structured_body(target,
        [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            {"type": "text", "text": PROMPT},
        ]}], 1100, SCHEMA)
    for attempt in range(2):
        resp = model_endpoints.chat(target, body, timeout=900)
        choice = resp["choices"][0]
        content = choice["message"]["content"] or ""
        start, end = content.find("{"), content.rfind("}")
        try:
            if choice.get("finish_reason") == "length":
                raise ValueError("extraction exceeded output token budget")
            if start < 0 or end <= start:
                raise ValueError("no complete JSON in extraction output")
            parsed = validate_extraction(json.loads(content[start:end + 1]))
        except ValueError:
            if attempt:
                raise
            # Text-heavy evidence can exceed the ordinary read budget. Retry
            # once with more space, never promote a recovered prefix to evidence.
            body["max_tokens"] = 4096
            body["temperature"] = 0.2
            continue
        return {"parsed": parsed, "content": content, "timings": resp.get("timings", {})}


def match_place_names(conn) -> dict:
    """Sign-text matches for new extractions, projected onto the current
    visits (signage.py; also rebuilt offline by `crumbs candidates`)."""
    from . import signage

    with conn:
        stats = signage.match_photos(conn)
        stats["signage_candidates"] = signage.project_onto_visits(conn)
    return stats


def extract_all(conn, workers: int = 4) -> dict:
    if workers < 1:
        raise ValueError("workers must be at least 1")
    target = model_endpoints.endpoint("vision")
    target.key()
    targets = extraction_targets(conn)
    done = failed = 0

    def work(r):
        try:
            result = extract_one(config.ANALYSIS_DIR / f"{r['content_hash']}.jpg")
            return r["id"], result, None, False
        except Exception as e:
            unavailable = isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))
            return r["id"], None, f"{type(e).__name__}: {e}", unavailable

    with ThreadPoolExecutor(max_workers=workers) as pool:
        # Bound queued requests: a lost server must not fail the entire corpus.
        for offset in range(0, len(targets), workers):
            unavailable = False
            for media_id, result, error, lost_server in pool.map(work, targets[offset:offset + workers]):
                if error is not None:
                    failed += 1
                    unavailable |= lost_server
                    print(f"media {media_id} failed: {error}", flush=True)
                    continue
                # Never keep a write transaction open while waiting for a model.
                with conn:
                    conn.execute(
                        "INSERT INTO extractions (media_id, model, checkpoint, data_json, raw_text) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (media_id, target.storage_model, target.checkpoint,
                         json.dumps(result["parsed"], ensure_ascii=False), result["content"]),
                    )
                done += 1
                if done % 20 == 0:
                    print(f"extracted {done}/{len(targets)}", flush=True)
            if unavailable:
                print("Extraction stopped: model server unavailable; rerun to resume.", flush=True)
                break
    matched = match_place_names(conn)
    return {"extracted": done, "failed": failed, "targets": len(targets),
            "unattempted": len(targets) - done - failed, **matched}
