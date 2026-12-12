"""Preview one batch, then remove its rows only against the same locked snapshot."""
import hmac
import json

from . import directory_removal, ledger
from .. import group, pipeline, runs

OWNERS = {
    "videos": {"videos"},
    "foursquare": {"checkin_versions"},
    "flighty": {"flight_versions"},
    "tripit": {"plan_versions"},
    "calendar": {"plan_versions"},
    "msgvault": {"plan_versions"},
    "sam": {"scans", "boxes"},
    "photo-locations": {"alternate_paths"},
    "wanderings": {"gps_points"},
    "google-timeline": {"timeline_estimates"},
    "device": {"gps_points"},
    "photos": {"photos", "alternate_paths"},
    "osm-extract": {"place_credits"},
    "overture": {"place_credits"},
}

MEDIA_IDS = "(SELECT id FROM media_items WHERE import_id=?)"
PHOTO_OUTPUTS = ("photo_place_matches", "photo_match_state", "extractions", "classifications",
                 "photo_descriptions", "photo_documents", "embeddings", "tz_estimates", "photo_asset_keys",
                 "photo_clock_edits", "recurring_text_vectors", "photo_text_vectors")


def _count(conn, relation, batch_id):
    return conn.execute(f"SELECT count(*) FROM {relation}", (batch_id,)).fetchone()[0]


def _photos(conn, batch, effects, blockers):
    if not batch["retained"].get("photos"):
        return
    i = batch["id"]
    effects["files_deleted"] = 0
    effects["live_photo_pairs"] = _count(conn, f"live_photo_pairs WHERE media_id IN {MEDIA_IDS}", i)
    effects["may_rebuild"] = pipeline.stale_stages(conn, ["media_items"])
    effects["photo_outputs"] = {
        table: _count(conn, f"{table} WHERE media_id IN {MEDIA_IDS}", i) for table in PHOTO_OUTPUTS}
    for table, key, label in (("region_scans", "scans", "Saved region scans"),
                              ("media_locations", "alternate_paths", "Other original paths")):
        references = conn.execute(f"""SELECT import_id,count(*) FROM {table}
            WHERE media_id IN {MEDIA_IDS} AND import_id!=? GROUP BY import_id ORDER BY import_id""", (i, i))
        linked = [{"id": ref, "rows": n} for ref, n in references]
        if linked:
            effects[key] = linked
            blockers.append(f"{label} in separate batches depend on these photos.")
    effects["labeled_photos"] = conn.execute(f"""SELECT count(DISTINCT media_id) FROM labels
        WHERE media_id IN {MEDIA_IDS}""", (i,)).fetchone()[0]
    if effects["labeled_photos"]:
        blockers.append("Saved photo labels depend on this import.")
    effects["photo_offsets"] = _count(conn, f"""current_clock_edits WHERE offset_min IS NOT NULL
        AND media_id IN {MEDIA_IDS}""", i)
    if effects["photo_offsets"]:
        blockers.append("Clear saved photo offsets before removing these photos.")
    effects["named_trips"] = _count(conn, f"""latest_trip_names t WHERE t.name IS NOT NULL AND EXISTS(
        SELECT 1 FROM json_each(t.media_ids_json) m WHERE m.value IN {MEDIA_IDS})""", i)
    if effects["named_trips"]:
        blockers.append("Owner trip names depend on these photos.")
    effects["trip_boundaries"] = _count(conn, f"""current_trip_edits e WHERE e.decision!='clear' AND EXISTS(
        SELECT 1 FROM json_each(e.media_ids_json) m WHERE m.value IN {MEDIA_IDS})""", i)
    if effects["trip_boundaries"]:
        blockers.append("Owner trip boundaries depend on these photos.")
    effects["stop_boundaries"] = _count(conn, f"""current_stop_edits e WHERE e.decision!='clear' AND EXISTS(
        SELECT 1 FROM json_each(e.media_ids_json) m WHERE m.value IN {MEDIA_IDS})""", i)
    if effects["stop_boundaries"]:
        blockers.append("Owner stop boundaries depend on these photos.")
    visits = f"(SELECT visit_id FROM visit_media WHERE media_id IN {MEDIA_IDS})"
    effects["corrections"] = _count(conn, f"""corrections c WHERE EXISTS(
        SELECT 1 FROM json_each(c.media_ids_json) m WHERE m.value IN {MEDIA_IDS})""", i)
    if (effects["corrections"] or _count(conn, f"review_questions WHERE status!='open' AND visit_id IN {visits}", i)
            or _count(conn, f"visit_resolutions WHERE created_by='user' AND visit_id IN {visits}", i)):
        blockers.append("An owner decision refers to these photos or their stop.")
    if _count(conn, f"visits WHERE created_by NOT LIKE 'group-%' AND id IN {visits}", i):
        blockers.append("These photos are assigned to stops outside automatic grouping.")
    if _count(conn, f"review_questions WHERE media_id IN {MEDIA_IDS} AND visit_id IN "
                    "(SELECT id FROM visits WHERE created_by NOT LIKE 'group-%')", i):
        blockers.append("A question outside automatic grouping refers to these photos.")


