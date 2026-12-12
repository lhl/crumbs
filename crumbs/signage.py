"""Sign-text place matches (AUDIT BUG-13, BUG-24).

Names Glimmer read from a photo (signs, menu headers, receipts) are matched
against cached places within MATCH_RADIUS_M of the photo's GPS, using
`names.similarity`. Matches are stored per photo in `photo_place_matches`,
which regrouping never touches, and projected onto the current visits as
`signage-text` candidates by `project_onto_visits` (run by `crumbs
candidates` after every regroup, offline).

A match that is not an identical name ("ROPPONGI" vs "Hub Roppongi",
"EBISU" vs "Bistro Ebisu") is dropped when the words it rests on appear in
the names of LOCALITY_PLACES or more cached places nearby: such words name the area (a district, a
station, a mall), not one venue. GeoNames has no neighborhoods, so the
place cache itself is the gazetteer here.

Matching is incremental: `photo_match_state` remembers, per photo, which
extraction and which places (ids up to `place_max_id`) were considered, so
a run only matches photos with a new extraction, or photos near places
added since. Places are found with the bounding-box query
(`places.places_within`), not a scan of the whole registry.
"""

import json

from .names import MATCH_MIN, best_name, core_words, matched_words, place_names
from .places import angular_radius, places_within

ALGO = "signage-v2.1(nfkc-core,specific,whole-words,locality,alt-names,500m)"
PREFIX = "signage-"
LEGACY = ("extract-v1(signage-match)",)
MATCH_RADIUS_M = 500
LOCALITY_PLACES = 3
# The fuzzy threshold and locality suppression were measured for this pool.
# Nearby stations, stores and sights stay available as separate evidence.
SECTORS = ("food", "lodging")


def _is_locality(words: list[str], near: list) -> bool:
    n = len(words)
    hits = 0
    for p in near:
        for name in place_names(p):
            pw = core_words(name)
            if any(pw[i:i + n] == words for i in range(len(pw) - n + 1)):
                hits += 1
                break
    return hits >= LOCALITY_PLACES


