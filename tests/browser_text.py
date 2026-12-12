"""Related readings from known text vectors, without loading real weights."""
from contextlib import closing
from unittest.mock import patch

from playwright.sync_api import expect

from asgi_server import live_api
from crumbs import api, db, text_encoder, text_index
from test_checkins import fixture
from test_text_index import Encoder


def related_photos(browser, root, web, errors):
    store = root / "related.db"
    with patch.object(text_encoder, "Encoder", Encoder), patch.object(text_encoder, "installed", return_value=True):
        with closing(fixture()) as c, closing(db.connect(store)) as target:
            with c:
                c.execute("UPDATE extractions SET data_json=replace(data_json,'matcha parfait','<Parfait>')")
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
            expect(page.get_by_label("Group similar shots")).to_be_visible()
            with closing(db.connect(store)) as c, c:
                c.execute("UPDATE extractions SET data_json=replace(data_json,'miso soup','noodles')")
            scope.select_option("related")
            expect(status).to_contain_text("crumbs index-text")
            expect(cards.first).not_to_contain_text("miso soup")
            page.close()
