"""Scoring (DAT-06 v1): labels vs model output.

Reads the append-only `labels` table (human, source='user') and the latest
classification per photo, and reports: category confusion, accuracy with
abstention treated explicitly (model 'unknown' is scored as abstention, not
silently as an error class), and dish-label recall against extraction
output. Emits JSON so numbers can flow into reports without hand-typing.

Label taxonomy v2 (2026-11-01): humans label category as one of
sightseeing/trip/personal/food/other ('other' = known content that fits
no category; 'unknown' remains the model's abstention word, never a human
label), plus any number of evidence labels (dish/menu/receipt/sign/...,
extensible as labelers add new ones). A re-label starts a new pass for a
photo: the latest category wins and dish/evidence sets reset with it.
"""

import json
from collections import Counter, defaultdict
from pathlib import Path

from . import labels as owner_labels, probabilities


def latest_labels(conn) -> dict:
    labels = conn.execute(
        "SELECT media_id, field, value FROM labels WHERE source = 'user' AND field NOT GLOB 'cue:*' ORDER BY id"
    ).fetchall()
    by_media: dict[int, dict] = {}
    for media_id, field, value in labels:
        entry = by_media.setdefault(media_id, {})
        if field == "category":
            entry["category"] = [value]
            entry.pop("dish", None)  # a re-label starts a fresh pass:
            entry.pop("evidence", None)  # earlier sets do not leak into it
            entry.pop("evidence_reviewed", None)
            entry.pop("place", None)
            entry.pop("visible_name", None)
        else:
            entry.setdefault(field, []).append(value)

    return by_media


def _ratio(a, b):
    return round(a / b, 3) if b else None


def _methods(conn):
    return dict(conn.execute(
        """SELECT media_id,coalesce(method,'unrecorded') FROM labels WHERE id IN (
           SELECT max(id) FROM labels WHERE source='user' AND field='category' GROUP BY media_id)"""
    ))


def name_readings(truth, predictions):
    """Only explicit visible-name judgments count. Missing reads never earn abstention credit."""
    from .names import is_cjk, normalize

    expected = sum(bool(v) for v in truth.values())
    hits = transcribed = absent = guessed = missing = 0
    for key, value in truth.items():
        data = predictions.get(key)
        if data is None:
            missing += 1
            continue
        candidates = {normalize(p["name"]) for p in data.get("place_name_candidates", [])} - {""}
        if value:
            target = normalize(value)
            hits += target in candidates
            text = normalize(data.get("visible_text", ""))
            if any(is_cjk(ch) for ch in target):
                transcribed += target in text
            else:
                transcribed += f" {target} " in f" {text} "
        else:
            absent += not candidates
            guessed += bool(candidates)
    negatives = len(truth) - expected
    return {"labeled": len(truth), "missing": missing, "present": expected, "absent": negatives,
            "name_hits": hits, "name_recall": _ratio(hits, expected),
            "transcribed": transcribed, "transcription_recall": _ratio(transcribed, expected),
            "balanced_recall": round((hits / expected + absent / negatives) / 2, 3) if expected and negatives else None,
            "correct_abstentions": absent, "spurious_names": guessed, "abstention_recall": _ratio(absent, negatives)}


def _category(truth, predictions):
    """Report missing reads separately. Both unknowns and missing positives
    are false negatives for a router that only routes a positive decision."""
    confusion = Counter((target, predictions.get(mid) or "missing") for mid, target in truth.items())
    abstained = sum(n for (_, p), n in confusion.items() if p == "unknown")
    missing = sum(n for (_, p), n in confusion.items() if p == "missing")
    decided = len(truth) - abstained - missing
    correct = sum(n for (t, p), n in confusion.items() if t == p and p not in ("missing", "unknown"))
    tp = confusion[("food", "food")]
    positives = sum(t == "food" for t in truth.values())
    routed = sum(n for (_, p), n in confusion.items() if p == "food")
    return {
        "accuracy_all": _ratio(correct, len(truth)), "accuracy_when_decided": _ratio(correct, decided),
        "decided": decided, "abstentions_on_labeled": abstained, "missing": missing,
        "food": {"tp": tp, "fp": routed - tp, "fn": positives - tp,
                 "precision": _ratio(tp, routed), "recall": _ratio(tp, positives),
                 "f1": _ratio(2 * tp, routed + positives)},
        "confusion": {f"{t}->{p}": n for (t, p), n in sorted(confusion.items())},
    }


