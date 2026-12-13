"""Incremental local reconstruction. Import/sync of network sources is explicit."""

from dataclasses import dataclass, replace
import json
from typing import Callable

from . import (checkins, classify, config, embed, extract, foursquare, group, locations, model_batch, model_endpoints, moments,
               place_links, places, reconcile, runs, segments, signage, tz)


@dataclass(frozen=True)
class Stage:
    name: str
    version: str
    inputs: tuple
    outputs: tuple
    action: Callable
    model_dependent: bool = False


def _record(conn, stage, version, action, **kwargs):
    with runs.run(conn, stage, version) as run:
        run.stats = action(conn, **kwargs)
        if run.stats.get("failed") or run.stats.get("unattempted"):
            raise ValueError(f"{stage} incomplete. Check the model service and analysis files, then rerun.")
    return run.stats


def stages():
    return (
        Stage("tz", tz.ALGO, ("media_items", "location_records", "checkin_observations"), ("tz_estimates",),
              lambda c: _record(c, "tz", tz.ALGO, tz.estimate)),
        Stage("group", group.STOPS_ALGO, ("media_items", "tz_estimates", "photo_clock_edits", "stop_edits"),
              ("visits", "visit_media", "stop_basis"), group.build_stops),
        Stage("trips", group.TRIPS_ALGO,
              ("media_items", "tz_estimates", "photo_clock_edits", "location_records",
               "visits", "visit_media", "home_exclusions", "trip_edits"),
              ("home_periods", "trips", "trip_visits", "trip_basis"), group.build_trips),
        Stage("moments", moments.ALGO, ("media_items", "tz_estimates", "photo_clock_edits", "visits", "visit_media"),
              ("moments", "moment_media", "moment_snapshot"), moments.build),
        Stage("stays", locations.STAY_ALGO, ("location_records",), ("stays",), locations.derive_stays),
        Stage("segments", segments.ALGO, ("visits", "trips", "trip_visits", "home_periods", "stays"),
              ("trip_segments", "segment_visits", "segment_nights"), segments.build),
        Stage("correlate", locations.CORRELATE_ALGO,
              ("visits", "stays", "location_records", "tz_estimates", "photo_clock_edits"),
              ("visit_stays",), locations.correlate),
        Stage("place-links", place_links.ALGO, ("places", "place_sources", "checkin_observations"),
              ("place_links",), place_links.build),
        Stage("candidates", places.ALGO + signage.ALGO,
              ("visits", "visit_media", "media_items", "places", "place_fetch_cells", "classifications", "extractions"),
              ("visit_place_candidates",), places.build_candidates, True),
        Stage("reconcile", reconcile.ALGO + checkins.ALGO,
              ("visits", "visit_media", "stays", "visit_stays", "visit_place_candidates", "location_records",
               "corrections", "checkin_observations", "reconcile_weights", "classifications", "extractions", "places"),
              ("visit_resolutions", "visit_checkins", "review_questions"), reconcile.reconcile_all, True),
    )


def _signature(stage, revisions):
    return json.dumps([stage.version, model_endpoints.production_models() if stage.model_dependent else None,
                       {key: revisions[key] for key in stage.inputs + stage.outputs}], sort_keys=True)


def _pending_classifications(conn):
    return conn.execute("""SELECT m.id,m.content_hash FROM media_items m
                           LEFT JOIN current_classification c ON c.media_id=m.id
                           WHERE c.id IS NULL ORDER BY m.id""").fetchall()


def _pending_vectors(conn):
    return conn.execute("""SELECT count(*) FROM media_items m LEFT JOIN embeddings e
                           ON e.media_id=m.id AND e.model=? WHERE e.media_id IS NULL""",
                        (embed.MODEL_LABEL,)).fetchone()[0]


def stale_stages(conn, changed=()):
    """Include downstream effects, optionally simulating changes to source tables."""
    changes = set(changed)
    state = dict(conn.execute("SELECT stage,signature FROM pipeline_state"))
    revs = dict(conn.execute("SELECT dataset,revision FROM revisions"))
    stale = []
    for stage in stages():
        if changes.intersection(stage.inputs) or state.get(stage.name) != _signature(stage, revs):
            stale.append(stage.name)
            changes.update(stage.outputs)
    return stale


