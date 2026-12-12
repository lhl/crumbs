"""Repeated and related readings on generated data, without real weights."""
from contextlib import closing
import json
from unittest.mock import patch

from playwright.sync_api import expect

from asgi_server import live_api
from crumbs import api, db, text_encoder, text_index
from test_checkins import fixture
from test_history import add_trip
from test_text_index import Encoder


def recurring_dishes(browser, root, web, errors):
    store = root / "repeated.db"
    with closing(fixture()) as c, closing(db.connect(store)) as target:
        add_trip(c)
        with c:
            for mid in range(1, 4):
                c.execute("UPDATE extractions SET data_json=? WHERE media_id=?", (json.dumps({
                    "dish_candidates": [
                        {"name": "<Parfait> with tea", "basis": "seen"},
                        {"name": "Cedar soup", "basis": "seen" if mid != 3 else "read_on_menu"}]}), mid))
        c.backup(target)
    with live_api(api.create_app(db.ThreadLocalConnection(store))) as base:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(f"localStorage.crumbsApi = '{base}'")
        page.set_default_timeout(8000)
        page.goto(web)
        page.locator("#btn-history").click()
        page.locator("[data-section=photos]").click()
        scope = page.get_by_label("Photo scope")
        query = page.get_by_label("Search photos", exact=True)
        status = page.locator("#history-status")
        cards = page.locator(".photo-match")
        expect(cards).to_have_count(3)
        page.get_by_label("Group similar shots").check()
        scope.select_option("recurring")
        expect(page.get_by_label("Group similar shots")).not_to_be_visible()
        expect(status).to_contain_text("1–2 of 2")
        expect(cards.first).to_contain_text("<Parfait> with tea")
        expect(cards.locator("parfait")).to_have_count(0)
        expect(cards.first).to_contain_text("3 dates")
        expect(cards.last).to_contain_text("2 dates")
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.locator("#history").evaluate("el => el.scrollWidth <= el.clientWidth")
        query.fill("Ｃｅｄａｒ")
        query.press("Enter")
        expect(cards).to_have_count(1)
        cards.get_by_text("View 2 photos").click()
        expect(status).to_contain_text("Cedar soup · 2 dates")
        expect(cards).to_have_count(2)
        expect(cards.first).to_contain_text("visible dish")
        expect(cards.first).not_to_contain_text("Parfait")
        cards.first.locator("img").click()
        expect(page.locator("#viewer")).to_be_visible()
        page.keyboard.press("Escape")
        cards.first.get_by_text("See evidence").click()
        expect(page.locator("#history .ask-card")).to_have_count(1)
        page.locator("#history-back").click()
        page.get_by_text("Back to dish names").click()
        expect(scope).to_have_value("recurring")
        expect(query).to_have_value("Ｃｅｄａｒ")
        expect(cards).to_have_count(1)
        scope.select_option("all")
        expect(page.get_by_label("Group similar shots")).to_be_visible()
        expect(page.locator(".repeated-dish")).to_have_count(0)
        page.locator("#history-close").click()
        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("scrollTo(0,0)")
        page.locator("#ask-q").fill("Which dishes appear most often in 2025-11 on my last trip?")
        page.locator("#ask-btn").click()
        responses = page.locator(".ask-dish")
        expect(responses).to_have_count(2)
        assert responses.first.evaluate("""el => el.getBoundingClientRect().top >= 0 &&
            el.getBoundingClientRect().bottom <= document.querySelector('#timeline').getBoundingClientRect().top""")
        expect(page.locator("#ask-answer parfait")).to_have_count(0)
        expect(responses.first).to_contain_text("2 dates · View 2 photos")
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            assert page.locator("#ask-answer").evaluate("el => el.scrollWidth <= el.clientWidth")
        responses.filter(has_text="Parfait").click()
        expect(status).to_contain_text("Tea trail · 2025-11 · <Parfait> with tea · 2 dates")
        expect(cards).to_have_count(2)
        page.get_by_text("Back to dish names").click()
        expect(cards).to_have_count(2)
        query.fill("Parfait")
        query.press("Enter")
        expect(cards).to_have_count(1)
        expect(status).to_contain_text("Tea trail · 2025-11")
        expect(cards).to_contain_text("2 dates")
        page.get_by_text("All dates and trips").click()
        expect(cards).to_contain_text("3 dates")
        expect(status).not_to_contain_text("Tea trail")
        page.locator("#history-close").click()
        page.get_by_text("Open matching dish names").click()
        expect(cards).to_have_count(2)
        expect(query).to_have_value("")
        expect(status).to_contain_text("Tea trail · 2025-11")
        page.close()


