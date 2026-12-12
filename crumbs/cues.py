"""One visual question per photo, independent of category labels and place decisions."""

from collections import Counter, defaultdict
import hmac
import json
from typing import get_args

from . import descriptions, labels, probabilities

# Each option is judged independently. A model null can mean it abstained.
_GROUPS = {
    "evidence_types": ("Classifier cues", labels.EVIDENCE),
    "subjects": ("Subjects", get_args(descriptions.Subject)),
    "text_kinds": ("Text types", get_args(descriptions.TextKind)),
    "transport": ("Transport", get_args(descriptions.Mode)),
    "lodging": ("Lodging details", get_args(descriptions.Lodging)),
    "privacy_cues": ("Privacy cues", get_args(descriptions.Privacy)),
}
for _field in ("meal_cue", "setting", "serving"):
    _annotation = descriptions.Description.model_fields[_field].annotation
    _GROUPS[_field] = (_field.replace("_", " ").capitalize(), get_args(get_args(_annotation)[0]))

OPTIONS = {f"{field}.{value}": f"{group} · {value.replace('_', ' ')}"
           for field, (group, values) in _GROUPS.items() for value in values}
OPTIONS.update({"text_present": "Visible text", "service_number": "Legible flight or train number",
                "dishes_visible": "Identifiable dish in view"})
MODES = ("sample", "stratified", "review")
VERDICTS = ("yes", "no", "unsure")


def _value(data, cue):
    field, _, option = cue.partition(".")
    value = data.get(field)
    if value is None:
        return None
    if option:
        return option in value if isinstance(value, list) else value == option
    return bool(value)


def _readings(conn, cue, ids=None):
    if cue.startswith("evidence_types."):
        sql, args = "SELECT media_id,labels_json FROM current_classification WHERE 1", ()
    else:
        sql = "SELECT media_id,data_json FROM photo_descriptions WHERE model=? AND checkpoint=? AND created_by=?"
        args = descriptions.active_key()
    if ids is not None:
        sql += " AND media_id IN (SELECT value FROM json_each(?))"
        args = (*args, json.dumps(list(ids)))
    for mid, raw in conn.execute(sql, args):
        yield mid, json.loads(raw)


