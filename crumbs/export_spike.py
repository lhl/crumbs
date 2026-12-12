"""Export reconstructed data in the shape the local web app consumes:
a GeoJSON FeatureCollection of photo points (wall-clock time for display,
UTC instant and offset for ordering; visit/trip ids; category
from the latest classification when present) plus visit and trip summaries.
The app keeps working with zero classifications; labels join when they exist.
"""

import json



def export_geojson(conn) -> dict:
    rows = conn.execute(
        """SELECT m.id, m.rel_path, t.precision, t.time_source,
                  CASE WHEN t.precision='day' THEN substr(t.local,1,10) ELSE t.local END AS captured_at,
                  t.utc AS captured_utc, t.offset_min,
                  t.tz_source, m.gps_lat, m.gps_lon,
                  vm.visit_id, tv.trip_id,
                  json_extract(c.labels_json, '$.category') AS category,
                  json_extract(c.labels_json, '$.evidence_types') AS evidence_types
           FROM media_items m
           LEFT JOIN current_media_time t ON t.media_id = m.id
           LEFT JOIN current_classification c ON c.media_id = m.id
           LEFT JOIN visit_media vm ON vm.media_id = m.id
           LEFT JOIN trip_visits tv ON tv.visit_id = vm.visit_id
           WHERE m.gps_lat IS NOT NULL ORDER BY COALESCE(t.utc, m.captured_local)"""
    ).fetchall()
    features = []
    for r in rows:
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["gps_lon"], r["gps_lat"]]},
            "properties": {
                "media_id": r["id"], "rel_path": r["rel_path"], "captured_at": r["captured_at"],
                "precision": r["precision"], "time_source": r["time_source"], "captured_utc": r["captured_utc"],
                "offset_min": r["offset_min"], "tz_source": r["tz_source"],
                "visit_id": r["visit_id"], "trip_id": r["trip_id"],
                "category": r["category"] or "unclassified",
                "evidence_types": json.loads(r["evidence_types"]) if r["evidence_types"] else [],
            },
        })
    visits = [dict(r) for r in conn.execute("SELECT * FROM visits ORDER BY started_at")]
    trips = [dict(r) for r in conn.execute("SELECT * FROM trips ORDER BY started_at")]
    return {"type": "FeatureCollection", "features": features, "visits": visits, "trips": trips}