def related_photos(browser, root, web, errors):
    store = root / "related.db"
    with patch.object(text_encoder, "Encoder", Encoder), patch.object(text_encoder, "installed", return_value=True):
        with closing(fixture()) as c, closing(db.connect(store)) as target:
            with c:
                c.execute("UPDATE extractions SET data_json=replace(data_json,'matcha parfait','<Parfait>')")
                c.execute("""UPDATE extractions SET data_json=json_set(data_json,'$.cannot_determine',json('true'))
                             WHERE media_id=1""")
                c.execute("""UPDATE classifications SET raw_json='{"recovered":true}' WHERE media_id=3""")
            text_index.build(c)
            c.backup(target)
        with live_api(api.create_app(db.ThreadLocalConnection(store))) as base:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script(f"localStorage.crumbsApi = '{base}'")
            page.set_default_timeout(8000)
            page.goto(web)
            page.locator("#btn-history").click()
            page.locator("[data-section=photos]").click()
            scope = page.get_by_label("Photo scope")
            query = page.get_by_label("Search photos", exact=True)
            status = page.locator("#history-status")
            cards = page.locator(".photo-match")
            expect(cards).to_have_count(3)
            scope.select_option("uncertain")
            expect(cards).to_have_count(1)
            expect(cards.first).to_contain_text("Uncertain reading")
            expect(cards.first).not_to_contain_text("partial reply")
            scope.select_option("recovered")
            expect(cards.first).to_contain_text("Labels recovered from a partial reply")
            expect(cards.first).not_to_contain_text("Uncertain reading")
            scope.select_option("related")
            expect(status).to_contain_text("Enter a phrase")
            expect(cards).to_have_count(0)
            expect(page.get_by_label("Group similar shots")).not_to_be_visible()
            query.fill("スープ")
            query.press("Enter")
            expect(status).to_contain_text("3 related readings")
            expect(cards.first).to_contain_text("menu · model reading")
            expect(cards.first).to_contain_text("miso soup")
            expect(cards.first).to_contain_text("Cosine 1.000")
            expect(cards.locator(".reading-warning")).to_have_count(1)
            expect(cards.first.locator(".related-reading .reading-warning")).to_contain_text("Uncertain reading")
            expect(page.locator(".related-reading strong").get_by_text("<Parfait>")).to_have_count(1)
            expect(cards.locator("parfait")).to_have_count(0)
            for width in (320, 390, 1280):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.locator("#history").evaluate("el => el.scrollWidth <= el.clientWidth")
            cards.first.locator("img").click()
            expect(page.locator("#viewer")).to_be_visible()
            page.keyboard.press("Escape")
            cards.first.get_by_text("See evidence").click()
            expect(page.locator("#history .ask-card")).to_have_count(1)
            page.locator("#history-back").click()
            expect(scope).to_have_value("related")
            expect(query).to_have_value("スープ")
            cards.first.get_by_text("Find this text").click()
            expect(scope).to_have_value("all")
            expect(query).to_have_value("miso soup")
            expect(cards).to_have_count(1)
            expect(cards.first.locator(".reading-warning")).to_contain_text("Uncertain reading")
            expect(page.get_by_label("Group similar shots")).to_be_visible()
            with closing(db.connect(store)) as c, c:
                c.execute("UPDATE extractions SET data_json=replace(data_json,'miso soup','noodles')")
            scope.select_option("related")
            expect(status).to_contain_text("crumbs index-text")
            expect(cards.first).not_to_contain_text("miso soup")
            page.close()
