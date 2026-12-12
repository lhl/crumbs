"""A single owner-initiated sync per server. No scheduler or browser token input."""

from threading import Lock

from .. import foursquare
from .guard import error


class CheckinSync:
    def __init__(self):
        self._lock = Lock()
        self._result = {"state": "idle"}

    def progress(self):
        with self._lock:
            return self._result.copy()

    def _read(self, count, total):
        with self._lock:
            self._result.update(read=count, reported=total)

    def start(self, conn):
        with self._lock:
            if self._result["state"] == "running":
                return error(409, "A Foursquare sync is already running.")
            self._result = {"state": "running", "read": 0, "reported": None}
        try:
            stats = foursquare.record_sync(conn, progress=self._read)
        except Exception:
            # Do not relay request failures, URLs, or local file details to the browser.
            message = "Sync interrupted. Check the server credential and crumbs runs before retrying."
            with self._lock:
                self._result.update(state="failed", error=message)
            return error(502, message)
        with self._lock:
            self._result.update(state="done", **stats)
            return self._result.copy()