def _stratified(conn, cue):
    """Fixed hash order within strata. Mix blocks so the answer is never displayed."""
    media = conn.execute("SELECT id,content_hash FROM media_items ORDER BY content_hash")
    predictions = {mid: _value(data, cue) for mid, data in _readings(conn, cue)}
    counts, items = Counter(), []
    for mid, digest in media:
        if mid not in predictions:
            continue
        decision = predictions[mid]
        items.append((counts[decision] // 5, mid, digest))
        counts[decision] += 1
    # Python's stable sort preserves hash order within each block of up to
    # five positives, five negatives and five abstentions.
    items.sort(key=lambda item: item[0])
    return [(mid, digest) for _, mid, digest in items]


def _next(conn, cue, mode, known, after):
    changed = "Sample changed. Restart this cue."
    if mode == "stratified":
        choices = _stratified(conn, cue)
        reviewed = sum(mid in known for mid, _ in choices)
        seen = after is None
        for mid, digest in choices:
            if seen and mid not in known:
                return len(choices), reviewed, (mid, digest)
            seen |= mid == after
        if not seen:
            raise LookupError(changed)
        return len(choices), reviewed, None

    # Seek directly into the content hash index, even late in a large sample.
    last = ""
    if after is not None:
        row = conn.execute("SELECT content_hash FROM media_items WHERE id=?", (after,)).fetchone()
        if not row or (mode == "review" and after not in known):
            raise LookupError(changed)
        last = row[0]
    review = mode == "review"
    total = len(known) if review else conn.execute("SELECT count(*) FROM media_items").fetchone()[0]
    select = "IN" if review else "NOT IN"
    photo = conn.execute(f"""SELECT id,content_hash FROM media_items
        WHERE content_hash>? AND id {select} (SELECT value FROM json_each(?))
        ORDER BY content_hash LIMIT 1""", (last, json.dumps(list(known)))).fetchone()
    return total, len(known), photo


def _ticket(conn, mid, digest, cue, mode, revision):
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    payload = json.dumps([mid, digest, cue, mode, revision]).encode()
    return hmac.digest(secret, b"cue-answer:" + payload, "sha256").hex()


def _latest(conn, cue=None):
    lookup = "field=?" if cue else "field GLOB 'cue:*'"
    return conn.execute(f"""SELECT media_id,substr(field,5),id,value,method FROM labels WHERE id IN (
        SELECT max(id) FROM labels WHERE source='user' AND {lookup} GROUP BY media_id,field)""",
                        ("cue:" + cue,) if cue else ())


def form(conn, cue, mode, after=None):
    if cue not in OPTIONS or mode not in MODES:
        raise ValueError("Choose a known cue and sample.")
    conn.execute("SAVEPOINT cue_form")
    try:
        known = {m: (rev, value) for m, _, rev, value, _ in _latest(conn, cue)}
        available, reviewed, photo = _next(conn, cue, mode, known, after)
        item = None
        if photo:
            mid, digest = photo
            revision, verdict = known.get(mid, (0, None))
            item = {"media_id": mid, "revision": revision, "verdict": verdict,
                    "ticket": _ticket(conn, mid, digest, cue, mode, revision)}
        return {"cue": cue, "mode": mode, "options": OPTIONS, "available": available, "reviewed": reviewed, "item": item}
    finally:
        conn.execute("RELEASE cue_form")


def save(conn, mid, *, cue, mode, revision, verdict, ticket):
    if (cue not in OPTIONS or mode not in MODES or verdict not in VERDICTS
            or type(revision) is not int or revision < 0 or not isinstance(ticket, str) or not ticket.isascii()):
        raise ValueError("Invalid cue answer")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        photo = conn.execute("SELECT content_hash FROM media_items WHERE id=?", (mid,)).fetchone()
        field = "cue:" + cue
        current = conn.execute("SELECT COALESCE(max(id),0) FROM labels WHERE media_id=? AND source='user' AND field=?",
                               (mid, field)).fetchone()[0]
        if (not photo or current != revision or (mode == "review") != bool(current)
                or not hmac.compare_digest(ticket, _ticket(conn, mid, photo[0], cue, mode, revision))):
            raise labels.StaleLabel
        row = conn.execute("INSERT INTO labels(media_id,field,value,source,method) VALUES (?,?,?,'user',?)",
                           (mid, field, verdict, mode))
        return {"ok": True, "revision": row.lastrowid}


def _stats(cue, truth, readings):
    counts = Counter()
    scores = []
    for mid, verdict in truth.items():
        if verdict == "unsure":
            counts["unsure"] += 1
            continue
        positive = verdict == "yes"
        if mid not in readings:
            counts["missing"] += 1
            continue
        data = readings[mid]
        predicted = _value(data, cue)
        if predicted is None:
            counts["abstained"] += 1
            continue
        counts[("tp" if positive else "fp") if predicted else ("fn" if positive else "tn")] += 1
        if cue.startswith("evidence_types."):
            p = (data.get("evidence_probs") or {}).get(cue.partition(".")[2])
            if isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1:
                scores.append((p, int(positive)))
    decisions = sum(counts[k] for k in ("tp", "tn", "fp", "fn"))
    judged = len(truth) - counts["unsure"]

    def ratio(a, b):
        return round(a / b, 3) if b else None

    return {"judged": judged, "decisions": decisions, "coverage": ratio(decisions, judged),
            **{k: counts[k] for k in ("tp", "tn", "fp", "fn", "missing", "abstained", "unsure")},
            "accuracy_when_decided": ratio(counts["tp"] + counts["tn"], decisions),
            "precision": ratio(counts["tp"], counts["tp"] + counts["fp"]),
            "recall_when_decided": ratio(counts["tp"], counts["tp"] + counts["fn"]),
            **({"probability": probabilities.binary(scores, judged)} if scores else {})}


def judgments(conn):
    groups = defaultdict(lambda: defaultdict(dict))
    for mid, cue, _, verdict, method in _latest(conn):
        if cue in OPTIONS and method in MODES and verdict in VERDICTS:
            groups[cue][method][mid] = verdict
    return groups


def report(conn):
    result = {}
    for cue, methods in sorted(judgments(conn).items()):
        readings = dict(_readings(conn, cue, {m for group in methods.values() for m in group}))
        result[cue] = {mode: _stats(cue, truth, readings) for mode, truth in methods.items()}
    return result


def compare(conn, groups, classifiers, shared_fields):
    """Only compare runs that asked this question on the same reviewed photos."""
    descriptions_by_run = defaultdict(dict)
    ids = {mid for cue, methods in groups.items() if not cue.startswith("evidence_types.")
           for group in methods.values() for mid in group}
    if ids:
        for mid, model, checkpoint, version, raw in conn.execute(
                """SELECT media_id,model,checkpoint,created_by,data_json FROM photo_descriptions
                   WHERE media_id IN (SELECT value FROM json_each(?)) ORDER BY id""", (json.dumps(list(ids)),)):
            descriptions_by_run[model, checkpoint, version][mid] = json.loads(raw)
    result = {}
    for cue, methods in sorted(groups.items()):
        field, _, option = cue.partition(".")
        if field == "evidence_types":
            # Legacy JSONL exports don't establish support for the newer options.
            candidates = {}
            for (name, checkpoint, role), rows in classifiers.items():
                if role == "file" and option not in shared_fields:
                    rows = {m: r for m, r in rows.items() if option in r.get("evidence_probs", {})}
                candidates[name, checkpoint, role, None] = rows
        else:
            candidates = {(name, checkpoint, "description", version): rows
                          for (name, checkpoint, version), rows in descriptions_by_run.items()}
        result[cue] = {}
        for method, truth in methods.items():
            eligible = {key: rows for key, rows in candidates.items() if not truth.keys().isdisjoint(rows)}
            shared = set(truth).intersection(*eligible.values()) if eligible else set()
            common = {m: truth[m] for m in shared}
            runs = []
            for (name, checkpoint, role, version), rows in eligible.items():
                runs.append({"model": name, "checkpoint": checkpoint, "role": role,
                             **({"created_by": version} if version else {}),
                             "all": _stats(cue, truth, rows), "common": _stats(cue, common, rows)})
            result[cue][method] = {"answers": len(truth), "common_answers": len(shared), "runs": runs}
    return result
