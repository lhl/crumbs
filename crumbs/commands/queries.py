"""Owner questions and local evidence lookups."""
import json
from pathlib import Path
from typing import get_args

from ..places import Sector


def register(add):
    ask = add("ask", answer, "ask the local index a question")
    ask.add_argument("question")
    ask.add_argument("--lat", type=float, default=None)
    ask.add_argument("--lon", type=float, default=None)
    ask.add_argument("--agent", action="store_true", help="let the configured general model plan lookups")
    add("itinerary", itinerary, "show private plans and nearby Foursquare evidence offline")
    add("checkin-stops", checkin_stops, "count candidate stops outside the photo matches")
    events = add("events", calendar, "summarize source history or inspect one calendar day")
    events.add_argument("day", metavar="YYYY-MM-DD", nargs="?")
    add("lodging", lodging, "summarize plans, overnight evidence and owner answers")
    meal = add("meals", meals, "show tentative meal counts or the evidence on one local day")
    meal.add_argument("day", metavar="YYYY-MM-DD", nargs="?")
    dishes = add("recurring-dishes", recurring_dishes, "list visible dish readings on two or more local dates")
    dishes.add_argument("query", nargs="?", default="", help="words in the dish name")
    docs = add("documents", documents, "inspect stored document readings offline")
    docs.add_argument("photo", metavar="ID", type=int, nargs="?", help="show private fields for one photo")
    related = add("related-photos", related_photos, "find related dish readings and captions without literal matches")
    related.add_argument("phrase")
    sim = add("similar", similar, "nearest photos or near-duplicate pairs from embeddings")
    mode = sim.add_mutually_exclusive_group()
    mode.add_argument("--threshold", type=float, default=0.98, help="minimum cosine for the pairs report")
    mode.add_argument("--photo", type=int, help="show the 12 closest photos to this media ID")
    near = add("nearby", nearby, "search cached places near a coordinate")
    near.add_argument("--lat", type=float, required=True)
    near.add_argument("--lon", type=float, required=True)
    near.add_argument("--radius", type=int, default=500)
    near.add_argument("--kind", default=None)
    by_name = add("place-search", place_search, "search cached places by name")
    by_name.add_argument("text")
    for search in (near, by_name):
        search.add_argument("--sector", choices=get_args(Sector), help="limit results to a place sector")
    geo = add("export-spike", export_spike, "export private map GeoJSON for offline analysis")
    geo.add_argument("--out", default="-")


def recurring_dishes(conn, args):
    from ..recurring import report

    print(json.dumps(report(conn, args.query), indent=2, ensure_ascii=False))


def related_photos(conn, args):
    from ..text_index import related

    print(json.dumps(related(conn, args.phrase), indent=2, ensure_ascii=False))


def documents(conn, args):
    from ..documents import report

    try:
        print(json.dumps(report(conn, args.photo), ensure_ascii=False, indent=2))
    except LookupError as exc:
        raise ValueError(str(exc)) from None


def itinerary(conn, args):
    from ..plan_checkins import read

    print(json.dumps(read(conn), indent=2, ensure_ascii=False))


def checkin_stops(conn, args):
    from ..checkins import timeline

    report = timeline(conn, {"view": ["stops"]})
    print(json.dumps(report["stop_counts"], indent=2))


def lodging(conn, args):
    from ..lodging import overview

    report = overview(conn)
    print(json.dumps({"has_home": report["has_home"], "overnights": len(report["nights"]),
                      "scheduled": len(report["scheduled"]), "planned_dates": report["planned_dates"],
                      "plans_confirmed": sum(p["review"]["decision"] == "stay" for p in report["scheduled"]),
                      "plans_dismissed": sum(p["review"]["decision"] == "dismiss" for p in report["scheduled"]),
                      "detached_plan_answers": len(report["detached_plans"]),
                      "plans_with_gps_nights": sum(bool(p["gps_dates"]) for p in report["scheduled"]),
                      "plans_with_overlap": sum(bool(p["overlaps"]) for p in report["scheduled"]),
                      "other_trip_checkins": len(report["other_checkins"]),
                      "confirmed": sum(n["review"]["decision"] == "stay" for n in report["nights"]),
                      "dismissed": sum(n["review"]["decision"] == "dismiss" for n in report["nights"]),
                      "nights_with": {key: sum(bool(n[key]) for n in report["nights"])
                                      for key in ("trip_id", "checkins", "photos", "plans", "nearby")}}, indent=2))


def meals(conn, args):
    from ..meals import report

    try:
        print(json.dumps(report(conn, args.day), ensure_ascii=False, indent=2))
    except ValueError:
        raise ValueError("Expected a date in YYYY-MM-DD format and valid stored evidence") from None


def similar(conn, args):
    from ..embed import similar_photos, similarity_report

    try:
        if args.photo is not None:
            print(json.dumps(similar_photos(conn, args.photo), indent=2))
            return 0
        report = similarity_report(conn, args.threshold, pair_limit=25)
    except (LookupError, ValueError, OverflowError) as e:
        raise ValueError(str(e)) from None
    pairs = report.pop("pairs")
    count = report.pop("pair_count")
    print("similar:", report, f"| {count} pairs")
    for a, b, s in pairs[:25]:
        print(f"  media {a} ~ {b}  cos={s}")


def nearby(conn, args):
    from ..places import nearby

    for p in nearby(conn, args.lat, args.lon, args.radius, args.kind, sector=args.sector):
        print(f"{p['distance_m']:7.0f} m  {p['sector']:10} {p['kind'] or '?':10} {p['name']}  "
              f"({p['lat']:.5f}, {p['lon']:.5f}) [{p['source']}]")


def place_search(conn, args):
    from ..places import search_name

    for p in search_name(conn, args.text, args.sector):
        print(f"{p['sector']:10} {p['kind'] or '?':10} {p['name']}  "
              f"({p['lat']:.5f}, {p['lon']:.5f}) [{p['source']}]")


def export_spike(conn, args):
    from ..export_spike import export_geojson

    data = export_geojson(conn)
    text = json.dumps(data, ensure_ascii=False)
    if args.out == "-":
        print(text)
    else:
        Path(args.out).write_text(text)
        print(f"wrote {args.out}: {len(data['features'])} features, "
              f"{len(data['visits'])} visits, {len(data['trips'])} trips")


def calendar(conn, args):
    from ..events import calendar as overview, on_day

    try:
        result = on_day(conn, args.day) if args.day else overview(conn)
    except ValueError:
        raise ValueError("Expected a day in YYYY-MM-DD format.") from None
    result.pop("days", None)
    print(json.dumps(result, indent=2, ensure_ascii=False))


def answer(conn, args):
    if args.agent:
        from ..agent import run_agent

        result = run_agent(conn, args.question, lat=args.lat, lon=args.lon)
    else:
        from ..ask import ask

        result = ask(conn, args.question, lat=args.lat, lon=args.lon)
    print(result["answer"])
    if args.agent:
        from ..ask import _card_line

        for card in result.get("results", []):
            print(_card_line(card))
        a = result.get("agent", {})
        for step in a.get("trace", []):
            if step["step"] == "tool":
                print(f"  tool {step['tool']}({json.dumps(step['args'], ensure_ascii=False)}) -> "
                      f"{step.get('error') or step.get('found')}")
        print("[agent:", {k: a.get(k) for k in ("used", "latency_s", "grounding", "error") if a.get(k) is not None}, "]")
    print("[evidence:", result["evidence"], "| status:", result["status"] + "]")
