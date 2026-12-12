"""Build a private rehearsal manifest from an existing archive."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from crumbs import config, db


def build_demo_manifest(conn) -> dict:
    def one(sql, args=()):
        r = conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    beats = {}
    beats["globe_hero"] = {
        "gps_photos": conn.execute("SELECT COUNT(*) FROM media_items WHERE gps_lat IS NOT NULL").fetchone()[0],
        "visits": conn.execute("SELECT COUNT(*) FROM visits").fetchone()[0],
        "trips": conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0],
    }
    beats["extraction_hero"] = one(
        """SELECT e.media_id, substr(e.data_json, 1, 220) AS preview FROM current_extraction e
           WHERE json_array_length(json_extract(e.data_json, '$.dish_candidates')) >= 2
           ORDER BY e.id LIMIT 1""")
    beats["anchor_visit"] = one(
        """SELECT vr.visit_id, p.name AS top_candidate FROM visit_resolutions vr
           LEFT JOIN places p ON p.id = vr.top_place_id
           WHERE vr.visit_id IN (SELECT visit_id FROM visit_place_candidates GROUP BY visit_id HAVING COUNT(*) >= 4)
           ORDER BY vr.visit_id LIMIT 1""")
    beats["signage_strong"] = [dict(r) for r in conn.execute(
        """SELECT vr.visit_id, p.name FROM visit_resolutions vr JOIN places p ON p.id = vr.top_place_id
           WHERE vr.status = 'candidate-strong' AND EXISTS (
             SELECT 1 FROM visit_place_candidates vc WHERE vc.visit_id = vr.visit_id
               AND vc.place_id = vr.top_place_id AND vc.evidence = 'signage-text')""")]
    beats["review_question"] = one("SELECT visit_id, question FROM review_questions WHERE status = 'open' LIMIT 1")
    beats["categories"] = {r[0]: r[1] for r in conn.execute(
        """SELECT COALESCE(json_extract(c.labels_json, '$.category'), 'unclassified'), COUNT(*)
           FROM media_items m LEFT JOIN current_classification c ON c.media_id = m.id
           GROUP BY 1""")}
    beats["unlabeled_for_scoring"] = conn.execute(
        "SELECT COUNT(*) FROM media_items WHERE NOT EXISTS (SELECT 1 FROM labels WHERE media_id = media_items.id AND field = 'category' AND source = 'user')"
    ).fetchone()[0]

    japan_visits = conn.execute(
        "SELECT COUNT(*) FROM visits WHERE center_lat BETWEEN 30 AND 46 AND center_lon BETWEEN 129 AND 146").fetchone()[0]
    gaps = []
    unlabeled = beats["unlabeled_for_scoring"]
    if unlabeled:
        noun = "photo still has" if unlabeled == 1 else "photos still have"
        gaps.append(f"{unlabeled} {noun} no user category label. Accuracy covers the labeled subset only.")
    if not beats["signage_strong"]:
        gaps.append("No strong candidate backed by sign text. Check extractions, cached places and reconciliation.")
    gaps.append("Check inferred trip boundaries before presenting individual visits.")
    gaps.append("Keep this file private. Only use synthetic or consented, reviewed material in public footage.")
    verdict = {
        "sample_photos": beats["globe_hero"]["gps_photos"],
        "japan_visits": japan_visits,
        "can_demo_pipeline_end_to_end": bool(beats["extraction_hero"] and beats["signage_strong"] and beats["review_question"]),
        "public_video_ready": False,
        "gaps": gaps,
    }
    return {"beats": beats, "verdict": verdict}


def save_manifest(out: dict) -> None:
    directory = config.DATA_DIR / "demo"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only demo directory inside the selected archive.")
    with NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(out, handle, indent=2, ensure_ascii=False)
            handle.close()
            temp.replace(directory / "manifest.json")
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        uri = config.DB_PATH.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            db.select_models(conn)
            conn.execute("BEGIN")
            out = build_demo_manifest(conn)
    except sqlite3.Error:
        parser.error("Cannot read the archive. Check the selected store and run crumbs init-db first.")
    except ValueError:
        parser.error("Check the active model profile and its required environment settings.")
    try:
        save_manifest(out)
    except (OSError, ValueError):
        parser.error("Cannot save the private manifest. Check the store and demo directory permissions.")
    print(json.dumps(out["verdict"], indent=2))
    print("Private manifest saved under CRUMBS_DATA_DIR/demo/manifest.json")


if __name__ == "__main__":
    main()
