"""Run after npm run build with Playwright and Chromium. Only synthetic data."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect

from crumbs import api, config, db
from test_ask_review import build_store


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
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
    conn.execute("UPDATE media_items SET gps_lat=35.0,gps_lon=135.0")
    conn.execute("UPDATE review_questions SET priority=5 WHERE id=10")
    conn.commit()
    conn.close()
    for i in (1, 2, 3):
        subprocess.run(["magick", "-size", "160x120", "xc:teal", str(root / f"hash{i}.jpg")], check=True)

    # Never serve git-ignored exports, private tiles or other files from public/.
    dist = Path("spike/map-globe/dist")
    site = root / "site"
    shutil.copytree(dist / "assets", site / "assets")
    shutil.copy(dist / "index.html", site)
    with patch.object(config, "DATA_DIR", root), patch.object(config, "ANALYSIS_DIR", root), \
            patch.dict(os.environ, {"CRUMBS_API_TOKEN": "", "CRUMBS_AGENT_TOKEN": ""}), \
            patch.object(api, "glimmer_status", return_value={"state": "offline"}), \
            serve(api.make_handler(db.ThreadLocalConnection(store))) as url, \
            serve(partial(Quiet, directory=str(site))) as web, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"), args=["--enable-unsafe-swiftshader"])
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(f"localStorage.crumbsApi = '{url}'")
        page.goto(web)
        page.set_default_timeout(8000)
        page.locator("#btn-review").click()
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
        page.locator("#review-close").click()
        page.locator("#ask-q").fill("where did I have grilled fish?")
        page.locator("#ask-btn").click()
        expect(page.locator("#ask-answer")).to_contain_text("you confirmed")
        assert not errors, errors
        browser.close()
    print("Browser review, viewer and Ask passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp))
