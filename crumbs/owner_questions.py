"""Explicit owner-only history questions. Dispatch before any model call."""

from datetime import date, timedelta
import re

from . import areas, checkins, flighty, itinerary, lodging, names, recurring, trip_questions

_FLIGHT = re.compile(r"\bflights?\b", re.I)
_DISHES = re.compile(
    r"\b(?:(?:repeated|recurring|most[ -](?:photographed|common|frequent))\s+dish(?:es| names)|"
    r"dishes\s+(?:show up|appear|(?:did|do|have) (?:I|we) (?:photograph(?:ed)?|eat|see))"
    r"(?: in (?:my|our) photos)? (?:most often|most frequently|on multiple (?:dates|days)|more than once))\b", re.I)
_CHOICE = re.compile(r"\b(?:(?P<label>saved|liked)\s+(?:places|venues)|"
                     r"(?:places|venues)\s+(?:(?:I|we)(?:'ve| have)?\s+(?P<past>saved|liked)|"
                     r"did\s+(?:I|we)\s+(?P<verb>save|like))|shortlist)\b", re.I)
_ROUTE = re.compile(r"(?:#?([A-Z0-9]{2,3}\s?\d{1,5}[A-Z]?)\b\s*)?"
                    r"(?:(?:FROM\s+)?([A-Z]{3})\b\s*)?(?:(?:TO\s+|[-→]\s*)([A-Z]{3}))?")
_STAY = re.compile(r"\b(?:stay(?:s|ed)?|lodgings?|overnights?)\b", re.I)
_STAY_PLAN = re.compile(r"\b(?:(?:planned|scheduled|booked)\s+(?:stays?|lodging|hotels?)|"
                        r"(?:hotel|lodging|stay)\s+(?:bookings?|reservations?|plans?))\b", re.I)
_HOTEL = re.compile(r"\b(?:my|our|which|what)\s+(?:hotel|hostel|inn)s?\b", re.I)
_ON_TRIP = re.compile(r"\b(?:on|during|for)\s+(?:(?:my|our|the)\s+)?"
                      r"(?:(first|last|earliest|latest|oldest|most recent)\s+)?trip\b", re.I)


def intent(question):
    if match := _DISHES.search(question):
        return "dishes", match
    if match := _CHOICE.search(question):
        label = match["label"] or match["past"] or match["verb"] or "saved"
        return ("liked" if label.casefold().startswith("like") else "saved"), match
    if match := _FLIGHT.search(question):
        return "flight", match
    if match := checkins.INTENT.search(question):
        return "checkin", match
    if match := _STAY_PLAN.search(question):
        return "stay_plan", match
    if match := _STAY.search(question) or _HOTEL.search(question):
        return "stay", match
    if match := trip_questions.INTENT.search(question):
        return "trip", match
    return None


