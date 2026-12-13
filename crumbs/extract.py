"""Selective extraction pass (EXT v1): long-form reads only where evidence
is likely — food-category photos and photos whose triage saw evidence types.

Output per photo (stored parsed + raw): full visible-text transcription,
dish candidates (seen vs read), place-name candidates with where the name
appeared, and explicit cannot-determine. The separate candidates stage matches names
against registry places near the photo (signage.py: normalized, specific
names within 500 m); a match creates a `signage-text` PlaceCandidate for
the photo's visit — the first
evidence kind that can promote a candidate beyond GPS proximity, though it
still does not confirm anything by itself.
"""

import json
from functools import partial

from .images import model_image
from . import model_batch, model_endpoints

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

LONG_READ = (
    "For this longer read, transcribe each legible line once, in reading order. Stop at the end of the visible text. "
    "Never repeat a section or fill in unreadable parts. List each distinct candidate only once per basis. Use compact JSON."
)

EVIDENCE_EVIDENCE = {"menu", "receipt", "sign", "storefront", "dish", "document"}


def routes_to_extraction(labels):
    return labels.get("category") == "food" or bool(EVIDENCE_EVIDENCE.intersection(labels.get("evidence_types") or []))


def extraction_targets(conn, *, active=False):
    target = model_endpoints.endpoint("vision")
    existing = ("current_extraction e ON e.media_id=m.id" if active else
                "extractions e ON e.media_id=m.id AND e.model=? AND e.checkpoint=? AND e.role='production'")
    rows = conn.execute(
        f"""SELECT m.id, m.content_hash, m.gps_lat, m.gps_lon, c.labels_json FROM media_items m
           JOIN current_classification c ON c.media_id = m.id
           LEFT JOIN {existing} WHERE e.id IS NULL ORDER BY m.id""",
        () if active else (target.storage_model, target.checkpoint),
    ).fetchall()
    return [r for r in rows if routes_to_extraction(json.loads(r["labels_json"]))]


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


def _request(target, image_url, retry):
    # With a longer budget a dense menu can loop for thousands of tokens.
    # Only our local llama.cpp dialect uses DRY sampling on that second read.
    dry = retry and target.local_glimmer_gguf
    body = model_endpoints.structured_body(target,
        [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": image_url}},
            {"type": "text", "text": PROMPT + " " + LONG_READ if dry else PROMPT},
        ]}], 4096 if retry else 1100, SCHEMA)
    if dry:
        body.update(model_endpoints.GLIMMER_DRY)
        return body, "extract-v2-dry-long"
    if retry:
        body["temperature"] = 0.2
        return body, "extract-v1-long"
    return body, "extract-v1"


def extract_one(image_path, *, target=None) -> dict:
    target = target or model_endpoints.endpoint("vision")
    image_url = model_image(image_path, target)
    retried = False
    while True:
        body, method = _request(target, image_url, retried)
        resp = model_endpoints.chat(target, body, timeout=900)
        choice = resp["choices"][0]
        truncated = model_endpoints.retryable_length(choice)
        # A refusal or a provider error must not trigger another image send.
        content = "" if truncated else model_endpoints.completed_message(choice).get("content") or ""
        try:
            if truncated:
                raise ValueError("extraction exceeded output token budget")
            start, end = content.find("{"), content.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("no complete JSON in extraction output")
            parsed = validate_extraction(json.loads(content[start:end + 1]))
        except ValueError:
            if retried:
                raise
            retried = True
            # Text-heavy evidence can exceed the ordinary read budget. Retry
            # once with more space, never promote a recovered prefix to evidence.
            continue
        return {"parsed": parsed, "content": content, "timings": resp.get("timings", {}), "created_by": method}


def uncertain_reading(data: dict) -> bool:
    """The reader returned clues even though it marked the photo unusable."""
    text = data.get("visible_text")
    return data.get("cannot_determine") is True and bool(
        (isinstance(text, str) and text.strip()) or data.get("dish_candidates") or data.get("place_name_candidates"))


