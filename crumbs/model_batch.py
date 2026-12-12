"""Schedule bounded photo work. Only the calling thread writes to SQLite."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import config, model_endpoints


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
