"""Simulate extra extraction work from saved boxes and classifier agreement, offline."""
from collections import defaultdict
import json

from . import extract, regions, score


THRESHOLDS = (0.0, 0.7, 0.8, 0.9)


def evaluate(conn, files=()):
    conn.execute("SAVEPOINT region_evaluation")
    try:
        return _evaluate(conn, files)
    finally:
        conn.execute("RELEASE region_evaluation")


def _evaluate(conn, files):
    tested, detected, boxes = defaultdict(set), defaultdict(set), defaultdict(dict)
    scanned = set()
    for mid, raw in conn.execute("SELECT media_id,prompts_json FROM region_scans WHERE model=?", (regions.MODEL,)):
        scanned.add(mid)
        for prompt, result in json.loads(raw).items():
            tested[prompt].add(mid)
            if result["n"]:
                detected[prompt].add(mid)
    for mid, prompt, confidence in conn.execute(
            "SELECT media_id,prompt,score FROM current_regions WHERE model=?", (regions.MODEL,)):
        boxes[prompt][mid] = confidence
    prompts = {key: {"scanned": len(tested[key]), "no_detection": len(tested[key] - detected[key]),
                     "unusable": len(detected[key] - boxes[key].keys()), "usable": len(boxes[key])}
               for key in sorted(regions.PROMPTS)}
    args = (regions.MODEL,)
    scoped = " WHERE media_id IN (SELECT media_id FROM region_scans WHERE model=?)"
    active = {m: extract.routes_to_extraction(json.loads(raw)) for m, raw in conn.execute(
        "SELECT media_id,labels_json FROM current_classification" + scoped, args)}
    routed = {m for m, eligible in active.items() if eligible}
    cached = {m for m, in conn.execute("SELECT media_id FROM current_extraction" + scoped, args)}
    labels = {m: v for m, v in score.latest_labels(conn).items() if "category" in v}
    marked = score.marked_targets(labels)
    sample = {m for m, method in score._methods(conn).items() if method == "sample"}

    def scope(ids):
        missed = (ids & marked) - routed
        return {"photos": len(ids), "labeled": len(ids & labels.keys()), "marked": len(ids & marked),
                "active": len(ids & routed), "missed_marks": len(missed), "unread_missed_marks": len(missed - cached)}

    def extra(ids):
        added = ids - routed
        unread = added - cached
        return {"added": len(added), "marked": len(added & marked),
                "unread": len(unread), "unread_marked": len(unread & marked)}

    def options(keys, ids):
        return [{"min_score": t, **extra({mid for key in keys for mid, value in boxes[key].items()
                                          if mid in ids and value >= t})} for t in THRESHOLDS]

    groups = {}
    for name, keys in (("sign", {"sign"}), ("text", regions.PROMPTS - {"dish"}), ("any", regions.PROMPTS)):
        ids = set(active).intersection(*(tested[k] for k in keys))
        groups[name] = {**scope(ids), "thresholds": options(keys, ids)}

    # A second classifier can check the sign cue before an extra vision read.
    # Use only shared photos so runs with sparse coverage have no advantage.
    _, _, evidence = score.saved_decisions(conn, files, labels)
    eligible = set(labels).intersection(active, tested["sign"])
    evidence = {key: rows for key, rows in evidence.items() if not eligible.isdisjoint(rows)}
    common = eligible.intersection(*evidence.values()) if evidence else set()

    def agreement(ids):
        runs = [{"model": name, "checkpoint": checkpoint, "role": role,
                 "thresholds": options({"sign"}, {m for m in ids if "sign" in rows[m]["evidence_types"]})}
                for (name, checkpoint, role), rows in evidence.items()]
        return {**scope(ids), "boxes_only": options({"sign"}, ids), "with_sign_prediction": runs}

    return {"model": regions.MODEL, "scanned": len(scanned), "without_classification": len(scanned - active.keys()),
            "prompts": prompts, "routes": groups,
            **({"common_sign": agreement(common)} if common else {}),
            **({"sample_sign": agreement(common & sample)} if common & sample else {})}