def _selected_batch(conn, stage, targets):
    """Guard both a missing reading and a specific invalid one against concurrent writes."""
    model = model_endpoints.endpoint("vision").storage_model
    if model != model_endpoints.production_models()[1] or any(
            row["model"] is not None and row["model"] != model for row in targets):
        raise ValueError("Active readings differ from the writer. Check CRUMBS_PRODUCTION_MODEL before reading.")
    try:
        return model_batch.record(conn, stage, model, extract_all, workers=1, pending=targets,
                                  expected={row["id"]: row for row in targets})
    except model_batch.Incomplete as exc:
        return exc.stats


def read_selected(conn, photos) -> dict:
    """Read an explicit selection, including photos outside automatic routing."""
    ids = model_batch.selection(photos)
    if not ids:
        raise ValueError("Select individual photos for reading")
    rows = conn.execute("""
        SELECT m.id, m.content_hash, e.id AS reading, e.model, NULL AS data_json
        FROM media_items m LEFT JOIN current_extraction e ON e.media_id=m.id
        WHERE m.id IN (SELECT value FROM json_each(?)) ORDER BY m.id
    """, (json.dumps(ids),)).fetchall()
    if len(rows) != len(ids):
        raise ValueError("Unknown photo ID in selection")
    targets = [row for row in rows if row["reading"] is None]
    stats = _selected_batch(conn, "read-photos", targets) if targets else {
        "extracted": 0, "failed": 0, "unattempted": 0, "targets": 0}
    return {"selected": len(rows), "cached": len(rows) - len(targets), **stats}


def verify(conn, *, reread=False) -> dict:
    """Check the active readings, including older photos outside today's routing."""
    checked = uncertain = 0
    invalid = []
    for row in conn.execute("""
        SELECT m.id, m.content_hash, e.id AS reading, e.model, e.data_json
        FROM current_extraction e JOIN media_items m ON m.id=e.media_id ORDER BY m.id
    """):
        checked += 1
        try:
            data = validate_extraction(json.loads(row["data_json"]))
            uncertain += uncertain_reading(data)
        except (ValueError, TypeError, RecursionError):
            invalid.append(row)
    report: dict = {"checked": checked, "uncertain_before": uncertain,
                    "invalid_before": len(invalid), "remaining": len(invalid)}
    if reread and invalid:
        stats = _selected_batch(conn, "reread-extractions", invalid)
        report["reread"] = stats
        report["remaining"] -= stats["extracted"]
    return report


def extract_all(conn, workers: int = 4, *, pending=None, run=None, expected=None) -> dict:
    if workers < 1:
        raise ValueError("workers must be at least 1")
    servers = model_endpoints.batch_targets("vision")
    targets = pending if pending is not None else extraction_targets(conn)
    if targets:
        for server in servers:
            server.key()

    def eligible(row):
        mid = row["id"]
        if expected is not None:
            # Explicit selections can include skipped photos and invalid readings.
            latest = conn.execute("SELECT id,data_json FROM current_extraction WHERE media_id=?", (mid,)).fetchone()
            before = expected[mid]
            return tuple(latest or (None, None)) == (before["reading"], before["data_json"])
        decision = conn.execute("SELECT labels_json FROM current_classification WHERE media_id=?", (mid,)).fetchone()
        if not decision or not routes_to_extraction(json.loads(decision[0])):
            return False
        if pending is not None:
            return not conn.execute("SELECT 1 FROM current_extraction WHERE media_id=?", (mid,)).fetchone()
        return not conn.execute("""SELECT 1 FROM extractions WHERE media_id=? AND model=? AND checkpoint=?
                                   AND role='production'""", (mid, servers[0].storage_model, servers[0].checkpoint)).fetchone()

    def save(media_id, result):
        conn.execute(
            "INSERT INTO extractions (media_id, model, checkpoint, data_json, raw_text, created_by, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (media_id, servers[0].storage_model, servers[0].checkpoint,
             json.dumps(result["parsed"], ensure_ascii=False), result["content"],
             result.get("created_by"), run.id if run is not None else None),
        )

    readers = [partial(extract_one, target=server) for server in servers]
    stats = model_batch.process(conn, targets, workers, readers, save, "extracted", run=run, eligible=eligible)
    return {**stats, "targets": len(targets)}