def status(conn):
    """Read-only plan, including downstream work caused by an earlier stale stage."""
    from . import descriptions
    models = {role: model_endpoints.endpoint(role).storage_model for role in ("decision", "vision", "general")}
    counts = {name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in (
        "media_items", "current_extraction", "visits", "trips", "stays", "places",
        "checkins", "visit_checkins", "current_place_links", "corrections", "itinerary_events", "flights",
        "current_trip_segments", "current_moments")}
    counts["current_classification"], counts["recovered_classifications"] = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE recovered_prefix) FROM current_classification").fetchone()
    counts["open_questions"] = conn.execute("SELECT count(*) FROM review_questions WHERE status='open'").fetchone()[0]
    pending = {"classify": counts["media_items"] - counts["current_classification"],
               "extract": len(extract.extraction_targets(conn, active=True)),
               "embed": _pending_vectors(conn)}
    # The individual commands can select a much larger batch. Use their own
    # selectors so this preview includes checkpoint and role differences.
    standalone = {"classify": len(classify.classification_targets(conn)),
                  "extract": len(extract.extraction_targets(conn))}
    counts["active_embeddings"] = counts["media_items"] - pending["embed"]
    counts["descriptions"], counts["captions"] = conn.execute("""
        SELECT count(*),count(json_extract(data_json,'$.caption')) FROM photo_descriptions
        WHERE model=? AND checkpoint=? AND created_by=?""", descriptions.active_key()).fetchone()
    for table in ("classifications", "extractions"):
        counts["comparator_" + table] = conn.execute(
            f"SELECT count(*) FROM {table} WHERE role='comparator'").fetchone()[0]
    failures = []
    for row in conn.execute(
        """SELECT stage,status,finished_at,stats_json FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY stage)
           AND status!='ok' ORDER BY id DESC"""):
        issue = dict(row)
        progress = model_batch.progress(row["stage"], issue.pop("stats_json"))
        if progress:
            issue["progress"] = progress
        failures.append(issue)
    return {"models": models, "batch": model_endpoints.batch_summary(), "selected_evidence": model_endpoints.production_models(),
            "embedding_configured": bool(config.DINOV3_MODEL), "counts": counts, "pending": pending,
            "standalone_pending": standalone, "comparison_pending": classify.comparison_pending(conn),
            "stale": stale_stages(conn), "unfinished_runs": failures, "foursquare": foursquare.coverage(conn)}


def run(conn, root=None, workers=4, inference=True, *, progress=None):
    """Recheck each stage after upstream writes. Never hold a lock across inference."""
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if isinstance(conn, runs.Batch) and (inference or root is not None):
        raise ValueError("An offline batch cannot import photos or run models.")
    done = {}
    if root is not None:
        from .importer import import_photos

        root = root.expanduser().resolve()
        if not root.is_dir():
            raise ValueError("Expected a directory of photos")
        done["import-photos"] = import_photos(conn, root, "photo directory")
        if done["import-photos"]["analysis_failed"]:
            raise ValueError("Some analysis copies failed. Fix the originals or ImageMagick and rerun.")

    if inference:
        _models(conn, workers, done)

    return _refresh(conn, stages(), done, progress)


def refresh_trips(batch: runs.Batch):
    """Update the trip projection while a home or boundary edit holds the lock."""
    return _refresh(batch, [s for s in stages() if s.name in {"trips", "segments"}], {}, None)


def refresh_stop_edit(batch: runs.Batch, affected):
    """Apply one edge change after verifying all other grouping and place inputs are current."""
    added = []

    def regroup(conn):
        ids, stats = group.replace_stops(conn, affected)
        added.extend(ids)
        return stats

    def candidates(conn):
        return places.add_stop_candidates(conn, added)

    actions = {"group": regroup, "candidates": candidates}
    selected = [replace(s, action=actions[s.name]) if s.name in actions else s for s in stages()]
    return _refresh(batch, selected, {}, None)


def _refresh(conn, selected, done, progress):
    state = dict(conn.execute("SELECT stage,signature FROM pipeline_state"))
    for stage in selected:
        before = dict(conn.execute("SELECT dataset,revision FROM revisions"))
        if state.get(stage.name) == _signature(stage, before):
            continue
        if progress:
            progress(stage.name, tuple(done))
        done[stage.name] = stage.action(conn)
        with runs.atomic(conn):
            after = dict(conn.execute("SELECT dataset,revision FROM revisions"))
            if any(before[k] != after[k] for k in stage.inputs):
                raise ValueError(f"Inputs changed while running {stage.name}. Rerun to refresh.")
            conn.execute("INSERT OR REPLACE INTO pipeline_state(stage,signature) VALUES (?,?)",
                         (stage.name, _signature(stage, after)))
    return done



def _models(conn, workers, done):
    for index, (name, role, reader) in enumerate((
            ("classify", "decision", classify.classify_all), ("extract", "vision", extract.extract_all))):
        targets = _pending_classifications(conn) if name == "classify" else extract.extraction_targets(conn, active=True)
        if not targets:
            continue
        target = model_endpoints.endpoint(role)
        if target.storage_model != model_endpoints.production_models()[index]:
            raise ValueError("Active inputs differ from the writer. Unset CRUMBS_PRODUCTION_MODEL or use individual stages.")
        done[name] = model_batch.record(conn, name, target.storage_model, reader, pending=targets, workers=workers)
    if config.DINOV3_MODEL and _pending_vectors(conn):
        done["embed"] = _record(conn, "embed", embed.MODEL_LABEL, embed.embed_all)