def _bbox(lat, lon, radius_m=MATCH_RADIUS_M):
    dlat, dlon = angular_radius(lat, radius_m)
    if abs(lon) + dlon > 180:
        return lat - dlat, lat + dlat, -180, 180
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def _place_max_id(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM places WHERE sector IN (?,?)", SECTORS).fetchone()[0]


def match_photos(conn) -> dict:
    """Match every photo whose extraction or neighborhood changed (no commit)."""
    conn.execute("DELETE FROM photo_place_matches WHERE created_by != ?", (ALGO,))
    conn.execute("DELETE FROM photo_match_state WHERE created_by != ?", (ALGO,))
    max_id = _place_max_id(conn)
    state = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT media_id, extraction_id, place_max_id FROM photo_match_state WHERE created_by = ?", (ALGO,))}
    rows = conn.execute(
        """SELECT e.id AS extraction_id, e.media_id, e.data_json, m.gps_lat, m.gps_lon
           FROM current_extraction e JOIN media_items m ON m.id = e.media_id
           WHERE m.gps_lat IS NOT NULL""").fetchall()
    stats = {"photos_with_text_and_gps": len(rows), "rematched": 0, "skipped_unchanged": 0, "matches": 0}
    for r in rows:
        prev = state.get(r["media_id"])
        if prev and prev[0] == r["extraction_id"]:
            if prev[1] >= max_id or not conn.execute(
                    "SELECT 1 FROM place_bounds b JOIN places p ON p.id=b.id "
                    "WHERE b.id > ? AND north>=? AND south<=? AND east>=? AND west<=? AND p.sector IN (?,?) LIMIT 1",
                    (prev[1], *_bbox(r["gps_lat"], r["gps_lon"]), *SECTORS)).fetchone():
                stats["skipped_unchanged"] += 1
                if prev[1] < max_id:
                    conn.execute("UPDATE photo_match_state SET place_max_id = ? WHERE media_id = ? AND created_by = ?",
                                 (max_id, r["media_id"], ALGO))
                continue
        stats["rematched"] += 1
        conn.execute("DELETE FROM photo_place_matches WHERE media_id = ? AND created_by = ?", (r["media_id"], ALGO))
        read = [c.get("name") for c in json.loads(r["data_json"]).get("place_name_candidates", []) if c.get("name")]
        if read:
            near = places_within(conn, r["gps_lat"], r["gps_lon"], MATCH_RADIUS_M, sectors=SECTORS)
            for name in read:
                scored = [(best_name(name, place_names(p)), p) for p in near]
                scored = [((s, which), p) for (s, which), p in scored if which is not None and s >= MATCH_MIN]
                scored = [((s, which), p) for (s, which), p in scored
                          if not ((w := matched_words(name, which)) and _is_locality(w, near))]
                if not scored:
                    continue
                (s, which), p = max(scored, key=lambda x: (x[0][0], -x[1]["distance_m"]))
                conn.execute(
                    "INSERT OR REPLACE INTO photo_place_matches (media_id, place_id, extraction_id, read_name, "
                    "matched_name, similarity, distance_m, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (r["media_id"], p["id"], r["extraction_id"], name, which, round(s, 3), p["distance_m"], ALGO))
        conn.execute(
            "INSERT OR REPLACE INTO photo_match_state (media_id, created_by, extraction_id, place_max_id) VALUES (?, ?, ?, ?)",
            (r["media_id"], ALGO, r["extraction_id"], max_id))
    stats["matches"] = conn.execute("SELECT COUNT(*) FROM photo_place_matches WHERE created_by = ?", (ALGO,)).fetchone()[0]
    return stats


def reading_flags(conn, visit_id) -> dict:
    """Count uncertain photos among each listing's sign matches, using the exact matched readings."""
    rows = conn.execute(
        """SELECT pm.place_id, count(*) AS matched,
                  sum(CASE WHEN json_valid(e.data_json) THEN json_type(e.data_json,'$.cannot_determine')='true' END) AS flagged
           FROM visit_media vm JOIN photo_place_matches pm ON pm.media_id=vm.media_id
           JOIN extractions e ON e.id=pm.extraction_id AND e.media_id=pm.media_id
           JOIN visit_place_candidates c ON c.visit_id=vm.visit_id AND c.place_id=pm.place_id
               AND c.created_by=pm.created_by AND c.evidence='signage-text'
           WHERE vm.visit_id=? AND pm.created_by=? GROUP BY pm.place_id HAVING flagged>0""", (visit_id, ALGO))
    return {row["place_id"]: {"flagged": row["flagged"], "matched": row["matched"]} for row in rows}


def project_onto_visits(conn) -> int:
    """Rebuild `signage-text` candidates for the current visits (no commit)."""
    conn.execute("DELETE FROM visit_place_candidates WHERE created_by LIKE ? OR created_by IN (%s)"
                 % ",".join("?" * len(LEGACY)), (PREFIX + "%", *LEGACY))
    return add_to_visits(conn)


def add_to_visits(conn, visit_ids=None) -> int:
    scope = "" if visit_ids is None else "AND vm.visit_id IN (SELECT value FROM json_each(?))"
    params = () if visit_ids is None else (json.dumps(visit_ids),)
    cur = conn.execute(
        f"""INSERT OR IGNORE INTO visit_place_candidates (visit_id, place_id, distance_m, evidence, score, created_by)
           SELECT vm.visit_id, pm.place_id, MIN(pm.distance_m), 'signage-text', MAX(pm.similarity), ?
           FROM photo_place_matches pm JOIN visit_media vm ON vm.media_id = pm.media_id
           JOIN current_extraction e ON e.id = pm.extraction_id
           WHERE pm.created_by = ? {scope} GROUP BY vm.visit_id, pm.place_id""", (ALGO, ALGO, *params))
    return cur.rowcount
