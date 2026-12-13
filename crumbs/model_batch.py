"""Schedule bounded photo work. Only the calling thread writes to SQLite."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
import json
import re
import sys
import time

from . import config, model_endpoints, runs


class Incomplete(ValueError):
    def __init__(self, stage, stats):
        self.stats = stats
        super().__init__(f"{stage} incomplete. Check the model service and analysis files, then rerun.")


def record(conn, stage, model, reader, *, workers, **kwargs):
    """Use the same run history for direct commands and the incremental pipeline."""
    with runs.run(conn, stage, model, {"workers": workers}) as run:
        run.stats = reader(conn, workers=workers, run=run, **kwargs)
        if run.stats["failed"] or run.stats["unattempted"]:
            raise Incomplete(stage, run.stats)
    return run.stats


def _publish(run, total, saved, failed):
    # One replaceable snapshot, committed separately from network requests.
    # A failed or interrupted batch keeps its most recent counts.
    with run.conn:
        run.conn.execute("""
            UPDATE runs SET stats_json=json_object('progress', json_object(
                'total', ?, 'saved', ?, 'failed', ?, 'updated_at', datetime('now')))
            WHERE id=? AND status='running'""", (total, saved, failed, run.id))


def progress(stage, stats):
    """Expose counts only, including when reading an older or imported run."""
    if stage not in {"classify", "classify-labeled", "classify-photos", "extract", "read-photos", "reread-extractions",
                     "describe", "read-documents"} or not stats:
        return None
    try:
        data = json.loads(stats)["progress"]
        total, saved, failed, updated = (data[key] for key in ("total", "saved", "failed", "updated_at"))
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    if not all(type(n) is int and 0 <= n <= 2**53 - 1 for n in (saved, failed, total)) or saved + failed > total:
        return None
    if not isinstance(updated, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", updated):
        return None
    return {"total": total, "saved": saved, "failed": failed, "updated_at": updated}


def process(conn, rows, workers, readers, save, verb, *, run=None, eligible=None):
    """Keep free slots busy. Retire failed endpoints until an explicit resume.

    Never replay a submitted image on a different endpoint automatically.
    A provider may already have accepted or charged for the original request.
    """
    if workers < 1 or not readers:
        raise ValueError("Expected at least one worker and reader")
    if rows and conn.in_transaction:
        raise ValueError("Finish the current transaction before sending photos.")

    def current(row):
        # A withdrawn import can leave the old JPEG on disk. A later import
        # can also reuse the media ID for a different photo.
        photo = conn.execute("SELECT 1 FROM media_items WHERE id=? AND content_hash=?",
                             (row["id"], row["content_hash"])).fetchone()
        return photo is not None and (eligible is None or eligible(row))

    available = set(range(len(readers)))
    active = [0] * len(readers)
    counts = [{"attempted": 0, "failed": 0} for _ in readers]
    pending = {}
    changed = False
    index = done = failed = 0
    if run is not None:
        _publish(run, len(rows), done, failed)
    last_update = -float("inf")
    last_print = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while True:
            while not changed and available and len(pending) < workers and index < len(rows):
                # Prefer the least busy endpoint. Rotate ties even with one worker.
                i = min(available, key=lambda x: (active[x], counts[x]["attempted"], x))
                row = rows[index]
                if not current(row):
                    changed = True
                    break
                index += 1
                active[i] += 1
                counts[i]["attempted"] += 1
                path = config.ANALYSIS_DIR / f"{row['content_hash']}.jpg"
                pending[pool.submit(readers[i], path)] = (row, i)
            if not pending:
                break
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                row, i = pending.pop(future)
                mid = row["id"]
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
                    print(f"media {mid} failed on server {i + 1}: {reason}", file=sys.stderr, flush=True)
                else:
                    # Never hold this lock across a provider request. A stale
                    # selection stops new work but still drains other replies.
                    with runs.atomic(conn):
                        valid = current(row)
                        if valid:
                            save(mid, result)
                    if valid:
                        done += 1
                    else:
                        failed += 1
                        counts[i]["failed"] += 1
                        changed = True
                    if valid and (done % 20 == 0 or time.monotonic() - last_print >= 20):
                        print(f"{verb} {done}/{len(rows)}", file=sys.stderr, flush=True)
                        last_print = time.monotonic()
                finished = not pending and (not available or index == len(rows))
                if run is not None and (finished or time.monotonic() - last_update >= 1):
                    _publish(run, len(rows), done, failed)
                    last_update = time.monotonic()
    if changed:
        if run is not None:
            _publish(run, len(rows), done, failed)
        raise ValueError("The photo or selection changed during processing. Check status before resuming.")
    if not available:
        print("Model servers unavailable. Rerun to resume.", file=sys.stderr, flush=True)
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
            def eligible(row):
                return not conn.execute(f"""SELECT 1 FROM {table} WHERE media_id=? AND model=?
                                             AND checkpoint=? AND created_by=?""", (row["id"], *key)).fetchone()

            def save(mid, result):
                conn.execute(f"""INSERT INTO {table}(media_id,model,checkpoint,created_by,data_json,run_id)
                                VALUES (?,?,?,?,?,?)""", (mid, *key, json.dumps(result, ensure_ascii=False), run.id))

            readers = [partial(reader, target=server) for server in servers]
            run.stats = process(conn, missing, workers, readers, save, verb, run=run, eligible=eligible)
            if run.stats["failed"] or run.stats["unattempted"]:
                raise ValueError(f"{failure} incomplete. Check the vision endpoint and analysis files, then rerun.")
            summary.update(run.stats)
    if stage == "describe" and ids is not None:
        summary["descriptions"] = {mid: json.loads(data) for mid, data in conn.execute(f"""
            SELECT media_id,data_json FROM {table}
            WHERE model=? AND checkpoint=? AND created_by=? AND media_id IN (SELECT value FROM json_each(?))
        """, (*key, selected))}
    return summary
