"""Stage runs and the derived-row convention (AUDIT REF-02).

Every pipeline stage that writes derived rows records one `runs` row: which
stage, which algorithm version (`created_by`), its parameters, when it
started and finished, and its stats or error. `crumbs runs` lists them.

Derived-row convention: a stage owns the rows whose `created_by` starts with
its stage prefix (e.g. ``group-``). A run replaces *all* of them, whatever
version wrote them, because the product reads one version of each stage;
keeping an older version's rows beside the new ones is what made stale
visits and duplicate estimates possible. The version string stays on every
row for provenance. Rows written by other producers (``user``, imports)
are never touched.
"""

import json
from contextlib import contextmanager


def owned(prefix: str) -> tuple[str, tuple]:
    """SQL condition + params selecting rows owned by a stage prefix."""
    return "created_by LIKE ? ESCAPE '\\'", (prefix.replace("_", "\\_").replace("%", "\\%") + "%",)


class Run:
    def __init__(self, conn, run_id: int):
        self.conn = conn
        self.id = run_id
        self.stats: dict = {}


@contextmanager
def run(conn, stage: str, created_by: str, params: dict | None = None):
    """Record a stage run. The stage commits its own work; the run row is
    finished with status ok (and `r.stats`) or failed (and the error)."""
    cur = conn.execute(
        "INSERT INTO runs (stage, created_by, params_json) VALUES (?, ?, ?)",
        (stage, created_by, json.dumps(params or {}, sort_keys=True)))
    conn.commit()
    r = Run(conn, cur.lastrowid)
    try:
        yield r
    except BaseException as e:
        conn.rollback()
        conn.execute(
            "UPDATE runs SET status='failed', finished_at=datetime('now'), error=? WHERE id=?",
            (f"{type(e).__name__}: {e}"[:500], r.id))
        conn.commit()
        raise
    conn.execute(
        "UPDATE runs SET status='ok', finished_at=datetime('now'), stats_json=? WHERE id=?",
        (json.dumps(r.stats, ensure_ascii=False, default=str), r.id))
    conn.commit()


def recent(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, stage, created_by, status, started_at, finished_at, stats_json, error "
        "FROM runs ORDER BY id DESC LIMIT ?", (limit,))]