def evidence_scores(by_media, predictions, vocabulary=owner_labels.EVIDENCE):
    """Recall uses all marked positives. Precision requires an explicit review of absences."""
    counts = defaultdict(Counter)
    raw = defaultdict(list)
    labeled = complete = 0
    for mid, labels in by_media.items():
        positive = set(labels.get("evidence", [])) & set(vocabulary)
        reviewed = set(json.loads(labels["evidence_reviewed"][-1])) if labels.get("evidence_reviewed") else set()
        reviewed.intersection_update(vocabulary)
        if not (positive or reviewed):
            continue
        labeled += 1
        complete += int(set(vocabulary) <= reviewed)
        prediction = predictions.get(mid, {})
        selected = prediction.get("evidence_types")
        scores = prediction.get("evidence_probs") or {}
        for key in vocabulary:
            actual = key in positive
            matched = isinstance(selected, list) and key in selected
            if actual:
                counts[key]["positive"] += 1
                counts[key]["hit"] += int(matched)
                counts[key]["missing"] += int(selected is None)
            if key in reviewed:
                counts[key]["reviewed"] += 1
                if isinstance(selected, list):
                    counts[key][("tp" if actual else "fp") if matched else ("fn" if actual else "tn")] += 1
                if key in scores and type(scores[key]) in (int, float) and 0 <= scores[key] <= 1:
                    raw[key].append((scores[key], int(actual)))

    def summarize(c):
        return {"positives": c["positive"], "found": c["hit"], "missing_on_positive": c["missing"],
                "recall": _ratio(c["hit"], c["positive"]),
                "reviewed": c["reviewed"], "precision": _ratio(c["tp"], c["tp"] + c["fp"]),
                "reviewed_confusion": {k: c[k] for k in ("tp", "fn", "fp", "tn")}}

    total = sum(counts.values(), Counter())
    per_label = {key: summarize(c) | ({"probability": probabilities.binary(raw[key], c["reviewed"])}
                                   if raw[key] else {}) for key, c in sorted(counts.items())}
    return {"labeled_media": labeled, "complete_media": complete, **summarize(total), "per_label": per_label}


