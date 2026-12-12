"""Local API — the Crumbs side of the Muse bridge (API-01 v1, PLAN
section 8). Design rules from the bridge sketch:

- Owner writes include reviews, photo labels and current location.
  Answers and labels append user rows and preserve model output. Each record
  carries its stable local id and provenance so an external agent cites
  records, not inventions. Photos are served only as stripped previews
  (GET /v1/media/<id>/preview).
- `near=current` is resolved *server-side*: the phone/owner posts the
  current location to this server (token-gated), and external queries
  never need to handle raw coordinates for "where am I now" questions.
- Privacy tiers enforced here, not by the caller: tier 0 = aggregates
  only, tier 1 = redacted (coordinates rounded to ~1 km, file names
  stripped), tier 2 = full records. Default tier 1.
- If CRUMBS_API_TOKEN is set, all /v1/* except /v1/health require it as a
  Bearer token. CRUMBS_AGENT_TOKEN, if set, is a second token for an
  external agent (the Muse bridge): read-only (POSTs refused) and capped
  at tier 1 whatever tier the caller asks for. Binds localhost by default; a non-loopback bind requires a
  token. Remote use belongs on a trusted LAN or the owner's authenticated
  tunnel (Tailscale/Headscale), never an exposed public port.
- Without a token (loopback dev), requests must carry a loopback Host and,
  from a browser, a loopback Origin (or one in CRUMBS_CORS_ORIGINS); see
  netguard.py. CORS headers are only sent to allowed origins.
- Requests are served on worker threads, each with its own SQLite
  connection, so a slow agent Ask does not block photo previews.
"""

import hmac
import ipaddress
import json
import math
import os
import re
import sqlite3
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, current, db, netguard
from .status import glimmer_status, owner_status, remote_roles
from .places import haversine_m, nearby as places_nearby, search_name


def _tier_of(q) -> int:
    values = q.get("tier", ["1"])
    if len(values) != 1 or values[0] not in ("0", "1", "2"):
        raise ValueError("invalid privacy tier")
    return int(values[0])


def _coordinates(q):
    lat, lon = float(q["lat"][0]), float(q["lon"][0])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinates out of range")
    return lat, lon


def _positive(q, name, default):
    value = int(q.get(name, [str(default)])[0])
    if value < 1 or value > 2**31 - 1:
        raise ValueError("invalid positive integer")
    return value


def _place_row(place, tier):
    if tier >= 2:
        return place
    keep = ("id", "name", "kind", "cuisine", "source", "provenance", "sector", "distance_m")
    return {k: place[k] for k in keep if k in place} | {
        "lat": _round(place["lat"], tier), "lon": _round(place["lon"], tier)}


def _round(coord, tier):
    return coord if tier >= 2 or coord is None else round(coord, 2)


def _media_row(r, tier):
    d = {
        "media_id": r["id"], "captured_at": r["captured_at"],
        "lat": _round(r["gps_lat"], tier), "lon": _round(r["gps_lon"], tier),
        "category": r["category"], "evidence_types": json.loads(r["evidence_types"]) if r["evidence_types"] else [],
    }
    if tier >= 2:
        d["rel_path"] = r["rel_path"]
    return d


AGENT_MAX_RESULTS = 10
DOCS_DIR = Path(__file__).resolve().parent.parent / "docs" / "muse"
AGENT_DOCS = {"/v1/skill": ("crumbs-skill.md", "text/markdown; charset=utf-8"),
              "/v1/openapi.json": ("openapi.json", "application/json")}


def _location_age(conn) -> dict:
    """When the owner's device last posted its location (UTC), so a caller can
    flag stale 'around here' answers. Persisted: see current.py."""
    cur = current.latest(conn)
    return {"as_of": cur["as_of"], "age_s": cur["age_s"]} if cur else {"as_of": None, "age_s": None}


def _for_agent(out: dict) -> dict:
    """Keep an external agent's context small: no tool trace, at most AGENT_MAX_RESULTS cards.
    The owner token still gets the full response."""
    out = dict(out)
    out["results"] = [{key: value for key, value in card.items() if key != "review"}
                      for card in out.get("results", [])[:AGENT_MAX_RESULTS]]
    if isinstance(out.get("agent"), dict):
        a = out["agent"]
        out["agent"] = {k: a.get(k) for k in ("used", "latency_s", "error")} | {
            "lookups": sum(1 for t in a.get("trace", []) if t.get("step") == "tool")}
    return out


