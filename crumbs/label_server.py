"""Labeling helper (DAT-07): a tiny local web UI for fast human labels.

Design for labeling speed: one photo per screen, the model's current
classification and the visit's place candidates shown as *suggestions*,
one click (or key) to confirm/correct. Priority order puts the most
valuable items first: food photos, then model-unknowns, then everything
else. Labels are append-only rows in `labels` (field/value/source='user');
nothing is overwritten, so label history is itself auditable.

Serves only on localhost by default. This is a data-collection tool for
the corpus owner, not a product surface. A non-loopback bind (phone
labeling) requires a token: CRUMBS_LABEL_TOKEN, or a random one generated
at startup and printed as part of the URL. The first visit with
`?token=...` sets a cookie, and every later request checks it. Without a
token (loopback), requests from non-local pages are refused (netguard.py).

For phone labeling over a slow link, /img/ serves an optimized preview
(640 px long edge, quality 68) generated once with ImageMagick into
CRUMBS_DATA_DIR/previews/, not the 1024 px analysis JPEG. Previews are private and never fall back to originals.
"""

import json
import os
import secrets
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

from .images import ensure_preview
from . import config, db, labels, netguard


def geolocate(conn, lat, lon) -> dict:
    """Location context for one photo: offline city/region/country (geo.py,
    GeoNames data on disk; coordinates never leave the machine) plus the
    nearest cached place within 50 km."""
    from .geo import locate
    from .places import nearest_name

    out = {"lat": round(lat, 5), "lon": round(lon, 5)}
    hit = locate(lat, lon)
    if hit:
        out.update(city=hit["city"], region=hit["region"], country=hit["country"])
    nearest = nearest_name(conn, lat, lon)
    if nearest:
        out["nearest_place"] = nearest[0]
        out["nearest_place_m"] = round(nearest[1])
    return out


PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Crumbs labeler</title>
<style>
 [hidden]{display:none!important} body{font-family:system-ui;margin:.6rem auto;max-width:1240px;padding:0 .8rem;background:#111;color:#eee}
 img{width:100%;max-height:74vh;object-fit:contain;background:#000;border-radius:8px}
 .row{display:flex;gap:.5rem;flex-wrap:wrap;margin:.6rem 0}
 .layout{display:flex;gap:1rem;align-items:flex-start}
 .photocol{flex:1.5;min-width:0}
 .controls{flex:1;min-width:290px}
 .cols{display:grid;grid-template-columns:1fr 1fr;gap:.8rem}
 .stack{display:flex;flex-direction:column;gap:.35rem}
 .stack button{text-align:left;padding:.45rem .6rem}
 h3{margin:.1rem 0 .4rem;font-size:.85rem;color:#aaa;font-weight:600;text-transform:uppercase;letter-spacing:.04em}
 button{padding:.55rem .9rem;border-radius:8px;border:1px solid #555;background:#222;color:#eee;cursor:pointer;font-size:1rem}
 button.good{background:#14532d} button.bad{background:#7f1d1d}
 input{background:#222;color:#eee;border:1px solid #555;border-radius:6px;padding:.5rem;width:100%;box-sizing:border-box}
 label{display:block;margin-top:.55rem}
 .muted{color:#aaa} .card{background:#1b1b1b;border:1px solid #333;border-radius:10px;padding:.8rem}
 @media (max-width:760px){.layout{flex-direction:column}.controls{min-width:0;width:100%}img{max-height:42vh}}
</style>
<h1>🥖 Crumbs labeler <span class="muted" id="prog"></span></h1>
<div class="card">
 <div class="layout">
  <div class="photocol">
   <div id="meta" class="muted"></div>
   <img id="photo" alt="">
   <div id="suggest"></div>
   <div id="loc" class="muted"></div>
  </div>
  <div class="controls">
   <div id="message" role="alert"></div>
   <div class="cols">
    <div><h3>Category · keys 1-5</h3><div class="stack" id="cats"></div></div>
    <div><h3>Evidence · letter keys</h3><div class="stack" id="evs"></div></div>
   </div>
   <label><input type="checkbox" id="ev-complete" style="width:auto"> I checked all standard evidence options.
     Every unselected option is absent.</label>
   <label>New evidence labels (comma-separated)<input id="evnew" placeholder="e.g. pet, screenshot, ticket"></label>
   <label>Dishes (comma-separated, if any)<input id="dishes" placeholder="e.g. grilled fish set, tonkotsu ramen"></label>
   <label>Place name (if you know it)<input id="place" placeholder="e.g. Yudofu Sagana"></label>
   <label>Venue name visible in the photo (copy exactly)<input id="visible-name" maxlength="250"></label>
   <label><input type="checkbox" id="no-name" style="width:auto"> No legible venue name</label>
   <div class="row">
     <button id="back">\u2190 Back</button>
     <button class="good" id="save">Save + next (Enter)</button>
     <button id="skip">Skip (s / \u2192)</button>
   </div>
   <details><summary class="muted">Definitions &amp; examples</summary>
   <p class="muted">Category = the scene: <b>sightseeing</b> landmark/viewpoint/tourist spot · <b>trip</b> away-from-home travel context (transit, hotel, street abroad, restaurant while traveling) · <b>personal</b> everyday life at home/locally (people, home, everyday objects/restaurants — <i>not</i> 'private') · <b>food</b> dish or meal · <b>other</b> you know what it is but it fits none (object/tchotchke, screenshot, document, pet). 'unknown' is the model's word for abstaining — humans label <b>other</b> instead. A menu photo = food + menu evidence; a tchotchke at a restaurant = trip (if traveling) or personal (if local) + interior evidence. Selections start from the model's suggestion and stay highlighted until you change them.</p>
   </details>
  </div>
 </div>
</div>
<script>
history.replaceState(null, '', '/');
let cur = null, chosen = null, evSel = new Set();
let hist = [], hidx = -1;  // visited media_ids, for Back/Forward
const CATS = ['sightseeing','trip','personal','food','other'];
const EVS = ['dish','menu','receipt','sign','storefront','interior','lodging','landmark','people','nature','document','other'];
const EVKEYS = {dish:'d',menu:'m',receipt:'c',sign:'g',storefront:'t',interior:'i',lodging:'h',landmark:'k',people:'p',nature:'n',document:'o',other:'x'};
function modelCategory(c) { return CATS.includes(c) ? c : 'other'; }
function show(d) {
  document.getElementById('prog').textContent = `— ${d.labeled} labeled / ${d.total} total`;
  cur = d.item;
  document.getElementById('save').disabled = !cur;
  document.getElementById('skip').disabled = !cur;
  document.getElementById('back').disabled = hidx<=0;
  document.querySelector('.cols').parentElement.querySelectorAll('.cols, label').forEach(el => el.hidden = !cur);
  if (!cur) {
    document.getElementById('loc').textContent = '';
    document.getElementById('suggest').textContent = ''; document.getElementById('meta').textContent = 'Queue empty. Done!'; document.getElementById('photo').removeAttribute('src'); return; }
  chosen = cur.user_category ? modelCategory(cur.user_category) : modelCategory(cur.category);
  evSel = new Set(cur.user_category ? (cur.user_evidence || []) : (cur.evidence_types || []));
  document.getElementById('ev-complete').checked = !!cur.evidence_complete;
  document.getElementById('photo').src = '/img/' + cur.media_id + '.jpg';
  document.getElementById('meta').textContent = `#${cur.media_id} · ${cur.captured_at || 'no time'}` + (cur.user_category ? ` · your label: ${cur.user_category} (saving adds a revision)` : '');
  document.getElementById('suggest').textContent =
    `Model · ${cur.category || 'no prediction'} · evidence · ${(cur.evidence_types||[]).join(', ') || '—'}` +
    (cur.candidates?.length ? ` · Place candidates · ${cur.candidates.map(c=>`${c.name} (${Math.round(c.distance_m)}m)`).join(' · ')}` : '');
  const L = cur.location;
  document.getElementById('loc').textContent = !L ? '📍 no GPS for this photo' :
    `📍 ${[L.city, L.region, L.country].filter(Boolean).join(', ') || 'unknown area'} · ${L.lat}, ${L.lon}` +
    (L.nearest_place ? ` · nearest place: ${L.nearest_place} (${L.nearest_place_m} m)` : '') + ' · offline approx.';
  document.getElementById('dishes').value = cur.user_dishes.join(', ');
  document.getElementById('place').value = cur.user_place;
  const visible = document.getElementById('visible-name'), absent = document.getElementById('no-name');
  visible.value = cur.user_visible_name || '';
  visible.disabled = absent.checked = cur.user_visible_name === '';
  absent.onchange = () => { visible.disabled = absent.checked; };
  document.getElementById('evnew').value = '';
  renderCats(); renderEvs();
}
function renderEvs() {
  const el = document.getElementById('evs'); el.innerHTML = '';
  [...new Set([...EVS, ...evSel])].forEach(ev => {
    const b = document.createElement('button');
    b.textContent = (EVKEYS[ev] ? EVKEYS[ev] + ' · ' : '') + ev;
    if (evSel.has(ev)) b.className = 'good';
    b.onclick = () => { evSel.has(ev) ? evSel.delete(ev) : evSel.add(ev); renderEvs(); };
    el.appendChild(b);
  });
}
function renderCats() {
  const el = document.getElementById('cats'); el.innerHTML = '';
  CATS.forEach((c, i) => {
    const b = document.createElement('button');
    b.textContent = `${i+1} ${c}` + (c === cur.category ? ' (model)' : '');
    if (c === chosen) b.className = 'good';
    b.onclick = () => { chosen = c; renderCats(); };
    el.appendChild(b);
  });
}
let busy = false;
const statusLine = document.getElementById('message');
async function run(action) {
  if (busy) return;
  busy = true;
  document.querySelector('.controls').inert = true;
  statusLine.textContent = '';
  try { await action(); }
  catch (error) { statusLine.textContent = error.message || 'Request failed. Try again.'; }
  finally {
    document.querySelector('.controls').inert = false;
    busy = false;
  }
}
async function move(index) {
  if (index < 0) return;
  const prior = index < hist.length;
  const r = await fetch(prior ? '/api/item/' + hist[index] : '/api/next?exclude=' + hist.join(','));
  if (!r.ok) throw new Error('Could not load photo. Try again.');
  const d = await r.json();
  if (d.item && !prior) hist.push(d.item.media_id);
  hidx = index;
  show(d);
}
function advance() { return run(() => move(Math.min(hist.length, hidx+1))); }
function back() { return run(() => move(hidx-1)); }
function save() {
  if (!cur) return;
  return run(async () => {
    const extra = document.getElementById('evnew').value.split(',').map(s=>s.trim().toLowerCase()).filter(Boolean);
    const body = { media_id: cur.media_id, revision: cur.revision, category: chosen,
      evidence: [...new Set([...evSel, ...extra])],
      evidence_complete: document.getElementById('ev-complete').checked,
      dishes: document.getElementById('dishes').value.split(',').map(s=>s.trim()).filter(Boolean),
      place: document.getElementById('place').value.trim(),
      visible_name: document.getElementById('no-name').checked ? '' : document.getElementById('visible-name').value.trim() || null };
    const r = await fetch('/api/label', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    if (!r.ok) {
      const result = await r.json().catch(() => ({}));
      throw new Error(result.error || 'Could not save. Check your connection and try again.');
    }
    cur.revision = (await r.json()).revision;
    try { await move(hidx+1); }
    catch { throw new Error('Saved. Press Skip to retry loading the next photo.'); }
  });
}
document.getElementById('save').onclick = save;
document.getElementById('skip').onclick = advance;
document.getElementById('back').onclick = back;
document.addEventListener('keydown', (e) => {
  if (busy || e.repeat) return;
  if (!cur) { if (e.key === 'ArrowLeft') back(); return; }
  if (e.target.tagName === 'INPUT') { if (e.key === 'Enter') save(); return; }
  const i = ['1','2','3','4','5'].indexOf(e.key);
  if (i >= 0) { chosen = CATS[i]; renderCats(); return; }
  if (e.key === 'Enter') { e.preventDefault(); save(); return; }
  if (e.key === 'ArrowRight') { advance(); return; }
  if (e.key === 'ArrowLeft') { back(); return; }
  if (e.key === 's') { advance(); return; }
  const ev = Object.keys(EVKEYS).find(k => EVKEYS[k] === e.key.toLowerCase());
  if (ev) { evSel.has(ev) ? evSel.delete(ev) : evSel.add(ev); renderEvs(); }
});
advance();
</script>"""


_ITEM_SQL = """SELECT m.id AS media_id, m.captured_local AS captured_at, m.gps_lat, m.gps_lon,
                  json_extract(c.labels_json, '$.category') AS category,
                  json_extract(c.labels_json, '$.evidence_types') AS evidence_types
           FROM media_items m
           LEFT JOIN current_classification c ON c.media_id = m.id"""


def _next_row(conn, cache, exclude=()):
    """Only the ranked IDs are cached. Recheck labels and exclusions for each request."""
    conn.execute("SAVEPOINT label_queue")
    try:
        revisions = tuple(r[0] for r in conn.execute(
            "SELECT revision FROM revisions WHERE dataset IN ('media_items','classifications') ORDER BY dataset"))
        view = conn.execute("SELECT sql FROM sqlite_temp_master WHERE name='current_classification'").fetchone()
        key = revisions, view[0]
        if key not in cache:
            ids = [r[0] for r in conn.execute(
                """SELECT m.id FROM media_items m LEFT JOIN current_classification c ON c.media_id=m.id
                   ORDER BY CASE json_extract(c.labels_json, '$.category')
                     WHEN 'food' THEN 0 WHEN 'unknown' THEN 1 ELSE 2 END, m.id""")]
            cache.clear()
            cache[key] = ids
        skip = {int(x) for x in exclude}
        skip.update(r[0] for r in conn.execute("SELECT media_id FROM labels WHERE field='category' AND source='user'"))
        mid = next((m for m in cache[key] if m not in skip), None)
        return conn.execute(_ITEM_SQL + " WHERE m.id=?", (mid,)).fetchone() if mid is not None else None
    finally:
        conn.execute("RELEASE label_queue")


def _build_item(conn, row):
    r = dict(row)
    r["evidence_types"] = json.loads(r["evidence_types"]) if r["evidence_types"] else []
    (visit_id,) = conn.execute(
        "SELECT visit_id FROM visit_media WHERE media_id = ?", (r["media_id"],)
    ).fetchone() or (None,)
    cands = []
    if visit_id is not None:
        cands = [dict(x) for x in conn.execute(
            """SELECT p.name, vc.distance_m, vc.evidence FROM visit_place_candidates vc
               JOIN places p ON p.id = vc.place_id WHERE vc.visit_id = ?
               ORDER BY vc.distance_m LIMIT 6""", (visit_id,))]
    r["candidates"] = cands
    r["location"] = geolocate(conn, r["gps_lat"], r["gps_lon"]) if r["gps_lat"] is not None else None
    user = labels.read(conn, r["media_id"])
    r.update(revision=user["revision"], user_category=user["category"], user_evidence=user["evidence"],
             evidence_complete=user["evidence_complete"],
             user_dishes=user["dishes"], user_place=user["place"], user_visible_name=user["visible_name"])
    del r["gps_lat"], r["gps_lon"]
    return r


def _counts(conn):
    (total,) = conn.execute("SELECT COUNT(*) FROM media_items").fetchone()
    (labeled,) = conn.execute("SELECT COUNT(DISTINCT media_id) FROM labels WHERE field = 'category' AND source='user'").fetchone()
    return labeled, total


COOKIE = "crumbs_label"


def make_handler(conn, token: str | None = None):
    import hmac
    from http.cookies import CookieError, SimpleCookie
    from urllib.parse import parse_qs, urlparse

    queue = {}

    class Handler(BaseHTTPRequestHandler):
        timeout = 15  # An abandoned connection must not hold the single-user server indefinitely.

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Moving to the next photo can cancel the previous preview.
                self.close_connection = True

        def log_message(self, format, *args):
            pass

        def _supplied_token(self):
            q = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            if q and self.command == "GET" and urlparse(self.path).path == "/":
                return q, True
            try:
                jar = SimpleCookie(self.headers.get("Cookie", ""))
            except CookieError:
                return "", False
            return (jar[COOKIE].value if COOKIE in jar else ""), False

        def _allowed(self):
            """Token check (non-loopback binds) or local-page check (loopback)."""
            if self.headers.get("Sec-Fetch-Site") == "cross-site" or not netguard.request_allowed(self.headers, bool(token)):
                self.send_error(403, "request from a non-local page refused")
                return False
            if not token:
                return True
            supplied, from_query = self._supplied_token()
            if not hmac.compare_digest(supplied.encode(), token.encode()):
                self.send_error(401, "labeler token required: open the URL printed at startup")
                return False
            self._set_cookie = from_query
            return True

        def end_headers(self):
            if getattr(self, "_set_cookie", False):
                self.send_header("Set-Cookie", f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/")
                self._set_cookie = False
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            super().end_headers()

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._allowed():
                return
            path = urlparse(self.path).path
            if path == "/":
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if match := re.fullmatch(r"/img/([0-9]{1,18})\.jpg", path):
                row = conn.execute("SELECT content_hash FROM media_items WHERE id=?", (int(match[1]),)).fetchone()
                f = ensure_preview(row[0]) if row else None
                if f is None:
                    return self.send_error(404)
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if match := re.fullmatch(r"/api/item/([0-9]{1,18})", path):
                row = conn.execute(_ITEM_SQL + " WHERE m.id = ?", (int(match[1]),)).fetchone()
            elif path == "/api/next":
                qs = parse_qs(urlparse(self.path).query)
                exclude = [x for x in qs.get("exclude", [""])[0].split(",") if re.fullmatch(r"[0-9]{1,18}", x)]
                row = _next_row(conn, queue, exclude)
            else:
                return self.send_error(404)
            labeled, total = _counts(conn)
            self._json({"item": _build_item(conn, row) if row else None, "labeled": labeled, "total": total})

        def do_POST(self):
            if not self._allowed():
                return
            if not netguard.is_json(self.headers):
                self.send_error(415, "labels must be sent as application/json")
                return
            if self.path != "/api/label":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= 65536:
                    return self._json({"error": "invalid JSON body size"}, 413)
                data = json.loads(self.rfile.read(length))
            except (ValueError, RecursionError):
                return self._json({"error": "body must be JSON"}, 400)
            if not isinstance(data, dict):
                return self._json({"error": "body must be a JSON object"}, 400)
            try:
                saved = labels.save(conn, data.get("media_id", 0), data)
            except ValueError as error:
                return self._json({"error": str(error)}, 400)
            except LookupError:
                return self._json({"error": "no such photo"}, 404)
            except labels.StaleLabel:
                return self._json({"error": "Labels changed. Reopen this photo before editing."}, 409)
            except sqlite3.Error:
                return self._json({"error": "Could not save. Try again."}, 503)
            self._json({"ok": True, "revision": saved["revision"]})

    return Handler


def label_token(host: str) -> str | None:
    """None on loopback; otherwise CRUMBS_LABEL_TOKEN or a fresh random token."""
    if host in netguard.LOOPBACK_NAMES:
        return None
    return os.environ.get("CRUMBS_LABEL_TOKEN", "").strip() or secrets.token_urlsafe(18)


def serve(host: str = "127.0.0.1", port: int = 8765, token: str | None = None):
    if host not in netguard.LOOPBACK_NAMES and not (token or "").strip():
        raise ValueError("non-loopback labeler requires a token")
    conn = db.connect(config.DB_PATH)
    db.init_schema(conn)
    HTTPServer((host, port), make_handler(conn, token)).serve_forever()
