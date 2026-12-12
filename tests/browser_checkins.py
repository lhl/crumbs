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
        rows.get_by_text("Inspect photo stop").click()
        choices = detail.get_by_role("button", name="Confirm this check-in")
        expect(choices).to_have_count(2)
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.locator("#history").evaluate("el => el.scrollWidth <= el.clientWidth")
        page.route("**/v1/review/10", lambda r: r.fulfill(status=400, json={"error": "refresh review"}), times=1)
        choices.last.click()
        expect(detail).to_contain_text("Could not save. refresh review")
        expect(choices.first).to_be_enabled()
        with page.expect_request("**/v1/review/10") as req:
            choices.last.click()
        assert req.value.post_data_json["answer"] == "link"
        assert set(req.value.post_data_json) == {"answer", "choice"}
        expect(page.locator("#history article .ask-card")).to_contain_text("Confirmed check-in · Fictional Mall")
        expect(detail).to_contain_text("A different link is already confirmed")
        expect(choices).to_have_count(0)
        page.locator("#history-close").click()
        page.locator("#btn-review").click()
        recent = page.locator("#inbox-history")
        expect(recent).to_contain_text("confirmed check-in · Fictional Mall")
        recent.get_by_text("Review again").click()
        recent.get_by_text("Reopen question").click()
        next_choices = page.locator("#inbox-focus .checkin-overlap")
        choose_tea = next_choices.get_by_role("button", name="Confirm this check-in · <Tea>")
        expect(choose_tea).to_be_visible()
        page.set_viewport_size({"width": 320, "height": 844})
        assert page.locator("#inbox").evaluate("el => el.scrollWidth <= el.clientWidth")
        choose_tea.click()
        expect(recent).to_contain_text("confirmed check-in · <Tea>")
        expect(recent.locator("tea")).to_have_count(0)
        page.close()


def revised_checkin(browser, root, web, errors):
    from crumbs import reconcile

    store = root / "provider-change.db"
    with closing(fixture()) as c, closing(db.connect(store)) as target:
        add(c, name="Old <Hall>")
        reconcile.reconcile_all(c)
        c.backup(target)
    with live_api(api.create_app(db.ThreadLocalConnection(store))) as base:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(f"localStorage.crumbsApi = '{base}'")
        page.set_default_timeout(8000)
        page.goto(web)
        page.locator("#btn-review").click()
        page.locator("#review-kind").select_option("checkin")
        expect(page.locator("#inbox-focus")).to_contain_text("Old <Hall>")
        page.locator("#inbox [data-answer=confirm]").click()
        expect(page.locator("#inbox-history")).to_contain_text("confirmed check-in · Old <Hall>")
        page.locator("#review-close").click()
        page.locator("#btn-history").click()
        tab = page.locator("[data-section=checkins]")
        tab.click()
        page.get_by_text("Confirmed photo stop", exact=True).click()
        card = page.locator("#history .ask-card")
        expect(card).to_contain_text("Confirmed check-in · Old <Hall>")
        with closing(db.connect(store)) as c:
            add(c, name="Revised Hall", venue="changed")
            reconcile.reconcile_all(c)
        page.locator("#history-close").click()
        page.locator("#btn-history").click()
        page.locator("[data-section=places]").click()
        page.locator(".history-tile").filter(has_text="Old <Hall>").click()
        page.get_by_text("See evidence", exact=True).click()
        expect(card).to_contain_text("Earlier check-in version you confirmed · Old <Hall>")
        expect(card.locator("hall")).to_have_count(0)
        expect(page.locator("article .checkin-overlap")).to_contain_text("Revised Hall")
        expect(page.locator("article .checkin-overlap")).to_contain_text("A different link is already confirmed")
        tab.click()
        expect(page.locator(".checkin-row")).to_contain_text("Revised Hall")
        expect(page.locator(".checkin-row")).not_to_contain_text("Confirmed photo stop")
        expect(page.locator(".checkin-row")).not_to_contain_text("Related photo stop")
        page.close()