def score_all(conn) -> dict:
    from . import cues

    by_media = latest_labels(conn)
    cat_labels = {m: v["category"][0] for m, v in by_media.items() if "category" in v}
    report: dict = {"labeled_media": len(by_media), "category_labels": len(cat_labels), "cue_checks": cues.report(conn)}
    if not cat_labels:
        report["note"] = (
            "No user category labels yet. Label the food + unknown slice in `crumbs label` "
            "(~50-100 items) and this command produces the confusion table."
        )
        return report

    methods = _methods(conn)
    predicted, confidence, decisions = {}, {}, {}
    for mid, raw in conn.execute(
        "SELECT media_id,labels_json FROM current_classification "
        "WHERE media_id IN (SELECT media_id FROM labels WHERE source='user')"
    ):
        decisions[mid] = data = json.loads(raw)
        predicted[mid] = data.get("category")
        level = data.get("confidence")
        confidence[mid] = level if level in ("high", "medium", "low") else "unspecified"
    report["category"] = _category(cat_labels, predicted)
    visible = {m: v["visible_name"][-1] for m, v in by_media.items() if "visible_name" in v}
    readings = {m: json.loads(value) for m, value in conn.execute(
        """SELECT media_id,data_json FROM current_extraction WHERE media_id IN
           (SELECT media_id FROM labels WHERE source='user' AND field='visible_name')""")}
    report["visible_names"] = name_readings(visible, readings)
    report["by_method"] = {}
    for method in sorted(set(methods.values())):
        truth = {m: t for m, t in cat_labels.items() if methods[m] == method}
        buckets = {}
        for level in ("high", "medium", "low", "unspecified"):
            group = [m for m in truth if confidence.get(m) == level and predicted[m] not in (None, "unknown")]
            if group:
                buckets[level] = {"decided": len(group), "accuracy": _ratio(
                    sum(predicted[m] == truth[m] for m in group), len(group))}
        report["by_method"][method] = {"labeled": len(truth), "confidence": buckets, **_category(truth, predicted)}
        report["by_method"][method]["visible_names"] = name_readings(
            {mid: name for mid, name in visible.items() if mid in truth}, readings)

        report["by_method"][method]["evidence"] = evidence_scores({m: by_media[m] for m in truth}, decisions)
    report["evidence"] = evidence_scores(by_media, decisions)

    dish_truth = {m: [x.lower() for x in v["dish"]] for m, v in by_media.items() if "dish" in v}
    if dish_truth:
        hits = checked = 0
        for media_id, truths in dish_truth.items():
            row = conn.execute(
                "SELECT data_json FROM current_extraction WHERE media_id = ?", (media_id,)
            ).fetchone()
            got = []
            if row:
                got = [d["name"].lower() for d in json.loads(row[0]).get("dish_candidates", [])]
            for t in truths:
                checked += 1
                if any(g and t and (t in g or g in t) for g in got):
                    hits += 1
        report["dishes"] = {"labeled_dishes": checked, "found_in_extraction": hits,
                            "recall": round(hits / checked, 3) if checked else None}
    return report


# These eight questions were asked in the historical Shisa runs. Do not
# interpret the four later options as negative predictions by those runs.
SHARED_EVIDENCE = ("dish", "menu", "receipt", "sign", "storefront", "interior", "lodging", "landmark")


def marked_targets(truth):
    from .extract import EVIDENCE_EVIDENCE

    shared_triggers = EVIDENCE_EVIDENCE.intersection(SHARED_EVIDENCE)
    return {mid for mid, labels in truth.items() if "food" in labels.get("category", [])
            or shared_triggers.intersection(labels.get("evidence", []))}


def _routing(truth, active, categories, cues, cached):
    """Compare eligibility and remaining reads with the current vision model."""
    from .extract import routes_to_extraction

    photos = truth.keys() & active.keys()
    marked = photos & marked_targets(truth)
    current = {mid for mid in photos if routes_to_extraction(active[mid])}
    proposed = {mid for mid in photos if routes_to_extraction(
        {"category": categories[mid], "evidence_types": cues[mid]["evidence_types"]})}

    choices = {"active": current, "candidate": proposed, "added": proposed - current,
               "lost": current - proposed, "union": current | proposed}
    eligible = {"photos": len(photos), "marked": len(marked), **{
        name: {"photos": len(group), "marked": len(group & marked)} for name, group in choices.items()}}

    # A document can require a real read even when a historical comparator
    # never asked that question. Keep the shared-cue benchmark above intact.
    targets = {mid for mid in photos if routes_to_extraction(
        {"category": truth[mid]["category"][0], "evidence_types": truth[mid].get("evidence")})}

    def counts(group):
        return {"photos": len(group), "targets": len(group & targets)}

    remaining = {"cached": counts(photos & cached), "unread": counts(photos - cached),
                 **{name: counts(group - cached) for name, group in choices.items()}}
    return eligible, remaining


def _file_evidence(row):
    data = row if "evidence_types" in row else row.get("parsed") or {}
    if "evidence_types" in data:
        selected = data["evidence_types"]
    elif "evidence" in row:
        # Historical DE results include scores for selected labels only.
        # Below-threshold scores are missing, so never calibrate this list.
        if not isinstance(row["evidence"], list):
            raise ValueError
        selected = [item["label"] for item in row["evidence"]]
    else:
        return None
    if not isinstance(selected, list) or not all(isinstance(t, str) and t in owner_labels.EVIDENCE for t in selected):
        raise ValueError
    result: dict = {"evidence_types": sorted(set(selected))}
    if "evidence_types" in data and "evidence_probs" in data:
        probs = data["evidence_probs"]
        if (not isinstance(probs, dict) or set(probs) != set(owner_labels.EVIDENCE)
                or any(type(p) not in (int, float) or not 0 <= p <= 1 for p in probs.values())):
            raise ValueError
        result["evidence_probs"] = probs
    return result