def make_handler(conn):
    token = os.environ.get("CRUMBS_API_TOKEN", "").strip()
    agent_token = os.environ.get("CRUMBS_AGENT_TOKEN", "").strip()
    token_mode = bool(token or agent_token)
    # A different server may serve an entirely different store with identical ids.
    map_cache = {}
    map_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _cors(self):
            origin = netguard.cors_origin(self.headers, token_mode)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

        def _guard(self):
            """Tokenless servers answer only loopback pages (netguard.py)."""
            if netguard.request_allowed(self.headers, token_mode):
                return True
            self._json({"error": "request from a non-local page refused (set CRUMBS_API_TOKEN for remote use)"}, 403)
            return False

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            return self._bytes(body, "application/json", code)

        def _role(self):
            """'owner', 'agent', or None (unauthorized)."""
            supplied = self.headers.get("Authorization", "").encode()
            if agent_token and hmac.compare_digest(supplied, f"Bearer {agent_token}".encode()):
                return "agent"
            if not token and not agent_token:
                return "owner"  # localhost dev: no tokens configured
            if token and hmac.compare_digest(supplied, f"Bearer {token}".encode()):
                return "owner"
            # A malformed authorization header, path or query can itself be private.
            print(f"{datetime.now().isoformat(timespec='seconds')} {self.command} auth rejected", file=sys.stderr)
            return None

        def _authed(self):
            return self._role() is not None

        def do_OPTIONS(self):
            if not self._guard():
                return
            self.send_response(204)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query, keep_blank_values=True)
            path = u.path.rstrip("/")
            if not self._guard():
                return
            if path == "/v1/health":
                if token_mode and (not self.headers.get("Authorization") or self._role() != "owner"):
                    return self._json({"status": "ok"})
                counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                          for t in ("media_items", "classifications", "extractions", "visits", "places", "stays")}
                return self._json({"status": "ok", "counts": counts, "glimmer": glimmer_status(),
                                   "remote_roles": remote_roles()})
            if path in AGENT_DOCS:  # how to use this API; no data, so no auth (like health)
                doc = DOCS_DIR / AGENT_DOCS[path][0]
                if not doc.exists():
                    return self._json({"error": "docs not installed"}, 404)
                return self._bytes(doc.read_bytes(), AGENT_DOCS[path][1])
            if not self._authed():
                return self._json({"error": "unauthorized"}, 401)
            try:
                tier = _tier_of(q)
                if self._role() == "agent":
                    tier = min(tier, 1)
                if tier == 0 and path not in ("/v1/search", "/v1/nearby", "/v1/visits", "/v1/places", "/v1/anchor"):
                    return self._json({"error": "aggregate results unavailable for this route"}, 403)
                if path == "/v1/status":
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    return self._json(owner_status(conn))
                if path == "/v1/search":
                    return self._json(self._search(q, tier))
                if path == "/v1/nearby":
                    return self._json(self._nearby(q, tier))
                if path == "/v1/visits":
                    return self._json(self._visits(q, tier))
                if re.fullmatch(r"/v1/visit/\d+", path):
                    return self._json(self._visit(int(path.split("/")[3]), tier))
                if path == "/v1/map":
                    if self._role() == "agent":
                        return self._json({"error": "map data has exact coordinates; owner token only"}, 403)
                    return self._bytes(self._map(), "application/json")
                if path == "/v1/places":
                    name = q.get("q", [""])[0]
                    if tier == 0:
                        total = conn.execute("SELECT count(*) FROM places WHERE name LIKE ?", (f"%{name}%",)).fetchone()[0]
                        return self._json({"count": total})
                    return self._json({"places": [_place_row(p, tier) for p in search_name(conn, name)]})
                if path == "/v1/anchor":
                    return self._json(self._anchor(q, tier))
                similar = re.fullmatch(r"/v1/media/(\d+)/similar", path)
                if similar:
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .embed import similar_photos

                    try:
                        return self._json(similar_photos(conn, int(similar[1]), int(q.get("limit", ["12"])[0])))
                    except LookupError as e:
                        return self._json({"error": str(e)}, 404)
                    except (ValueError, OverflowError) as e:
                        return self._json({"error": str(e)}, 400)
                if re.fullmatch(r"/v1/media/\d+/preview", path):
                    return self._preview(int(path.split("/")[3]), q.get("size", ["small"])[0])
                if match := re.fullmatch(r"/v1/labels/(sample|[0-9]{1,18})", path):
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .labels import form

                    try:
                        mid = None if match[1] == "sample" else int(match[1])
                        after = _positive(q, "after", 0) if "after" in q else None
                        return self._json(form(conn, mid, after))
                    except LookupError:
                        return self._json({"error": "no such photo"}, 404)
                if path == "/v1/lodging":
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .lodging import evidence

                    return self._json(evidence(conn))
                if path in ("/v1/history", "/v1/checkins"):
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .history import read
                    from .areas import AmbiguousArea
                    from .checkins import timeline

                    try:
                        return self._json(timeline(conn, q) if path == "/v1/checkins" else read(conn, q))
                    except AmbiguousArea as e:
                        return self._json({"error": str(e)}, 400)
                    except (ValueError, OverflowError):
                        return self._json({"error": "invalid history parameters"}, 400)
                    except LookupError as e:
                        return self._json({"error": str(e)}, 404)
                if path == "/v1/review/inbox":
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .review import inbox

                    return self._json(inbox(conn))
                if path == "/v1/review":
                    if self._role() != "owner":
                        return self._json({"error": "owner only"}, 403)
                    from .review import open_questions

                    return self._json({"questions": open_questions(conn, limit=min(_positive(q, "limit", 20), 100))})
                if path == "/v1/ask":
                    from .ask import ask as ask_engine
                    from .checkins import INTENT

                    if self._role() != "owner" and INTENT.search(q.get("q", [""])[0]):
                        return self._json({"error": "owner only"}, 403)

                    supplied = "lat" in q or "lon" in q
                    near_current = q.get("near", [""])[0] == "current" and not supplied
                    here = current.latest(conn) if near_current else None
                    lat, lon = _coordinates(q) if supplied else ((here["lat"], here["lon"]) if here else (None, None))
                    if q.get("agent", ["0"])[0] in ("1", "true"):
                        from .agent import run_agent

                        out = run_agent(conn, q.get("q", [""])[0], lat=lat, lon=lon)
                    else:
                        out = ask_engine(conn, q.get("q", [""])[0], lat=lat, lon=lon)
                    if near_current:
                        out["current_location"] = _location_age(conn)
                    if self._role() == "agent":
                        out = _for_agent(out)
                    return self._json(out)
                return self._json({"error": "not found"}, 404)
            except (KeyError, ValueError, OverflowError):
                return self._json({"error": "invalid request parameters"}, 400)
            except Exception as e:
                print(f"GET handler failed ({type(e).__name__})", file=sys.stderr)
                return self._json({"error": "request failed"}, 500)

        def _bytes(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=3600" if ctype == "image/jpeg" else "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            u = urlparse(self.path)
            path = u.path.rstrip("/")
            if not self._guard():
                return
            if not self._authed():
                return self._json({"error": "unauthorized"}, 401)
            if self._role() == "agent":
                return self._json({"error": "the agent token is read-only"}, 403)
            if not netguard.is_json(self.headers):
                return self._json({"error": "writes must be sent as application/json"}, 415)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 65536:
                    return self._json({"error": "invalid JSON body size"}, 413)
                data = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, RecursionError):
                return self._json({"error": "body must be JSON"}, 400)
            if not isinstance(data, dict):
                return self._json({"error": "body must be a JSON object"}, 400)
            if path == "/v1/current":
                try:
                    if any(isinstance(data[k], bool) for k in ("lat", "lon")):
                        raise ValueError
                    lat, lon = float(data["lat"]), float(data["lon"])
                except (KeyError, TypeError, ValueError, OverflowError):
                    return self._json({"error": "lat and lon must be numbers"}, 400)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    return self._json({"error": "lat/lon out of range"}, 400)
                acc = data.get("accuracy_m")
                if acc is not None:
                    try:
                        if type(acc) not in (int, float) or not math.isfinite(acc) or acc < 0:
                            raise ValueError
                        acc = float(acc)
                    except (ValueError, OverflowError):
                        return self._json({"error": "invalid location accuracy"}, 400)
                at = current.record(conn, lat, lon, acc)
                return self._json({"ok": True, "current_set": True, "as_of": at})
            if match := re.fullmatch(r"/v1/labels/([0-9]{1,18})", path):
                from .labels import StaleLabel, save

                try:
                    method = "sample" if data.get("sample") is True else "viewer"
                    return self._json(save(conn, int(match[1]), data, method=method))
                except LookupError:
                    return self._json({"error": "no such photo"}, 404)
                except StaleLabel:
                    return self._json({"error": "Labels changed. Reopen the photo to see the new labels."}, 409)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                except sqlite3.Error:
                    return self._json({"error": "Could not save. Please try again."}, 503)
            if path.startswith("/v1/review/"):
                try:
                    qid = int(path.removeprefix("/v1/review/"))
                    if not 0 < qid < 2**63:
                        raise ValueError
                except ValueError:
                    return self._json({"error": "bad question id"}, 400)
                from .review import answer_question

                try:
                    return self._json(answer_question(conn, qid, data.get("answer", ""), data.get("name")))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            return self._json({"error": "not found"}, 404)

        # -- endpoints -------------------------------------------------
        def _preview(self, media_id, size="small"):
            """Stripped JPEG of a photo's analysis copy (the original is never
            served): size=thumb (256 px), small (640 px, default), or large
            (1024 px). Bearer-protected like every /v1 route; never falls
            back to the unstripped analysis file."""
            from .images import PREVIEW_SIZES, ensure_preview

            if size not in PREVIEW_SIZES:
                return self._json({"error": f"size must be one of {', '.join(PREVIEW_SIZES)}"}, 400)
            r = conn.execute("SELECT content_hash FROM media_items WHERE id = ?", (media_id,)).fetchone()
            if r is None:
                return self._json({"error": "no such media"}, 404)
            f = ensure_preview(r["content_hash"], size)
            if f is None:
                return self._json({"error": "no analysis image for this media"}, 404)
            return self._bytes(f.read_bytes(), "image/jpeg")

        def _map(self):
            """Photo points + visits + trips for the PWA map (owner only), the
            same shape as `crumbs export-spike`. Cached until the store changes."""
            from .export_spike import export_geojson

            with map_lock:
                # Read the revision vector, features and summaries in one snapshot.
                conn.execute("SAVEPOINT map_read")
                try:
                    revisions = tuple(conn.execute(
                        """SELECT dataset, revision FROM revisions WHERE dataset IN
                           ('media_items','tz_estimates','classifications','visits',
                            'visit_media','trips','trip_visits') ORDER BY dataset"""))
                    view = conn.execute("SELECT sql FROM sqlite_temp_master WHERE name='current_classification'").fetchone()
                    key = (revisions, view)
                    if key not in map_cache:
                        body = json.dumps(export_geojson(conn), ensure_ascii=False, separators=(",", ":")).encode()
                        map_cache.clear()
                        map_cache[key] = body
                    return map_cache[key]
                finally:
                    conn.execute("RELEASE map_read")

        def _search(self, q, tier):
            text = q.get("q", [""])[0]
            cat = q.get("category", [None])[0]
            limit = min(_positive(q, "limit", 20), 100)
            rows = conn.execute(
                """SELECT m.id, m.rel_path, m.captured_local AS captured_at, m.gps_lat, m.gps_lon,
                          json_extract(c.labels_json, '$.category') AS category,
                          json_extract(c.labels_json, '$.evidence_types') AS evidence_types,
                          e.data_json AS extraction
                   FROM media_items m
                   LEFT JOIN current_classification c ON c.media_id = m.id
                   LEFT JOIN current_extraction e ON e.media_id = m.id
                   ORDER BY m.captured_local"""
            )
            out, total = [], 0
            for r in rows:
                if cat and r["category"] != cat:
                    continue
                if text:
                    hay = " ".join(filter(None, [r["rel_path"] if tier >= 2 else "", r["extraction"]])).lower()
                    if text.lower() not in hay:
                        continue
                total += 1
                if tier:
                    out.append(_media_row(r, tier))
                    if len(out) == limit:
                        break
            return {"results": out} if tier else {"count": total}

        def _nearby(self, q, tier):
            near = q.get("near", [""])[0]
            if near == "current":
                here = current.latest(conn)
                if here is None:
                    return {"error": "current location not set (owner device posts /v1/current)"}
                # Distance fields should not disclose more precision than the center.
                lat, lon = _round(here["lat"], tier), _round(here["lon"], tier)
            else:
                lat, lon = _coordinates(q)
            if lat is None or lon is None:
                return {"error": "current location unavailable"}
            radius = _positive(q, "radius_m", 1000)
            places = places_nearby(conn, lat, lon, radius, q.get("kind", [None])[0])
            if tier == 0:
                return {"count": len(places)}
            places = [_place_row(p, tier) for p in places]
            here = _location_age(conn) if near == "current" else None
            return {"places": places, "current_location_at": here["as_of"] if here else None,
                    "current_location": here}

        def _visits(self, q, tier):
            frm, to = q.get("from", [None])[0], q.get("to", [None])[0]
            rows = conn.execute("SELECT * FROM visits ORDER BY started_at").fetchall()
            out = []
            for v in rows:
                if frm and (not v["ended_at"] or v["ended_at"][:len(frm)] < frm):
                    continue
                if to and (not v["started_at"] or v["started_at"][:len(to)] > to):
                    continue
                d = dict(v)
                d["center_lat"], d["center_lon"] = _round(d["center_lat"], tier), _round(d["center_lon"], tier)
                out.append(d)
            return {"count": len(out)} if tier == 0 else {"visits": out}

        def _visit(self, visit_id, tier):
            v = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
            if v is None:
                return {"error": "no such visit"}
            photos = conn.execute(
                """SELECT m.id, m.rel_path, m.captured_local AS captured_at, m.gps_lat, m.gps_lon,
                          json_extract(c.labels_json, '$.category') AS category,
                          json_extract(c.labels_json, '$.evidence_types') AS evidence_types
                   FROM visit_media vm JOIN media_items m ON m.id = vm.media_id
                   LEFT JOIN current_classification c ON c.media_id = m.id
                   WHERE vm.visit_id = ? ORDER BY m.captured_local""", (visit_id,)).fetchall()
            cands = conn.execute(
                """SELECT p.name, p.kind, p.cuisine, vc.distance_m, vc.evidence, vc.status
                   FROM visit_place_candidates vc JOIN places p ON p.id = vc.place_id
                   WHERE vc.visit_id = ? ORDER BY vc.distance_m LIMIT 15""", (visit_id,)).fetchall()
            stays = conn.execute(
                "SELECT stay_id, center_distance_m, time_relation FROM visit_stays WHERE visit_id = ?", (visit_id,)).fetchall()
            d = dict(v)
            d["center_lat"], d["center_lon"] = _round(d["center_lat"], tier), _round(d["center_lon"], tier)
            return {"visit": d, "photos": [_media_row(r, tier) for r in photos],
                    "place_candidates": [dict(c) for c in cands], "stay_matches": [dict(s) for s in stays]}

        def _anchor(self, q, tier):
            """The demo query: 'what else was near <anchor> during <window>?'
            Anchor resolves by place-search name (or lat/lon); returns visits
            in the window whose center is within radius of the anchor, each
            with its candidate restaurants and photo categories."""
            name = q.get("name", [""])[0]
            radius = _positive(q, "radius_m", 1500)
            if name:
                hits = search_name(conn, name)
                if not hits:
                    return {"error": f"no cached place matching {name!r}; run places-fetch for that area or pass lat/lon"}
                anchor = hits[0]
                lat, lon = anchor["lat"], anchor["lon"]
            else:
                lat, lon = _coordinates(q)
                anchor = {"name": "coordinate anchor", "lat": lat, "lon": lon}
            frm, to = q.get("from", ["0000"])[0], q.get("to", ["9999"])[0]
            visits = []
            for v in conn.execute("SELECT * FROM visits WHERE center_lat IS NOT NULL ORDER BY started_at"):
                if not v["started_at"] or not v["ended_at"]:
                    continue
                if not (frm <= v["started_at"][:10] and v["ended_at"][:10] <= to):
                    continue
                d = haversine_m(lat, lon, v["center_lat"], v["center_lon"])
                if d > radius:
                    continue
                cands = conn.execute(
                    """SELECT p.name, p.kind, vc.distance_m, vc.evidence FROM visit_place_candidates vc
                       JOIN places p ON p.id = vc.place_id WHERE vc.visit_id = ? ORDER BY vc.distance_m LIMIT 5""",
                    (v["id"],)).fetchall()
                cats = conn.execute(
                    """SELECT json_extract(c.labels_json, '$.category') AS cat, COUNT(*) AS n
                       FROM visit_media vm JOIN current_classification c ON c.media_id = vm.media_id
                       WHERE vm.visit_id = ? GROUP BY cat""", (v["id"],)).fetchall()
                visits.append({"visit_id": v["id"], "started_at": v["started_at"], "ended_at": v["ended_at"],
                               "distance_to_anchor_m": round(d) if tier == 2 else round(d, -3), "photo_count": v["photo_count"],
                               "categories": {r["cat"]: r["n"] for r in cats},
                               "candidates": [dict(c) for c in cands]})
            if tier == 0:
                return {"visit_count": len(visits)}
            return {"anchor": _place_row(anchor, tier), "radius_m": radius, "window": [frm, to],
                    "visits": visits, "visit_count": len(visits)}

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8770):
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback and not os.environ.get("CRUMBS_API_TOKEN", "").strip():
        raise ValueError("CRUMBS_API_TOKEN is required when binding the API outside localhost")
    conn = db.connect(config.DB_PATH)
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    with ThreadingHTTPServer((host, port), make_handler(db.ThreadLocalConnection(config.DB_PATH))) as server:
        server.daemon_threads = True
        server.serve_forever()
