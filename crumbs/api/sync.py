"""Owner-initiated archive updates. One writer per web server, no scheduler."""

from threading import Lock

from .. import foursquare, home_review, pipeline
from .guard import error


class ArchiveUpdates:
    def __init__(self):
        self._lock = Lock()
        self._home_edit = False
        self._states = {"checkin_sync": {"state": "idle"}, "rebuild": {"state": "idle"}}

    def progress(self):
        with self._lock:
            return {k: state.copy() for k, state in self._states.items()}

    def _busy(self):
        return self._home_edit or any(job["state"] == "running" for job in self._states.values())

    def review_home(self, conn, item):
        with self._lock:
            if self._busy():
                return error(409, "An archive update is already running.")
            self._home_edit = True
        try:
            return home_review.review(conn, **item.model_dump())
        except home_review.StalePeriod:
            return error(409, "The period or its evidence changed. Refresh home periods and check for pending stages.")
        except Exception:
            return error(503, "Could not update home periods. Please try again.")
        finally:
            with self._lock:
                self._home_edit = False

    def _run(self, key, action, initial, failure, status):
        with self._lock:
            if self._busy():
                return error(409, "An archive update is already running.")
            self._states[key] = {"state": "running", **initial}

        def update(**changes):
            with self._lock:
                self._states[key].update(changes)
                return self._states[key].copy()

        try:
            stats = action(update)
        except Exception:
            # Do not relay request failures, URLs, or local file details to the browser.
            update(state="failed", error=failure)
            return error(status, failure)
        return update(state="done", **stats)

    def checkins(self, conn):
        def sync(update):
            return foursquare.record_sync(conn, progress=lambda count, total: update(read=count, reported=total))

        return self._run("checkin_sync", sync, {"read": 0, "reported": None},
                         "Sync interrupted. Check the server credential and crumbs runs before retrying.", 502)

    def rebuild(self, conn):
        def refresh(update):
            def started(stage, completed):
                update(stage=stage, completed=list(completed))

            stages = pipeline.run(conn, inference=False, progress=started)
            return {"stage": None, "completed": list(stages)}

        return self._run("rebuild", refresh, {"stage": None, "completed": []},
                         "Rebuild interrupted. Check crumbs runs and retry after other changes finish.", 500)