def answer(conn, question):
    which = intent(question)
    if not which:
        return None
    kind, match = which
    prefix, tail = question[:match.start()], question[match.end():]
    if kind == "trip":
        return trip_questions.answer(conn, prefix, tail), "Local trip history"
    preference = {}
    if kind in ("saved", "liked"):
        preference = {"preference": kind}
        kind = "checkin"
    lookup, reason, label = {
        "dishes": (recurring.lookup, "Local repeated dish readings", "Dish photos in trip"),
        "flight": (_flights, "Local flight records", "Flight overlap in time"),
        "stay": (_stays, "Local overnight lookup", "Nights linked to trip"),
        "stay_plan": (_planned_stays, "Local lodging plans", "Plan dates overlap trip"),
        "checkin": (checkins.lookup, "Local Foursquare lookup", "Check-ins during trip"),
    }[kind]
    if not trip_questions.INTENT.search(question):
        return lookup(conn, prefix, tail, **preference), reason
    # A regroup between finding the trip and reading its records could reuse its ID.
    conn.execute("SAVEPOINT trip_records")
    try:
        scope = _ON_TRIP.search(tail)
        if scope:
            selector = tail[scope.end():]
            tail = tail[:scope.start()]
        elif (scope := _ON_TRIP.search(prefix)) and "," in prefix[scope.end():]:
            selector, prefix = prefix[scope.end():].split(",", 1)
        else:
            return {"status": "unknown", "results": [], "evidence": {"visits": [], "places": [], "media": []},
                    "answer": "End the question with “on my last trip” or a trip number such as “on trip #5”."}, reason
        selected = trip_questions.answer(conn, scope[1] or "", selector)
        if not selected["trips"]:
            return selected, reason
        if len(selected["trips"]) != 1:
            selected["status"] = "unknown"
            selected["answer"] = "Several trips match. Choose one by number, such as “on trip #5”.\n" + selected["answer"]
            return selected, reason
        trip, = selected["trips"]
        options = {"trip_key": trip["key"]} if kind in ("checkin", "dishes") else {"trip_id": trip["id"]}
        result = lookup(conn, prefix, tail, **options, **preference)
        result["evidence"]["trips"] = [trip["id"]]
        result["answer"] = f"{label} #{trip['id']} · {trip['name']} · " + result["answer"]
        return result, reason
    finally:
        conn.execute("RELEASE trip_records")


def _departure(event):
    if event["provider"] == "flighty":
        return event["departure_day"], "Flighty date"
    if event["starts_utc"]:
        day = flighty.departure_day(event["origin"], event["starts_utc"])
        if day:
            return day, "departure airport date"
    return event["starts_at"][:10], "recorded date"


def _flights(conn, prefix, tail, *, trip_id=None):
    """Keep source records separate. A plan, actual clock or diversion cannot prove boarding."""
    from .ask import calendar_window

    evidence = {"visits": [], "places": [], "media": [], "flights": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "flights": []}
    tail = tail.strip(" \t?.!")
    when = ""
    date = re.search(r"(?:^|\s+)(?:(?:on|in|for|during)\s+)?(\d{4}-\d{2}(?:-\d{2})?)$", tail, re.I)
    if date:
        when, tail = date[1], tail[:date.start()]
        try:
            calendar_window(when)
        except ValueError:
            return {**out, "answer": "Use a valid departure date in YYYY-MM-DD or YYYY-MM format."}
    elif not re.fullmatch(r"#?(?!in |for |may )[a-z0-9]{2,3}\s\d{4}", tail, re.I):
        tail, parts = checkins.history_period(tail)
        when = "-".join(parts[k] for k in ("year", "month") if k in parts)
    route = _ROUTE.fullmatch(tail.strip().upper())
    if not route:
        return {**out, "answer": "Try a flight number, three-letter airport codes or a departure date, "
                "such as “flights from JFK to LHR in June 2025”."}
    service, origin, destination = route.groups()
    trip = conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone() if trip_id is not None else None
    rows = []
    for event in itinerary.events(conn):
        if event["kind"] != "flight" or (trip_id is not None and not itinerary.overlaps(event, trip)):
            continue
        if service and service.replace(" ", "") != event["flight_number"]:
            continue
        if origin and origin != event["origin"] or destination and destination != event["destination"]:
            continue
        day, basis = _departure(event)
        if day.startswith(when):
            rows.append({**event, "departure_day": day, "date_basis": basis})
    if not rows:
        return {**out, "answer": "No matching flight records in the current imports. Boarding is unknown."}
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    single = first or re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    rows.sort(key=lambda e: (e["departure_day"], e["starts_utc"] or "", e["provider"], e["id"]), reverse=not first)
    shown = [r for r in rows[:6] if not single or r["departure_day"] == rows[0]["departure_day"]]
    evidence["flights"] = [{"provider": e["provider"], "id": e["id"]} for e in shown]
    header = f"{len(rows):,} flight record{'s' if len(rows) != 1 else ''}"
    if single:
        header += " · " + ("earliest" if first else "latest") + " date"
    if len(rows) > len(shown):
        header += f" · showing {len(shown)}"
    header += " · Sources may overlap · Boarding unverified"
    lines = []
    for e in shown:
        route_text = f"{e['origin']} → {e['destination']}"
        if e.get("diverted_to"):
            route_text += f" (diverted to {e['diverted_to']})"
        lines.append(f"- {e['departure_day']} ({e['date_basis']}) · {e['flight_number'] or 'number unknown'} · "
                     f"{route_text} · {e['provider']} · {e['status']}")
    return {**out, "status": "answered", "answer": "\n".join([header, *lines]), "flights": shown}


