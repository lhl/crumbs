"""Run after npm run build with Playwright and Chromium. Only synthetic data."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event, Thread
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect

from asgi_server import live_api
from crumbs.images import MAGICK
from crumbs import api, config, db, descriptions, flighty, label_server, place_links, segments
from test_ask_review import build_store
from test_checkins import add as add_checkin
from test_flighty import flight, write_csv
from test_foursquare import checkin
from test_history import add_trip
from test_lodging import add_night
from test_place_links import attribute, source
from test_similarity import add_vectors


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@contextmanager
def serve(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def main(root):
    store = root / "synthetic.db"
    conn = db.connect(store)
    db.init_schema(conn)
    build_store(conn)
    add_trip(conn)
    add_vectors(conn)
    conn.execute("UPDATE media_items SET gps_lat=35.0,gps_lon=135.0 WHERE id<3")
    conn.execute("UPDATE review_questions SET priority=5 WHERE id=10")
    conn.commit()
    add_night(conn)
    with conn:
        conn.execute("UPDATE visits SET started_utc=datetime(started_at,'-9 hours'), ended_utc=datetime(ended_at,'-9 hours')")
    segments.build(conn)
    flights = root / "flights.csv"
    write_csv(flights, flight(Date="2025-11-24", **{"Gate Departure (Scheduled)": "2025-11-24T01:00",
                                                   "Gate Arrival (Scheduled)": "2025-11-24T14:00",
                                                   "Gate Departure (Actual)": "2025-11-24T01:05",
                                                   "Gate Arrival (Actual)": "2025-11-24T14:15"}))
    flighty.import_flighty(conn, flights)
    add_checkin(conn, key="before", name="Former Lodge", venue="old-id", when="2012-01-01 02:00:00")
    add_checkin(conn, key="before", name="Prior Inn", when="2012-01-01 02:00:00")
    for i in range(40):
        add_checkin(conn, key=f"other{i}", name="Other café", venue="b", when="2010-01-01 02:00:00")
    with conn:
        conn.execute("""INSERT INTO sync_state(provider,newest_id,full_at,full_readable,full_reported,latest_reported)
                        VALUES ('foursquare','omit-check-in-id',datetime('now'),42,44,45)""")
    attribute(conn, source(), pid=2)
    conn.execute("""INSERT INTO places(external_id,name,names_json,kind,lat,lon,source,sector)
                    VALUES ('synthetic-gallery','Cedar Arts Center','["Synthetic Grill"]','art_gallery',
                            35.00045,135,'synthetic','attraction')""")
    place_links.build(conn)
    with conn:
        analysis = dict.fromkeys(descriptions.Description.model_fields)
        analysis.update(caption="Grilled fish on a blue plate.", subjects=["food"], serving="plated",
                        dishes_visible=["fish"], privacy_cues=["people"])
        run = conn.execute("INSERT INTO runs(stage,created_by) VALUES ('describe','test')").lastrowid
        conn.execute("""INSERT INTO photo_descriptions(media_id,model,checkpoint,created_by,data_json,run_id)
                        VALUES (1,?,?,?,?,?)""", (*descriptions.active_key(), json.dumps(analysis), run))
        run = conn.execute("INSERT INTO runs(stage,created_by) VALUES ('import-sam','test')").lastrowid
        conn.execute("INSERT INTO region_scans(media_id,import_id,run_id,model,prompts_json) "
                     "VALUES(3,1,?,'sam-3.1','{}')", (run,))
        conn.execute("INSERT INTO regions(scan_id,prompt,score,coverage,width,height,x0,y0,x1,y1,mask_hash) "
                     "VALUES (1,'sign',.92,.1,160,120,40,30,120,65,'test')")
    conn.close()
    for i in (1, 2, 3):
        subprocess.run([MAGICK, "-size", "160x120", "xc:teal", str(root / f"hash{i}.jpg")], check=True)

    # Serve only application assets. Never expose local basemaps or exports here.
    dist = Path("web/dist")
    assert not (dist / "crumbs-data.json").exists() and not (dist / "photos").exists()
    site = root / "site"
    shutil.copytree(dist / "assets", site / "assets")
    shutil.copy(dist / "index.html", site)
    with patch.object(config, "DATA_DIR", root), patch.object(config, "ANALYSIS_DIR", root), \
            patch.dict(os.environ, {"CRUMBS_API_TOKEN": "", "CRUMBS_AGENT_TOKEN": ""}), \
            patch.object(api, "glimmer_status", return_value={"state": "offline"}), \
            patch("crumbs.foursquare.access_token", return_value="synthetic"), \
            patch("crumbs.foursquare.page", return_value=([checkin(12345)], 1)) as fetch, \
            live_api(api.create_app(db.ThreadLocalConnection(store))) as url, \
            serve(partial(Quiet, directory=str(site))) as web, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"), args=["--enable-unsafe-swiftshader"])
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(f"localStorage.crumbsApi = '{url}'")
        requests = []
        page.on("request", lambda req: requests.append(req.url))
        page.goto(web)
        page.set_default_timeout(8000)
        page.locator("#btn-status").click()
        expect(page.locator("#archive-content")).to_contain_text("Models and privacy")
        expect(page.locator("#archive-content")).to_contain_text("2 were unavailable")
        expect(page.locator("#archive-content")).to_contain_text("45 reported")
        expect(page.locator("#archive-content")).not_to_contain_text("omit-check-in-id")
        page.keyboard.press("Escape")
        expect(page.locator("#archive")).to_be_hidden()
        page.locator("#btn-history").click()
        expect(page.locator(".history-tile")).to_contain_text("Synthetic Grill")
        page.locator("#history-tools input").fill("grill")
        page.locator(".history-tile").click()
        page.get_by_text("See evidence", exact=True).click()
        expect(page.locator(".evidence-row")).to_contain_text("grilled fish")
        expect(page.locator(".meal-hint")).to_contain_text("Possible lunch · local time and visible dishes")
        clue = page.locator(".directory-clue")
        expect(clue).to_contain_text("Cedar Arts Center")
        expect(clue).to_contain_text("50 m")
        expect(clue).to_contain_text("Visit unverified")
        expect(page.locator("#history ol")).to_contain_text("gps 40 m")
        page.locator("#history-back").click()
        expect(page.locator("#history .ask-card")).to_have_count(1)
        page.locator("[data-section=trips]").click()
        page.locator(".history-tile").click()
        expect(page.locator("#history .ask-card")).to_have_count(2)
        expect(page.locator(".leg-list button")).to_contain_text("Near Kyoto")
        expect(page.locator(".leg-list button")).to_contain_text("1 GPS night")
        page.locator(".leg-list button").click()
        expect(page.locator("#history .ask-card")).to_have_count(2)
        expect(page.locator(".overnight")).to_contain_text("Check-in Inn")
        page.locator("#history-back").click()
        expect(page.locator(".leg-list button")).to_be_focused()
        page.locator(".trip-context > summary").click()
        expect(page.locator(".trip-context .plan")).to_have_count(4)
        expect(page.locator(".trip-context .overnight")).to_contain_text("Planned Inn")
        page.locator(".stay-review summary").click()
        expect(page.locator(".stay-review input")).to_have_value("")
        page.locator(".stay-review input").fill("Fictional Cottage")
        page.locator(".stay-confirm").click()
        expect(page.locator(".stay-review summary")).to_contain_text("You confirmed · Fictional Cottage")
        expect(page.locator(".leg-list button")).to_contain_text("1 confirmed")
        page.locator("[data-section=plans]").click()
        expect(page.locator("#history .plan")).to_have_count(4)
        expect(page.locator("#history-content")).to_contain_text("AAA → BBB")
        expect(page.locator("#history-content")).to_contain_text("JFK → LHR")
        expect(page.locator("#history-content")).to_contain_text("Scheduled · JFK 2025-11-24 01:00")
        expect(page.locator("#history-content")).to_contain_text("Actual · JFK 2025-11-24 01:05")
        expect(page.locator("#history-content")).to_contain_text("boarding unverified")
        page.locator("[data-section=stays]").click()
        expect(page.locator(".overnight")).to_contain_text("Check-in Inn")
        expect(page.locator(".stay-review summary")).to_contain_text("You confirmed · Fictional Cottage")
        page.locator(".stay-review summary").click()
        expect(page.locator(".stay-review input")).to_have_value("Fictional Cottage")
        page.locator(".stay-dismiss").click()
        expect(page.locator(".stay-review summary")).to_contain_text("not a stay")
        page.locator(".stay-review summary").click()
        page.locator(".stay-clear").click()
        expect(page.locator(".stay-review summary")).to_contain_text("Unconfirmed")
        page.get_by_text("Nearby lodging (2)").click()
        expect(page.locator(".overnight")).to_contain_text("Another Map Inn")
        page.locator(".stay-photo").click()
        expect(page.locator("#viewer")).to_be_visible()
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#btn-status").click()
        expect(page.locator("#archive-content")).to_contain_text("Last completed sync")
        assert page.evaluate("document.querySelector('#archive').scrollWidth <= innerWidth")
        page.route("**/v1/status", lambda r: r.fulfill(status=403, json={"error": "denied"}), times=1)
        page.locator("#archive-refresh").click()
        expect(page.locator("#archive-content")).to_contain_text("Owner access required")
        expect(page.locator("#archive-content")).not_to_contain_text("Last completed sync")
        page.locator("#archive-close").click()
        page.locator("[data-section=checkins]").click()
        expect(page.locator(".checkin-row")).to_have_count(40)
        assert page.evaluate("document.querySelector('#history').scrollWidth <= innerWidth")
        page.get_by_text("Older", exact=True).click()
        expect(page.locator(".checkin-row")).to_have_count(2)
        page.get_by_text("Newer", exact=True).click()
        expect(page.locator(".checkin-row")).to_have_count(40)
        page.get_by_label("Directory evidence").select_option("linked")
        expect(page.locator(".checkin-row")).to_have_count(2)
        expect(page.locator(".checkin-row").first).to_contain_text("Shared venue ID · Map Inn")
        expect(page.locator(".checkin-row").first).to_contain_text("name differs")
        assert page.evaluate("document.querySelector('#history').scrollWidth <= innerWidth")
        page.get_by_label("Check-in year").select_option("2012")
        expect(page.locator(".checkin-row")).to_have_count(1)
        expect(page.locator(".checkin-row")).to_contain_text("Prior Inn")
        page.get_by_text("2 here", exact=True).click()
        expect(page.locator(".checkin-row")).to_have_count(2)
        page.get_by_label("Search check-ins").fill("hotel")
        page.get_by_label("Search check-ins").press("Enter")
        expect(page.locator(".checkin-row")).to_have_count(1)
        expect(page.locator(".checkin-row")).to_contain_text("Check-in Inn")
        page.locator("[data-section=days]").click()
        page.get_by_label("Month", exact=True).select_option("2012-01")
        assert page.evaluate("document.querySelector('#history').scrollWidth <= innerWidth")
        page.locator("[data-day='2012-01-01']").click()
        expect(page.locator(".day-events")).to_contain_text("Prior Inn")
        expect(page.locator(".day-events")).to_contain_text("UTC+09:00")
        expect(page.locator("#history-status")).to_contain_text("0 visits")
        page.locator("#history-back").click()
        page.get_by_label("Month", exact=True).select_option("2025-11")
        page.locator("[data-day='2025-11-24']").click()
        expect(page.locator(".day-events")).to_contain_text("Planned Inn")
        expect(page.locator(".day-events")).to_contain_text("boarding unverified")
        page.locator("#history-back").click()
        page.get_by_label("Month", exact=True).select_option("2026-01")
        page.set_viewport_size({"width": 1280, "height": 720})
        page.locator("[data-day='2026-01-20']").click()
        page.get_by_text("See evidence", exact=True).click()
        page.locator(".evidence-row button").click()
        expect(page.locator(".v-meta")).to_contain_text("2026-01-20")
        page.get_by_label("Inferred SAM regions").select_option("0")
        expect(page.locator(".v-frame rect")).to_have_attribute("x", "40")
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_text("Zoom to region", exact=True).click()
        expect(page.locator(".v-regions")).to_contain_text("Cropped from analysis copy")
        page.wait_for_function("document.querySelector('.v-crop').naturalWidth > 0")
        assert page.evaluate("document.querySelector('#viewer').scrollWidth <= innerWidth")
        page.get_by_text("Whole photo", exact=True).click()
        expect(page.locator(".v-frame rect")).to_be_visible()
        page.set_viewport_size({"width": 1280, "height": 720})
        page.get_by_text("Similar photos", exact=True).click()
        expect(page.locator(".v-frame rect")).to_have_count(0)
        expect(page.locator(".v-related button")).to_have_count(2)
        expect(page.locator(".v-pos")).to_contain_text("cosine 0.800")
        page.keyboard.press("ArrowRight")
        expect(page.locator(".v-pos")).to_contain_text("cosine 0.600")
        page.get_by_text("Back to original", exact=True).click()
        expect(page.locator(".v-meta")).to_contain_text("2026-01-20")
        page.get_by_role("button", name="Label photo", exact=True).click()
        expect(page.locator("#labels input:checked")).to_have_count(0)
        page.locator('#labels input[value="food"]').check()
        page.locator('#labels input[value="dish"]').check()
        page.locator('#labels [name=dishes]').fill("grill, hot\nsoup")
        page.locator('#labels [name=extra]').fill("plate")
        page.locator('#labels [name=visible_name]').fill("SYNTHETIC")
        page.locator('#labels [name=no_name]').check()
        expect(page.locator('#labels [name=visible_name]')).to_be_disabled()
        page.locator('#labels [name=no_name]').uncheck()
        page.get_by_role("button", name="Save label").click()
        expect(page.locator("#label-message")).to_contain_text("Label saved")
        page.keyboard.press("Escape")
        expect(page.locator("#viewer")).to_be_visible()
        page.get_by_role("button", name="Label photo", exact=True).click()
        expect(page.locator("#labels input:checked")).to_have_count(2)
        expect(page.locator('#labels [name=dishes]')).to_have_value("grill, hot\nsoup")
        expect(page.locator('#labels [name=extra]')).to_have_value("plate")
        expect(page.locator('#labels [name=visible_name]')).to_have_value("SYNTHETIC")
        page.locator("#label-close").click()
        page.keyboard.press("Escape")
        page.locator("#btn-review").click()
        expect(page.locator("#history")).to_be_hidden()
        expect(page.locator("#inbox-status")).to_contain_text("2 left")
        expect(page.locator("#inbox .candidate")).to_contain_text("Synthetic Grill")
        page.locator("#inbox .card-thumb").first.click()
        expect(page.locator("#viewer")).to_be_visible()
        page.wait_for_function("document.querySelector('.v-img').naturalWidth > 0")
        page.keyboard.press("Escape")
        page.locator("#inbox [data-answer=confirm]").click()
        expect(page.locator("#inbox-status")).to_contain_text("1 left")
        expect(page.locator("#inbox-history")).to_contain_text("confirmed")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#inbox input").fill("Synthetic Tea")
        page.locator("#inbox [data-answer=name]").click()
        expect(page.locator("#inbox-status")).to_contain_text("0 left")
        expect(page.locator("#inbox-history")).to_contain_text("Synthetic Tea")
        page.locator("#label-sample").click()
        expect(page.locator("#label-summary")).to_contain_text("1 / 3 labeled")
        expect(page.locator("#labels input:checked")).to_have_count(0)
        assert page.evaluate("document.querySelector('#labels').scrollWidth <= innerWidth")
        page.locator("#labels").get_by_text("Skip", exact=True).click()
        expect(page.locator("#labels img")).to_have_attribute("src", url + "/v1/media/2/preview?size=large")
        page.locator('#labels input[value="trip"]').check()
        page.get_by_role("button", name="Save and next").click()
        expect(page.locator("#label-summary")).to_contain_text("2 / 3 labeled")
        expect(page.locator("#label-message")).to_contain_text("End of sample")
        page.locator("#label-close").click()
        page.locator("#btn-history").click()
        expect(page.locator("#inbox")).to_be_hidden()
        page.locator("[data-section=places]").click()
        expect(page.locator(".history-tile")).to_have_count(2)
        page.locator(".history-tile").first.click()
        expect(page.locator("#history .src")).to_contain_text("you named it")
        page.get_by_text("See evidence", exact=True).click()
        expect(page.locator(".evidence-row")).to_contain_text("matcha parfait")
        assert page.evaluate("document.querySelector('#history').scrollWidth <= innerWidth")
        page.locator("[data-section=photos]").click()
        expect(page.locator(".photo-match")).to_have_count(3)
        assert page.evaluate("document.querySelector('#history').scrollWidth <= innerWidth")
        search = page.get_by_label("Search photos", exact=True)
        search.fill("BLUE soup")
        search.press("Enter")
        match = page.locator(".photo-match")
        expect(match).to_have_count(1)
        expect(match).to_contain_text("Grilled fish on a blue plate.")
        expect(match).to_contain_text("miso soup")
        match.locator("img").click()
        expect(page.locator("#viewer")).to_be_visible()
        page.keyboard.press("Escape")
        match.get_by_text("See evidence").click()
        page.get_by_text("Inferred cues", exact=True).click()
        expect(page.locator(".description")).to_contain_text("privacy cues · people")
        page.locator("#history-back").click()
        expect(search).to_have_value("BLUE soup")
        search.fill("")
        page.get_by_label("Photo scope").select_option("undated")
        expect(page.locator("#history-status")).to_contain_text("No matches")
        page.locator("#history-close").click()
        page.locator("#ask-q").fill("where did I have grilled fish?")
        page.locator("#ask-btn").click()
        expect(page.locator("#ask-answer")).to_contain_text("you confirmed")
        page.locator("#ask-q").fill("What did I have for lunch in Kyoto on 2025-11-24?")
        page.locator("#ask-btn").click()
        expect(page.locator("#ask-answer")).to_contain_text("Possible lunch · 12:10")
        expect(page.locator("#ask-answer")).to_contain_text("grilled fish")
        expect(page.locator("#ask-answer")).not_to_contain_text("miso soup")
        page.locator("#ask-q").fill("Where did I stay in Kyoto in November 2025?")
        page.locator("#ask-btn").click()
        expect(page.locator(".ask-night")).to_contain_text("Possible overnight stop")
        expect(page.locator(".ask-night")).to_contain_text("Plan · Planned Inn")
        page.get_by_text("See night").click()
        expect(page.locator(".stay-review summary")).to_be_focused()
        expect(page.locator(".overnight")).to_contain_text("near Kyoto")
        page.locator("#history-close").click()
        page.locator("#ask-q").fill("When did I check in at Former Lodge in Kyoto in January 2012?")
        page.locator("#ask-btn").click()
        expect(page.locator(".ask-checkin")).to_contain_text("Prior Inn")
        expect(page.locator(".ask-checkin")).to_contain_text("Earlier record · Former Lodge · venue ID differs")
        expect(page.locator(".ask-checkin")).to_contain_text("UTC+09:00")
        page.get_by_text("Open matching check-ins").click()
        expect(page.locator(".checkin-row")).to_have_count(1)
        expect(page.locator(".checkin-row")).to_contain_text("Earlier record · Former Lodge")
        expect(page.get_by_label("Check-in area")).to_have_value("Kyoto")
        expect(page.get_by_label("Check-in month")).to_have_value("01")
        expect(page.get_by_label("Check-in year")).to_have_value("2012")
        page.get_by_text("All check-ins", exact=True).click()
        expect(page.locator(".checkin-row")).to_have_count(40)
        page.locator("#history-close").click()
        expect(page.locator("#stats")).to_contain_text("Live from the local API")
        page.locator("#btn-status").click()
        sync = page.locator(".archive-sync")
        expect(sync).to_contain_text("Contacts Foursquare")
        fetch.assert_not_called()
        paused = Event()
        proceed = Event()

        def hold_page(*_):
            paused.set()
            assert proceed.wait(8)
            return [checkin(12345)], 1

        fetch.side_effect = hold_page
        try:
            sync.locator("button").click()
            assert paused.wait(3)
            expect(sync.locator("button")).to_be_disabled()
            page.keyboard.press("Escape")
            page.locator("#btn-status").click()
            expect(sync).to_contain_text("Syncing")
            expect(sync.locator("button")).to_be_disabled()
        finally:
            proceed.set()
        expect(sync).to_contain_text("1 read · 1 new · 0 updated")
        fetch.side_effect = None
        assert page.evaluate("document.querySelector('#archive').scrollWidth <= innerWidth")
        assert page.locator(".archive-row strong").evaluate_all(
            "(items) => items.every(i => i.offsetHeight < 2 * parseFloat(getComputedStyle(i).fontSize))")
        sync.locator("button").click()
        expect(sync).to_contain_text("1 read · 0 new · 0 updated")
        assert fetch.call_count == 2
        page.keyboard.press("Escape")
        conn = db.connect(store)
        with conn:
            conn.execute("""INSERT INTO media_items(content_hash,source_path,rel_path,captured_local,captured_precision,
                         captured_at_source,import_id) VALUES ('day','omit','omit','2012-02-03 00:00:00','day','path-date',1)""")
        conn.close()
        shutil.copy(root / "hash1.jpg", root / "day.jpg")
        page.locator("#btn-history").click()
        page.locator("[data-section=days]").click()
        page.get_by_label("Month", exact=True).select_option("2012-02")
        page.locator("[data-day='2012-02-03']").click()
        page.get_by_text("Date only · path-date").click()
        expect(page.locator(".v-meta")).to_contain_text("2012-02-03")
        expect(page.locator(".v-meta")).not_to_contain_text("00:00")
        page.keyboard.press("Escape")
        page.locator("#history-close").click()
        page.route("**/v1/health", lambda r: r.fulfill(json={
            "status": "ok", "counts": {"media_items": 3}, "remote_roles": ["general", "vision"],
            "glimmer": {"state": "ready", "model": "synthetic"},
        }))
        page.reload()
        expect(page.locator("#agent-note")).to_contain_text("sends questions")
        expect(page.locator("#agent-note")).to_contain_text("may send photos")
        expect(page.locator("#ask-agent")).to_be_enabled()
        expect(page.locator("#ask-agent")).not_to_be_checked()
        page.locator("#ask-agent").check()
        expect(page.locator("#ask-agent")).to_be_checked()
        page.unroute("**/v1/health")
        page.route("**/v1/map", lambda route: route.fulfill(status=403, json={"error": "owner only"}))
        page.reload()
        expect(page.locator("#stats")).to_contain_text("0 mapped photos")
        expect(page.locator("#stats")).to_contain_text("Owner access required")
        expect(page.locator("#btn-stress")).to_be_hidden()
        assert not any("crumbs-data.json" in u for u in requests)
        requests.clear()
        page.locator("#map-mode").click()
        expect(page.locator("#stats")).to_contain_text("126 mapped photos")
        expect(page.locator("#stats")).to_contain_text("Synthetic sample")
        expect(page.locator("#btn-history")).to_be_hidden()
        expect(page.locator("#btn-status")).to_be_hidden()
        expect(page.locator("#ask-box")).to_be_hidden()
        assert not any("/v1/" in u for u in requests)
        quick = root / "quick.db"
        conn = db.connect(quick)
        db.init_schema(conn)
        build_store(conn)
        add_night(conn)
        conn.close()
        with serve(label_server.make_handler(db.ThreadLocalConnection(quick), "test")) as labeler:
            page.goto(labeler + "/?token=test")
            expect(page.locator("#meta")).to_contain_text("#1")
            assert page.url == labeler + "/"
            page.wait_for_function("document.querySelector('#photo').naturalWidth > 0")
            page.locator("#dishes").fill("miso soup")
            page.locator("#place").fill("Synthetic Grill")
            page.locator("#no-name").check()
            page.route("**/api/label", lambda r: r.fulfill(status=503, json={"error": "Try again"}), times=1)
            page.locator("#save").click()
            expect(page.locator("#message")).to_contain_text("Try again")
            expect(page.locator("#meta")).to_contain_text("#1")
            page.keyboard.press("Enter")
            expect(page.locator("#meta")).to_contain_text("#3")
            page.locator("#back").click()
            expect(page.locator("#place")).to_have_value("Synthetic Grill")
            expect(page.locator("#dishes")).to_have_value("miso soup")
            expect(page.locator("#no-name")).to_be_checked()
            page.locator("#skip").click()
            expect(page.locator("#meta")).to_contain_text("#3")
            page.locator("#skip").click()
            expect(page.locator("#meta")).to_contain_text("#2")
            page.locator("#skip").click()
            expect(page.locator("#save")).to_be_disabled()
            page.locator("#back").click()
            expect(page.locator("#meta")).to_contain_text("#2")

        assert not errors, errors
        browser.close()
    print("Browser history, review, viewer and Ask passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp))