def _checkins(conn, batch, effects, blockers):
    i = batch["id"]
    ids = "(SELECT id FROM checkin_observations WHERE import_id=?)"
    protected = _count(conn, f"review_questions WHERE status!='open' AND checkin_id IN {ids}", i)
    protected += _count(conn, f"corrections WHERE json_extract(answer_json,'$.checkin_id') IN {ids}", i)
    if protected:
        blockers.append("An owner decision refers to a check-in in this import.")
    if _count(conn, f"current_venue_preferences WHERE (saved OR liked) AND observation_id IN {ids}", i):
        blockers.append("Clear saved or liked venues based on this import before removing it.")
    effects["open_questions"] = _count(conn, f"review_questions WHERE status='open' AND checkin_id IN {ids}", i)
    effects["visit_links"] = _count(conn, f"visit_checkins WHERE checkin_id IN {ids}", i)
    swarm = _count(conn, f"swarm_details WHERE observation_id IN {ids}", i)
    if swarm:
        effects["swarm_details"] = swarm
    effects["current_replacements"] = _count(conn, """checkins a WHERE a.import_id=? AND EXISTS (
        SELECT 1 FROM checkin_observations b WHERE b.provider=a.provider AND b.external_id=a.external_id
        AND b.import_id!=a.import_id AND b.historical=0)""", i)
    effects["directory_links"] = _count(conn, """place_links WHERE provider='foursquare' AND venue_id IN (
        SELECT venue_id FROM checkin_observations WHERE import_id=? AND historical=0)""", i)
    live = conn.execute("SELECT source_ref='users/self/checkins' FROM source_imports WHERE id=?", (i,)).fetchone()[0]
    effects["clear_sync_cursor"] = bool(batch["events"] or live) and bool(
        conn.execute("SELECT 1 FROM sync_state WHERE provider='foursquare'").fetchone())
    if _count(conn, "checkin_observations WHERE import_id=? AND historical=0", i):
        effects["may_rebuild"] = pipeline.stale_stages(conn, ["checkin_observations"])


def _track(conn, batch, kind, effects, blockers):
    source = "owner-device" if kind == "device" else "wanderings"
    if conn.execute("SELECT 1 FROM location_records WHERE import_id=? AND source!=? LIMIT 1",
                    (batch["id"], source)).fetchone():
        blockers.append("This batch includes positions attributed to another GPS source.")
    if not batch["retained"]:
        return
    effects["may_rebuild"] = pipeline.stale_stages(conn, ["location_records"])
    latest = conn.execute("""
        SELECT import_id=? FROM location_records WHERE source='owner-device'
        ORDER BY ts_ms DESC,id DESC LIMIT 1""", (batch["id"],)).fetchone()
    effects["affects_current_position"] = bool(latest and latest[0])
    effects["stays_before"] = conn.execute("SELECT count(*) FROM stays").fetchone()[0]
    effects["stored_night_decisions"] = conn.execute("""
        SELECT count(*) FROM current_lodging_reviews WHERE decision!='clear'""").fetchone()[0]


def _replacement_versions(conn, kind, batch_id):
    if kind == "sam":
        return _count(conn, """current_regions x JOIN region_scans a ON x.scan_id=a.id WHERE a.import_id=?
            AND EXISTS (SELECT 1 FROM region_scans b JOIN regions r ON b.id=r.scan_id
                        WHERE a.media_id=b.media_id AND a.model=b.model AND r.prompt=x.prompt
                        AND a.import_id!=b.import_id)""", batch_id)
    if kind in ("tripit", "calendar", "msgvault"):
        return _count(conn, """itinerary_latest a WHERE a.import_id=? AND EXISTS (
            SELECT 1 FROM itinerary_observations b WHERE b.event_key=a.event_key AND b.provider=a.provider
            AND b.import_id!=a.import_id)""", batch_id)
    return _count(conn, """flights a WHERE a.import_id=? AND EXISTS (
        SELECT 1 FROM flight_observations b WHERE b.event_key=a.event_key AND b.import_id!=a.import_id)""", batch_id)