def _item(n):
    confirmed = n["review"]["decision"] == "stay"
    name = n["review"]["name"]
    parts = ["You confirmed · " + (name or "name unknown") if confirmed else "Possible overnight stop"]
    if n["near"]:
        parts.append("near " + n["near"])
    if not confirmed:
        # Even a named booking is intent. Map alternatives stay in the evidence view.
        for field, label in (("plans", "Plan"), ("checkins", "Check-in")):
            clues = list(dict.fromkeys(r["name"] for r in n[field] if r["name"]))
            if clues:
                parts.append(label + " · " + ", ".join(clues[:2]))
    return {"key": n["review"]["key"], "night": n["night"], "confirmed": confirmed,
            "name": name, "summary": " · ".join(parts)}


def _stay_query(tail):
    date = re.search(r"(?:^|\s)(?:on\s+|in\s+)?(\d{4}-\d{2}(?:-\d{2})?)[.?!\s]*$", tail, re.I)
    if date:
        tail = tail[:date.start()]
    tail = re.sub(r"^\s*at(?=[\s.?!]|$)", "", tail, flags=re.I)
    params = checkins.history_filters(tail)
    when = date[1] if date else "-".join(params[k] for k in ("year", "month") if k in params)
    name = names.normalize(params.get("q", ""))
    return params, when, name


def _stay_window(conn, when, trip_id):
    from .ask import calendar_window

    try:
        start, end = calendar_window(when) if when else ("0001-01-01", "9999-12-31")
    except ValueError:
        raise ValueError("Use a valid calendar date for the night.") from None
    if trip_id is not None:
        trip = conn.execute("SELECT started_at,ended_at FROM trips WHERE id=?", (trip_id,)).fetchone()
        if not trip or not all(trip):
            raise ValueError("The trip has no complete date range.")
        start, end = max(start, trip[0][:10]), min(end, trip[1][:10])
    return start, end


def _planned_stays(conn, prefix, tail, *, trip_id=None):
    """Filter planned night dates. A match answers only a question about plans."""
    evidence = {"visits": [], "places": [], "media": [], "plans": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "scheduled": []}
    params, when, name = _stay_query(tail)
    try:
        start, end = _stay_window(conn, when, trip_id)
        report = lodging.overview(conn, plan_area=params.get("area"))
    except (ValueError, areas.AmbiguousArea) as err:
        return {**out, "answer": str(err)}
    rows = [p for p in report["scheduled"] if start <= end and p["arrival"] <= end and start < p["departure"]
            and (not name or name in names.normalize(p["name"]))]
    scope = " Area searches require TripIt coordinates." if params.get("area") else ""
    if not rows:
        return {**out, "answer": "No matching planned stays." + scope}
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    last = re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    if first:
        rows.reverse()
    shown = rows[:1 if first or last else 6]
    evidence["plans"] = [{"provider": p["provider"], "id": key} for p in shown for key in p["events"]]
    header = f"{len(rows):,} lodging plan{'s' if len(rows) != 1 else ''}"
    confirmed = sum(p["review"]["decision"] == "stay" for p in rows)
    header += f" · {confirmed} confirmed by you"
    if params.get("area"):
        header += " · approximate area using TripIt coordinates"
    if len(shown) < len(rows):
        header += " · " + ("earliest" if first else "latest" if last else "showing six")
    labels = {None: "Stay unverified", "stay": "You confirmed this stay", "dismiss": "Different or cancelled"}
    lines = [f"- {p['arrival']} to {p['departure']} · {p['name']} · {p['provider']} · "
             + labels[p["review"]["decision"]] + (" · dates overlap other plans" if p["overlaps"] else "")
             for p in shown]
    return {**out, "status": "answered", "answer": "\n".join([header, *lines]), "scheduled": shown}


