"""Owner-only home review. Keep coordinates and actual night observations private."""

from . import geo, home, pipeline, runs


class StalePeriod(Exception):
    """A different baseline or newer decision requires a fresh review."""


def _area(row):
    hit = geo.locate(row["center_lat"], row["center_lon"])
    if not hit or hit["distance_m"] > 40_000:
        return None
    name = hit["city"] if hit["distance_m"] <= 15_000 else hit["region"]
    return ", ".join(dict.fromkeys(v for v in (name, hit["country"]) if v)) or None


def _pending(conn):
    return bool({"tz", "group", "trips", "stays", "segments"}.intersection(pipeline.stale_stages(conn)))


def _summary(conn):
    periods = list(home.reviewed_periods(conn))
    current = {p["key"] for p in periods}
    detached = sum(key not in current for key, in conn.execute(
        "SELECT period_key FROM current_home_reviews WHERE decision!='clear'"))
    items = []
    for p in periods:
        row = {key: p[key] for key in ("started_on", "ended_on", "nights", "key", "revision", "decision")}
        row.update(area=_area(p), active=p["decision"] != "exclude")
        items.append(row)
    return {"items": items, "active": sum(r["active"] for r in items), "detached": detached,
            "away_km": home.AWAY_KM, "trips": conn.execute("SELECT count(*) FROM trips").fetchone()[0],
            "stale": _pending(conn)}


def summary(conn):
    conn.execute("SAVEPOINT home_read")
    try:
        return _summary(conn)
    finally:
        conn.execute("RELEASE home_read")


def review(conn, key, revision, decision):
    """Commit a change and the affected trips and legs together, without calling models."""
    if decision not in ("confirm", "exclude", "clear") or type(revision) is not int:
        raise ValueError("Invalid home review.")
    with runs.atomic(conn) as batch:
        rows = [p for p in home.reviewed_periods(batch) if p["key"] == key]
        if len(rows) != 1 or rows[0]["revision"] != revision or _pending(batch):
            raise StalePeriod
        previous = rows[0]["decision"] or "clear"
        if previous != decision:
            batch.execute("INSERT INTO home_reviews(period_key,decision) VALUES (?,?)", (key, decision))
        done = pipeline.refresh_trips(batch)
        result = _summary(batch)
        if result["stale"] or not any(item["key"] == key for item in result["items"]):
            raise StalePeriod
        return {**result, "rebuilt": list(done)}
