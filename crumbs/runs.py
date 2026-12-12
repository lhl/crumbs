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


class Batch:
    """Restricted connection for offline stages sharing a single transaction."""

    def __init__(self, conn):
        self.execute = conn.execute
        self.executemany = conn.executemany


@contextmanager
def atomic(conn):
    """Own the write lock until every nested stage has succeeded."""
    if isinstance(conn, Batch):
        yield conn
        return
    if conn.in_transaction:
        raise ValueError("Finish the current transaction before starting an offline batch.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield Batch(conn)


class Run:
    def __init__(self, conn, run_id: int):
        self.conn = conn
        self.id = run_id
        self.stats: dict = {}


@contextmanager
def _stage_cache(conn, stage):
    """Give large candidate tables room for their indexes during a rebuild.

    The writer touches the visit and place indexes in very different orders.
    A small page cache repeatedly spills dirty index pages to the WAL.
    Keep the larger budget local to this connection and the relevant stages.
    """
    if stage not in {"group", "candidates", "reconcile"}:
        yield
        return
    budget_kib = 96 * 1024
    current = conn.execute("PRAGMA main.cache_size").fetchone()[0]
    kib = -current if current < 0 else current * conn.execute("PRAGMA main.page_size").fetchone()[0] // 1024
    if kib >= budget_kib:
        yield
        return
    conn.execute(f"PRAGMA main.cache_size={-budget_kib}")
    try:
        yield
    finally:
        conn.execute(f"PRAGMA main.cache_size={current}")


@contextmanager
def run(conn, stage: str, created_by: str, params: dict | None = None):
    """Record independent stage runs durably. A Batch instead publishes or
    rolls back its run records and derived data in the same transaction."""
    cur = conn.execute(
        "INSERT INTO runs (stage, created_by, params_json) VALUES (?, ?, ?)",
        (stage, created_by, json.dumps(params or {}, sort_keys=True)))
    standalone = not isinstance(conn, Batch)
    if standalone:
        conn.commit()
    r = Run(conn, cur.lastrowid)
    try:
        with _stage_cache(conn, stage):
            yield r
    except BaseException as e:
        if not standalone:
            raise
        conn.rollback()
        conn.execute(
            "UPDATE runs SET status='failed', finished_at=datetime('now'), error=? WHERE id=?",
            (f"{type(e).__name__}: {e}"[:500], r.id))
        conn.commit()
        raise
    conn.execute(
        "UPDATE runs SET status='ok', finished_at=datetime('now'), stats_json=? WHERE id=?",
        (json.dumps(r.stats, ensure_ascii=False, default=str), r.id))
    if standalone:
        conn.commit()


def recent(conn, limit: int = 20) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, stage, created_by, status, started_at, finished_at, stats_json, error "
        "FROM runs ORDER BY id DESC LIMIT ?", (limit,))]