def _from_file(path, by_hash):
    """Historical JSONL classifiers identify analysis JPEGs by content hash.
    Only use the stem for the join. Never open any path named by a record."""
    predictions, scores, evidence = {}, {}, {}
    with Path(path).expanduser().open(encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                mid = by_hash.get(Path(row["file"]).stem)
                if mid is None:
                    continue
                value = row.get("category") or row.get("pred") or (row.get("parsed") or {}).get("category")
                if value is None and row.get("error"):
                    continue
                if value not in ("food", "trip", "sightseeing", "personal", "other", "unknown"):
                    raise ValueError
                source = row if "category_probs" in row else row.get("parsed") or {}
                if "category_probs" in source:
                    dist = probabilities.distribution(source["category_probs"])
                    if value not in dist or mid in scores and scores[mid] != dist:
                        raise ValueError
                    scores[mid] = dist
                cues = _file_evidence(row)
                if cues is not None:
                    if mid in evidence and evidence[mid] != cues:
                        raise ValueError
                    evidence[mid] = cues
            except (TypeError, AttributeError, KeyError, ValueError):
                raise ValueError(f"Invalid comparison row on line {i}") from None
            if mid in predictions and predictions[mid] != value:
                raise ValueError(f"Conflicting predictions for one photo on line {i}")
            predictions[mid] = value
    if not predictions:
        raise ValueError("No predictions matched labeled photos in this store")
    return predictions, scores, evidence


def compare_models(conn, files=()):
    """Evaluate saved reads on the same photos without touching model selection."""
    conn.execute("SAVEPOINT compare_models")
    try:
        return _compare_models(conn, files)
    finally:
        conn.execute("RELEASE compare_models")


def saved_decisions(conn, files, media_ids):
    return _decisions(conn, files, media_ids)[:3]


def _decisions(conn, files, media_ids):
    requested = json.dumps(sorted(media_ids))
    models = defaultdict(dict)
    scores = defaultdict(dict)
    evidence = defaultdict(dict)
    methods = defaultdict(dict)
    for mid, model, checkpoint, role, raw, method in conn.execute(
            """SELECT media_id,model,checkpoint,role,labels_json,created_by
               FROM classifications WHERE media_id IN
               (SELECT value FROM json_each(?)) ORDER BY id""", (requested,)):
        # Keep production and comparator passes distinct even for the same checkpoint.
        data = json.loads(raw)
        if label := data.get("category"):
            models[model, checkpoint, role][mid] = label
            methods[model, checkpoint, role][mid] = method or "unrecorded"
            if "category_probs" in data:
                dist = probabilities.distribution(data["category_probs"])
                if label not in dist:
                    raise ValueError("Selected category missing from category probabilities")
                scores[model, checkpoint, role][mid] = dist
            else:
                scores[model, checkpoint, role].pop(mid, None)
            if isinstance(data.get("evidence_types"), list):
                evidence[model, checkpoint, role][mid] = data
            else:
                evidence[model, checkpoint, role].pop(mid, None)
    # Some historical category-only importers wrote an empty placeholder array.
    # Require a recorded decision signal before counting it as all-negative.
    evidence = {k: rows for k, rows in evidence.items()
                if any(r["evidence_types"] or "evidence_types_raw" in r or r.get("evidence_probs") for r in rows.values())}
    if files:
        by_hash = dict(conn.execute("SELECT content_hash,id FROM media_items WHERE id IN "
                                    "(SELECT value FROM json_each(?))", (requested,)))
        for spec in files:
            name, _, path = spec.partition("=")
            if not name or not path or (name, None, "file") in models:
                raise ValueError("Use a distinct NAME=FILE for each comparison JSONL")
            key = (name, None, "file")
            models[key], scores[key], cues = _from_file(path, by_hash)
            if cues:
                evidence[key] = cues
    return models, scores, evidence, methods


def _compare_models(conn, files):
    from . import cues as cue_checks

    annotations = latest_labels(conn)
    truth = {m: v["category"][0] for m, v in annotations.items() if "category" in v}
    groups = cue_checks.judgments(conn)
    cue_ids = {m for cue, methods in groups.items() if cue.startswith("evidence_types.")
               for group in methods.values() for m in group}
    models, scores, evidence, versions = _decisions(conn, files, set(truth) | cue_ids)
    # A cue-only run cannot shrink the comparison set for category labels.
    cue_metrics = cue_checks.compare(conn, groups, evidence, SHARED_EVIDENCE)
    models = {k: rows for k, rows in models.items() if not truth.keys().isdisjoint(rows)}
    scores = {k: rows for k, rows in scores.items() if not truth.keys().isdisjoint(rows)}
    evidence = {k: rows for k, rows in evidence.items() if not truth.keys().isdisjoint(rows)}
    common = set(truth).intersection(*models.values()) if models else set()
    shared = {m: truth[m] for m in common}
    methods = _methods(conn)
    sample = {m: truth[m] for m in truth if methods[m] == "sample"}

    def stats(target, output):
        values = _category(target, output)
        del values["confusion"]
        return values

    # A hard-label-only comparator cannot constrain the shared probability slice.
    scored = [s for s in scores.values() if s]
    overlap = set(truth).intersection(*scored) if scored else set()
    shared_scores = {m: truth[m] for m in overlap}
    common_cues = set(truth).intersection(*evidence.values()) if evidence else set()
    reviewed = {m: annotations[m] for m in common_cues}
    sample_reviews = {m: reviewed[m] for m in sample if m in reviewed}
    active, cached = {}, set()
    for mid, data, reading in conn.execute(
        """SELECT c.media_id,c.labels_json,e.id FROM current_classification c
           LEFT JOIN current_extraction e ON e.media_id=c.media_id
           WHERE c.media_id IN (SELECT value FROM json_each(?))""", (json.dumps(list(common_cues)),)):
        active[mid] = json.loads(data)
        if reading is not None:
            cached.add(mid)
    runs = []
    for key, output in models.items():
        name, checkpoint, role = key
        run = {"model": name, "checkpoint": checkpoint, "role": role,
               "all": stats(truth, output), "common": stats(shared, output),
               **({"sample": stats(sample, output)} if sample else {})}
        if key in versions:
            # A new prompt can share a checkpoint with previously cached decisions.
            run["decision_methods"] = {
                group: dict(Counter(versions[key][mid] for mid in ids if mid in versions[key]))
                for group, ids in (("all", truth), ("common", shared), ("sample", sample)) if group in run}
        if values := scores.get(key):
            run["food_probability"] = {"all": probabilities.food_scores(truth, values),
                                       "common": probabilities.food_scores(shared_scores, values),
                                       **({"sample": probabilities.food_scores(sample, values)} if sample else {})}
        if key in evidence:
            run["common_evidence"] = evidence_scores(reviewed, evidence[key], SHARED_EVIDENCE)
            run["routing"], run["incremental_reads"] = _routing(reviewed, active, output, evidence[key], cached)
            if sample_reviews:
                run["sample_evidence"] = evidence_scores(sample_reviews, evidence[key], SHARED_EVIDENCE)
                run["sample_routing"], run["sample_incremental_reads"] = _routing(
                    sample_reviews, active, output, evidence[key], cached)
        runs.append(run)
    return {"labeled": len(truth), "food": sum(t == "food" for t in truth.values()),
            "cue_checks": cue_metrics,
            "evidence_fields": list(SHARED_EVIDENCE), "common_evidence_photos": len(reviewed),
            "common": len(common), "common_food": sum(t == "food" for t in shared.values()),
            "sample": len(sample), "sample_food": sum(t == "food" for t in sample.values()), "runs": runs}
