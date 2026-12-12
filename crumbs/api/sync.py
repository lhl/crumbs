"""Owner-initiated archive updates. One writer per web server, no scheduler."""

import secrets
from threading import Lock

from .. import backup, clock_review, foursquare, home_review, pipeline, stop_boundaries, trip_boundaries, venue_preferences
from ..sources import files, ledger, removal
from .guard import error


class ArchiveUpdates:
    def __init__(self):
        self._lock = Lock()
        self._editing = False
        self._states = {"checkin_sync": {"state": "idle"}, "rebuild": {"state": "idle"}}
        self._backup_code = secrets.token_hex(16)
        self._backup_state = "idle"
        self._last_backup = None

    def progress(self):
        with self._lock:
            return {k: state.copy() for k, state in self._states.items()}

    def _busy(self):
        return self._editing or any(job["state"] == "running" for job in self._states.values())

    def storage(self, conn):
        report = backup.storage(conn)
        budget = backup.database_budget(report["database_bytes"])
        with self._lock:
            available = self._backup_state != "running" and report["destination_free_bytes"] >= budget
            report["database_backup"] = {
                "required_free_bytes": budget, "state": self._backup_state, "last_verified": self._last_backup,
                "confirmation": self._backup_code if available else None,
            }
        return report

    def snapshot(self, conn, confirmation):
        def apply():
            with self._lock:
                if not secrets.compare_digest(self._backup_code, confirmation):
                    return error(409, "Reopen storage to check the backup state.")
                # One use across all tabs, including after a lost response.
                self._backup_code = secrets.token_hex(16)
                self._backup_state = "running"
            result = None
            try:
                result = backup.create_database(conn)
                return result
            except backup.InsufficientSpace:
                return error(507, "Insufficient space for a database backup.")
            finally:
                with self._lock:
                    self._backup_state = "done" if result else "failed"
                    if result:
                        self._last_backup = result

        return self._edit(apply, "the database backup")

    def review_home(self, conn, item):
        return self._edit(lambda: home_review.review(conn, **item.model_dump()), "home periods")

    def edit_trip(self, conn, item):
        return self._edit(lambda: trip_boundaries.change(conn, **item.model_dump()), "trip boundaries")

    def edit_stop(self, conn, item):
        return self._edit(lambda: stop_boundaries.change(conn, **item.model_dump()), "stop boundaries")

    def edit_offset(self, conn, media_id, item):
        return self._edit(lambda: clock_review.change(conn, media_id, **item.model_dump()), "the photo offset")

    def venue_preference(self, conn, checkin_id, item):
        return self._edit(lambda: venue_preferences.change(conn, checkin_id, **item.model_dump()), "the venue preference")

    def remove_import(self, conn, batch_id, confirmation):
        def apply():
            try:
                return removal.remove(conn, batch_id, confirmation)
            except ledger.MissingBatch:
                return error(404, "Import unavailable. Refresh the import list.")
            except removal.StaleRemoval:
                return error(409, "The archive changed or removal is blocked. Preview this import again.")

        return self._edit(apply, "the selected import")

    def upload(self, conn, source, data, confirm):
        def read():
            try:
                return files.import_file(conn, source, data, confirm)
            except files.StalePreview:
                return error(409, "The file, source or archive changed. Preview the import again.")
            except (ValueError, OverflowError, TypeError, RecursionError):
                return error(400, "Could not read this export. Check the file format and source.")

        return self._edit(read, "the selected source")

    def _edit(self, action, label):
        with self._lock:
            if self._busy():
                return error(409, "An archive update is already running.")
            self._editing = True
        try:
            return action()
        except home_review.StalePeriod:
            return error(409, "The period or its evidence changed. Refresh home periods and check for pending stages.")
        except trip_boundaries.StaleBoundary:
            return error(409, "Trips changed. Reopen Trips and check for pending stages in Status.")
        except stop_boundaries.StaleBoundary:
            return error(409, "Stops changed. Reopen History and check for pending stages in Status.")
        except clock_review.StaleClock:
            return error(409, "This offset cannot be applied. Reopen the photo to check its time.")
        except venue_preferences.StalePreference:
            return error(409, "This venue or preference changed. Refresh check-ins and try again.")
        except Exception:
            return error(503, f"Could not update {label}. Please try again.")
        finally:
            with self._lock:
                self._editing = False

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
