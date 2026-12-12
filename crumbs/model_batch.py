"""Schedule bounded photo work. Only the calling thread writes to SQLite."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
import json
import re

from . import config, model_endpoints, runs


def process(rows, workers, readers, save, verb):
    """Keep free slots busy. Retire failed endpoints until an explicit resume.

    Never replay a submitted image on a different endpoint automatically.
    A provider may already have accepted or charged for the original request.
    """
    if workers < 1 or not readers:
        raise ValueError("Expected at least one worker and reader")
    available = set(range(len(readers)))
    active = [0] * len(readers)
    counts = [{"attempted": 0, "failed": 0} for _ in readers]
    pending = {}
    index = done = failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while True:
            while available and len(pending) < workers and index < len(rows):
                # Prefer the least busy endpoint. Rotate ties even with one worker.
                i = min(available, key=lambda x: (active[x], counts[x]["attempted"], x))
                row = rows[index]
                index += 1
                active[i] += 1
                counts[i]["attempted"] += 1
                path = config.ANALYSIS_DIR / f"{row['content_hash']}.jpg"
                pending[pool.submit(readers[i], path)] = (row["id"], i)
            if not pending:
                break
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                mid, i = pending.pop(future)
                active[i] -= 1
                try:
                    result = future.result()
                    if not isinstance(result, dict):
                        raise ValueError("Expected a model result")
                except Exception as exc:
                    reason, unavailable = model_endpoints.failure(exc)
                    if unavailable:
                        available.discard(i)
                    counts[i]["failed"] += 1
                    failed += 1
                    print(f"media {mid} failed on server {i + 1}: {reason}", flush=True)
                    continue
                save(mid, result)
                done += 1
                if done % 20 == 0:
                    print(f"{verb} {done}/{len(rows)}", flush=True)
    if not available:
        print("Model servers unavailable. Rerun to resume.", flush=True)
    stats: dict = {verb: done, "failed": failed, "unattempted": len(rows) - done - failed}
    if len(readers) > 1:
        stats["servers"] = [item | {"unavailable": i not in available} for i, item in enumerate(counts)]
    return stats


def selection(values, *, allow_all=False):
    if allow_all and values == ["all"]:
        return None
    if not values or any(not re.fullmatch("[1-9][0-9]{0,18}", v) for v in values):
        raise ValueError("Select one or more positive photo IDs" + (" or 'all'" if allow_all else ""))
    ids = sorted(set(map(int, values)))
    if ids[-1] >= 2**63:
        raise ValueError("Invalid photo ID")
    return ids


def read_selected(conn, ids, workers, *, stage, algo, reader):
    """Run one optional inference per selected photo with model-specific caching."""
    table, verb, failure = {
        "describe": ("photo_descriptions", "described", "Descriptions"),
        "read-documents": ("photo_documents", "read", "Document readings"),
    }[stage]
    if stage == "read-documents" and ids is None:
        raise ValueError("Select individual photos for document reading")
    if workers < 1:
        raise ValueError("workers must be at least 1")
    servers = model_endpoints.batch_targets("vision")
    model, checkpoint = servers[0].storage_model, servers[0].checkpoint
    key = model, checkpoint, algo
    selected = json.dumps(ids) if ids is not None else None
    rows = conn.execute(f"""
        SELECT m.id,m.content_hash,d.id AS existing FROM media_items m
        LEFT JOIN {table} d ON d.media_id=m.id AND d.model=? AND d.checkpoint=? AND d.created_by=?
        WHERE ? IS NULL OR m.id IN (SELECT value FROM json_each(?)) ORDER BY m.id
    """, (*key, selected, selected)).fetchall()
    if ids is not None and len(rows) != len(ids):
        raise ValueError("Unknown photo ID in selection")
    missing = [row for row in rows if row["existing"] is None]
    summary = {"model": model, "checkpoint": checkpoint, "selected": len(rows),
               "cached": len(rows) - len(missing), verb: 0}
    if missing:
        for server in servers:
            server.key()
        with runs.run(conn, stage, algo, {"model": model, "checkpoint": checkpoint,
                                          "workers": workers, "targets": len(missing)}) as run:
            def save(mid, result):
                with conn:
                    conn.execute(f"""INSERT INTO {table}(media_id,model,checkpoint,created_by,data_json,run_id)
                                    VALUES (?,?,?,?,?,?)
                                    ON CONFLICT(media_id,model,checkpoint,created_by) DO NOTHING""",
                                 (mid, *key, json.dumps(result, ensure_ascii=False), run.id))

            readers = [partial(reader, target=server) for server in servers]
            run.stats = process(missing, workers, readers, save, verb)
            if run.stats["failed"] or run.stats["unattempted"]:
                raise ValueError(f"{failure} incomplete. Check the vision endpoint and analysis files, then rerun.")
            summary.update(run.stats)
    if stage == "describe" and ids is not None:
        summary["descriptions"] = {mid: json.loads(data) for mid, data in conn.execute(f"""
            SELECT media_id,data_json FROM {table}
            WHERE model=? AND checkpoint=? AND created_by=? AND media_id IN (SELECT value FROM json_each(?))
        """, (*key, selected))}
    return summary
