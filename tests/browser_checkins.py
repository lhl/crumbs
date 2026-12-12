"""Synthetic check-in and photo associations through the owner interface."""

from contextlib import closing

from playwright.sync_api import expect

from asgi_server import live_api
from crumbs import api, db
from test_checkins import add, fixture
from test_checkin_overlaps import split


def photo_overlaps(browser, root, web, errors):
    store = root / "overlap.db"
    with closing(fixture()) as c, closing(db.connect(store)) as target:
        split(c)
        add(c, "first", "<Tea>", "2025-11-24 03:00:00", venue="omit-tea")
        c.backup(target)
    with live_api(api.create_app(db.ThreadLocalConnection(store))) as base:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(f"localStorage.crumbsApi = '{base}'")
        page.set_default_timeout(8000)
        page.goto(web)
        page.locator("#btn-history").click()
        page.locator("[data-section=checkins]").click()
        view = page.get_by_label("Check-in view")
        view.select_option("stops")
        box = page.locator(".checkin-summary")
        box.locator("summary").click()
        expect(box).to_contain_text("Several nearby venues (1)")
        expect(box).to_contain_text("Several venues and photo stops (1)")
        box.get_by_text("Inspect photo overlaps").click()
        photos = page.locator("[aria-label='Check-in photos']")
        expect(photos).to_have_value("overlap")
        expect(view).to_have_value("")
        rows = page.locator(".checkin-row")
        expect(rows).to_have_count(2)
        top = rows.first
        expect(top).to_contain_text("Several venues and photo stops")
        expect(top).to_contain_text("2025-11-24 12:00–13:00")
        expect(top).to_contain_text("30 min after this stop")
        expect(top).to_contain_text("30 min before this stop")
        expect(top.get_by_text("Inspect photo stop")).to_have_count(2)
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.locator("#history").evaluate("el => el.scrollWidth <= el.clientWidth")
        top.get_by_text("Inspect photo stop").first.click()
        detail = page.locator("article .checkin-overlap")
        expect(detail).to_contain_text("<Tea>")
        expect(detail).to_contain_text("2 possible stops")
        expect(detail).to_contain_text("12:00:00 · UTC+09:00")
        expect(detail).to_contain_text("during this stop")
        expect(detail.locator("tea")).to_have_count(0)
        page.locator("#history-back").click()
        expect(photos).to_have_value("overlap")
        search = page.get_by_label("Search check-ins")
        search.fill("Tea")
        search.press("Enter")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("Several nearby venues")
        expect(rows).not_to_contain_text("Fictional Mall")
        expect(rows).to_contain_text("2 venues")
        view.select_option("stops")
        expect(photos).to_have_value("")
        expect(box.locator("summary")).to_be_visible()
        photos.select_option("overlap")
        expect(view).to_have_value("")
        expect(rows).to_have_count(1)
        page.close()