def _plan(conn, batch_id):
    if not 0 < batch_id < 2**63:
        raise ValueError("Invalid import ID")
    batch = ledger.batch(conn, batch_id)
    kind = conn.execute("SELECT kind FROM source_imports WHERE id=?", (batch_id,)).fetchone()[0]
    effects = {"may_rebuild": []}
    blockers = []
    if kind not in OWNERS:
        blockers.append("Removal is unavailable for this source.")
    elif not set(batch["retained"]) <= OWNERS[kind]:
        blockers.append("The batch contains unexpected evidence from another source.")
    elif kind == "foursquare":
        _checkins(conn, batch, effects, blockers)
    elif kind in ("wanderings", "device"):
        _track(conn, batch, kind, effects, blockers)
    elif kind == "photos":
        _photos(conn, batch, effects, blockers)
    elif kind == "videos":
        effects["keyframes"] = _count(conn, "video_frames JOIN videos v ON video_id=v.id WHERE v.import_id=?", batch_id)
        effects["live_photo_pairs"] = _count(conn, "live_photo_pairs JOIN videos v ON video_id=v.id "
                                             "WHERE v.import_id=?", batch_id)
    elif kind in ("osm-extract", "overture"):
        directory_removal.preview(conn, kind, batch, effects, blockers)
    elif kind in ("tripit", "calendar", "msgvault", "flighty", "sam"):
        effects["current_replacements"] = _replacement_versions(conn, kind, batch_id)
        if kind in ("tripit", "msgvault"):
            effects["planned_stay_answers"] = _count(conn, """current_plan_stay_reviews a
                WHERE decision!='clear' AND EXISTS (SELECT 1 FROM itinerary_observations e
                WHERE e.import_id=? AND e.id IN (a.first_event, a.last_event))""", batch_id)
            if effects["planned_stay_answers"]:
                blockers.append("Clear the related planned stay answers in History before removing this import.")
    report = {"batch": batch, "effects": effects, "blocked": blockers}
    if not blockers:
        # Keep the archive key and path out of all output. A code from an older
        # store, a copy elsewhere or a previous revision cannot authorize this run.
        key = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
        path = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
        revs = dict(conn.execute("SELECT dataset,revision FROM revisions"))
        selectors = [r[0] for r in conn.execute("""SELECT sql FROM sqlite_temp_master
                     WHERE name IN ('current_classification','current_extraction') ORDER BY name""")]
        message = json.dumps([2, path, kind, report, revs, selectors], sort_keys=True).encode()
        report["confirmation"] = hmac.digest(key, message, "sha256").hex()[:20]
    return kind, report


def _delete(conn, kind, plan):
    batch_id = plan["batch"]["id"]
    args = (batch_id,)
    if kind == "foursquare":
        ids = "(SELECT id FROM checkin_observations WHERE import_id=?)"
        conn.execute(f"DELETE FROM review_questions WHERE status='open' AND checkin_id IN {ids}", args)
        conn.execute(f"DELETE FROM visit_checkins WHERE checkin_id IN {ids}", args)
        conn.execute("""DELETE FROM place_links WHERE provider='foursquare' AND venue_id IN (
                      SELECT venue_id FROM checkin_observations WHERE import_id=? AND historical=0)""", args)
        if plan["effects"]["clear_sync_cursor"]:
            conn.execute("DELETE FROM sync_state WHERE provider='foursquare'")
    if kind == "sam":
        conn.execute("DELETE FROM regions WHERE scan_id IN (SELECT id FROM region_scans WHERE import_id=?)", args)
    if kind == "videos":
        conn.execute("DELETE FROM video_frames WHERE video_id IN (SELECT id FROM videos WHERE import_id=?)", args)
    if kind == "msgvault":
        conn.execute("""DELETE FROM mail_references WHERE plan_id IN
                        (SELECT id FROM itinerary_observations WHERE import_id=?)""", args)
    if kind == "photos" and plan["batch"]["retained"].get("photos"):
        # Release stop membership and derived questions before removing the
        # media. The regroup below runs under this same transaction.
        group.clear_derived(conn)
        for table in PHOTO_OUTPUTS:
            conn.execute(f"DELETE FROM {table} WHERE media_id IN {MEDIA_IDS}", args)
    if kind in ("osm-extract", "overture"):
        directory_removal.withdraw(conn, kind, batch_id)
    for label in OWNERS[kind] - {"boxes", "place_credits"}:
        conn.execute(f"DELETE FROM {ledger.RELATIONS[label]} WHERE import_id=?", args)
    # Retain an anonymous slot so SQLite never reuses the ID in a run log.
    conn.execute("""UPDATE source_imports SET kind='removed',source_ref='',scope='',provenance='removed',
                    imported_at=datetime('now') WHERE id=?""", args)


class StaleRemoval(ValueError):
    """A prior removal preview cannot authorize this change."""


def remove(conn, batch_id, confirm=None):
    if conn.in_transaction:
        raise ValueError("Finish the current transaction before inspecting a removal.")
    if confirm is None:
        with conn:
            conn.execute("BEGIN")
            return _plan(conn, batch_id)[1]
    with runs.atomic(conn) as batch:
        kind, plan = _plan(batch, batch_id)
        if plan["blocked"]:
            raise StaleRemoval("Import has unresolved dependencies. Preview the import again.")
        if not confirm.isascii() or not hmac.compare_digest(confirm, plan.pop("confirmation")):
            raise StaleRemoval("Confirmation does not match this archive and revision. Preview the import again.")
        _delete(batch, kind, plan)
        done = pipeline.run(batch, inference=False) if plan["effects"]["may_rebuild"] else {}
        return {"removed": batch_id, "effects": plan["effects"], "rebuilt": list(done)}