def _confirmed_dates(plans, name, window):
    start, end = window
    for plan in plans:
        if name and name not in names.normalize(plan["name"]):
            continue
        night = date.fromisoformat(plan["arrival"])
        while start <= end and night.isoformat() < plan["departure"] and night.isoformat() <= end:
            if start <= night.isoformat():
                label = "TripIt" if plan["provider"] == "tripit" else "booking email"
                yield {"night": night.isoformat(), "confirmed": True, "name": plan["name"],
                       "key": plan["review"]["key"], "revision": plan["review"]["revision"],
                       "events": plan["events"], "provider": plan["provider"],
                       "summary": f"You confirmed · {plan['name']} · {label} plan"}
            night += timedelta(days=1)


def _stays(conn, prefix, tail, *, trip_id=None):
    evidence = {"visits": [], "places": [], "media": [], "nights": []}
    out = {"status": "unknown", "evidence": evidence, "results": [], "lodging": []}
    params, when, name = _stay_query(tail)
    try:
        report, confirmed = lodging.for_question(conn, trip_id, params.get("area"))
        plans = list(_confirmed_dates(confirmed, name, _stay_window(conn, when, trip_id))) if confirmed else []
    except (areas.AmbiguousArea, ValueError) as err:
        return {**out, "answer": str(err)}
    if not report["has_home"] and not plans:
        return {**out, "answer": "I need a home baseline from location history to identify nights away."}
    only_confirmed = re.search(r"\bconfirmed\b", prefix, re.I)
    rows = plans + [_item(n) for n in report["nights"] if n["night"].startswith(when)
            and n["review"]["decision"] != "dismiss"
            and (not only_confirmed or n["review"]["decision"] == "stay")
            and (not name or name in names.normalize(n["review"]["name"]))]
    if not rows:
        return {**out, "answer": "No matching overnight stops. Searches by name use your confirmations only."
                if name else "No matching overnight stops in location history."}
    first = re.search(r"\b(first|earliest|oldest)\b", prefix, re.I)
    last = re.search(r"\b(last|latest|most recent)\b", prefix, re.I)
    # Count each evening once, retaining conflicting names and all sources.
    days = {n["night"] for n in rows}
    n_confirmed = len({n["night"] for n in rows if n["confirmed"]})
    rows.sort(key=lambda n: n["night"], reverse=not first)
    if first or last:
        rows = [n for n in rows if n["night"] == rows[0]["night"]]
    rows.sort(key=lambda n: not n["confirmed"])
    items = rows[:6]
    evidence["nights"] = [item["key"] for item in items if "events" not in item]
    if plans:
        references = dict.fromkeys((item["provider"], e) for item in items for e in item.get("events", ()))
        evidence["plans"] = [{"provider": source, "id": event} for source, event in references]
    header = ("Night dates" if plans else "Nights away") + f" · {n_confirmed:,} confirmed · {len(days) - n_confirmed:,} possible"
    if params.get("area"):
        header += " · approximate area"
    if first or last:
        header += " · " + ("earliest" if first else "latest")
    if len(rows) > len(items):
        header += " · showing six records"
    lines = [f"- {item['night']} · {item['summary']}" for item in items]
    return {**out, "status": "answered" if any(i["confirmed"] for i in items) else "unknown",
            "answer": "\n".join([header, *lines]), "lodging": items}
