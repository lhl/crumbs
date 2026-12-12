"""Append-only owner decisions about precise scheduled lodging intervals.

Keep this separate from GPS night reviews. Neither an inferred dwell nor a
reservation can confirm the other. Check the complete current event set on
write, including cases where a revised checkout has changed the pairing.
"""
import hmac
import json

from . import itinerary


class StalePlan(Exception):
    """The plan or its answer changed after the owner opened it."""


def _keys(conn, plans):
    secret = conn.execute("SELECT archive_key FROM import_control").fetchone()[0]
    events = {r["id"]: tuple(r) for r in conn.execute("""
        SELECT id,provider,event_key,sequence,revised_utc,import_id,kind,status,starts_at,ends_at,
               time_kind,starts_utc,ends_utc,name,lat,lon
        FROM itinerary_events WHERE kind IN ('lodging_in','lodging_out','lodging')""")}
    for plan in plans:
        payload = json.dumps([plan["arrival"], plan["departure"], [events[i] for i in plan["events"]]],
                             separators=(",", ":")).encode()
        yield hmac.digest(secret, b"plan-stay:" + payload, "sha256").hex(), plan


def _answer(key, row):
    saved = row["decision"] if row else None
    return {"key": key, "revision": row["id"] if row else 0, "decision": None if saved == "clear" else saved}


def project(conn, plans):
    """Attach answers to current plans and keep orphaned answers clearable."""
    saved = {r["plan_key"]: r for r in conn.execute("""
        SELECT a.*,e.provider,e.name FROM current_plan_stay_reviews a
        JOIN itinerary_observations e ON e.id=a.first_event ORDER BY a.id DESC""")}
    active = [{**plan, "review": _answer(key, saved.pop(key, None))} for key, plan in _keys(conn, plans)]
    detached = [{"provider": r["provider"], "name": r["name"], "arrival": r["arrival"],
                 "departure": r["departure"], "review": _answer(key, r)}
                for key, r in saved.items() if r["decision"] != "clear"]
    return active, detached


def review(conn, key, revision, decision):
    if type(revision) is not int or revision < 0 or decision not in ("stay", "dismiss", "clear"):
        raise ValueError("Invalid planned stay answer.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("SELECT * FROM current_plan_stay_reviews WHERE plan_key=?", (key,)).fetchone()
        if (previous["id"] if previous else 0) != revision:
            raise StalePlan
        if decision == "clear":
            if not previous or previous["decision"] == "clear":
                raise StalePlan
            # Clearing is also valid after an edit or cancellation. Never
            # carry an old judgment forward to the replacement plan.
            first, last = previous["first_event"], previous["last_event"]
            arrival, departure = previous["arrival"], previous["departure"]
        else:
            plans = itinerary.lodging_spans(conn) + itinerary.lodging_reservations(conn)
            matches = [p for k, p in _keys(conn, plans) if k == key]
            if len(matches) != 1:
                raise StalePlan
            plan, = matches
            first, last = plan["events"][0], plan["events"][-1]
            arrival, departure = plan["arrival"], plan["departure"]
        if previous and previous["decision"] == decision:
            return _answer(key, previous)
        saved = conn.execute("""INSERT INTO plan_stay_reviews
            (plan_key,first_event,last_event,arrival,departure,decision) VALUES (?,?,?,?,?,?)""",
                             (key, first, last, arrival, departure, decision))
        return _answer(key, {"id": saved.lastrowid, "decision": decision})
