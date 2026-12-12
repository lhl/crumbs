"""Crumbs FastAPI server for the owner app and the read-only Muse bridge.

Blocking operations run in worker threads with one SQLite connection per
worker. Agent requests have a separate concurrency limit so that long model
calls don't use all the workers available to ordinary reads.
"""

import ipaddress
import os
from pathlib import Path
import sqlite3
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, FastAPI, Header, Path as PathParam, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException
import uvicorn

from .. import config, current, db
from ..embed import SimilarityIndex, similar_photos
from ..places import Sector
from ..photo_search import PhotoSearch, RelatedUnavailable
from ..sources.files import Format
from ..status import glimmer_status, owner_status, remote_roles
from . import contract, guard, queries, sync
from .guard import error

SKILL = Path(__file__).resolve().parents[1] / "skills" / "crumbs-skill.md"
Identifier = Annotated[int, PathParam(gt=0, lt=2**63)]
Positive = Annotated[int, Query(gt=0, le=2**31 - 1)]
ReviewKind = Literal["place", "checkin", "sign", "regroup", "unknown-food", "manual"]
Latitude = Annotated[float | None, Query(ge=-90, le=90, include_in_schema=False)]
Longitude = Annotated[float | None, Query(ge=-180, le=180, include_in_schema=False)]
Start = Annotated[str | None, Query(alias="from")]


class Markdown(PlainTextResponse):
    media_type = "text/markdown"


def _params(request):
    q = request.query_params
    return {key: q.getlist(key) for key in q}


def _ask(conn, role, question, agent, near, lat, lon, tier, similarity_index):
    from ..ask import ask
    from .. import owner_questions

    if role != "owner" and owner_questions.intent(question):
        return error(403, "owner only")
    supplied = lat is not None or lon is not None
    use_current = near == "current" and not supplied
    if supplied:
        lat, lon = queries.coordinates(lat, lon)
    elif use_current:
        here = current.latest(conn)
        if here:
            lat, lon = here["lat"], here["lon"]
    if agent:
        from ..agent import run_agent

        out = run_agent(conn, question, lat=lat, lon=lon, approximate=tier < 2, similarity_index=similarity_index,
                        owner=role == "owner")
    else:
        out = ask(conn, question, lat=lat, lon=lon, approximate=tier < 2)
    if use_current:
        out["current_location"] = queries.location_age(conn)
    return JSONResponse(contract.agent_output(out) if role == "agent" else out)


def _history(conn, request, read):
    from ..areas import AmbiguousArea

    try:
        return read(conn, _params(request))
    except AmbiguousArea as e:
        return error(400, str(e))
    except (ValueError, OverflowError):
        return error(400, "invalid history parameters")
    except LookupError as e:
        return error(404, str(e))


def create_app(conn) -> FastAPI:
    """Build one isolated app. Use ThreadLocalConnection for a real store."""
    app = FastAPI(
        title="Crumbs local API",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        description=(
            "Private travel and food history. Read GET /v1/skill and check GET /v1/health first. "
            "If offline, tell the owner and stop. Make one request at a time."
        ),
    )
    guard.install(app)
    agent_slots = anyio.CapacityLimiter(4)
    crop_slots = anyio.CapacityLimiter(2)
    upload_slot = anyio.CapacityLimiter(1)
    map_data = queries.MapData()
    photo_index = PhotoSearch()
    similarity_index = SimilarityIndex()
    updates = sync.ArchiveUpdates()
    reads = APIRouter(prefix="/v1")
    owner = APIRouter(prefix="/v1", dependencies=[Depends(guard.owner)], include_in_schema=False)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error(
            exc.status_code,
            {403: "owner only", 404: "not found", 405: "method not allowed"}.get(exc.status_code, "invalid request"),
        )

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    @app.exception_handler(OverflowError)
    async def invalid(request, exc):
        return error(400, "invalid request parameters")

    @reads.get("/health", summary="Liveness only for the agent", responses={200: {"model": contract.Liveness}})
    def health(request: Request):
        if request.state.role != "owner":
            return {"status": "ok"}
        counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("media_items", "classifications", "extractions", "visits", "places", "stays")
        }
        return {"status": "ok", "counts": counts, "glimmer": glimmer_status(), "remote_roles": remote_roles()}

    @reads.get("/skill", summary="How to use Crumbs and relay its answers", response_class=Markdown)
    def skill():
        if not SKILL.is_file():
            return error(404, "docs not installed")
        return Response(SKILL.read_bytes(), media_type="text/markdown")

    @reads.get("/ask", summary="Ask about the owner's history", responses={200: {"model": contract.Answer}})
    async def ask(
        request: Request,
        q: str,
        agent: Literal["0", "1", "true", "false"] = "0",
        near: Literal["current"] | None = None,
        lat: Latitude = None,
        lon: Longitude = None,
    ):
        """With agent=1 use the configured model, which may be remote. Allow at least
        120 s for lookups. Use near=current for the last posted location.
        The default parser answers from stored data.
        """
        use_agent = agent in ("1", "true")
        return await anyio.to_thread.run_sync(
            _ask, conn, request.state.role, q, use_agent, near, lat, lon, request.state.tier, similarity_index,
            limiter=agent_slots if use_agent else None
        )

    @reads.get(
        "/media/{id}/preview",
        summary="Stripped preview, only when the owner asks to see the photo",
        response_class=Response,
        responses={200: {"content": {"image/jpeg": {}}}},
    )
    def preview(id: Identifier, size: Literal["thumb", "small", "large"] = "small"):
        from ..images import ensure_preview

        row = conn.execute("SELECT content_hash FROM media_items WHERE id = ?", (id,)).fetchone()
        if row is None:
            return error(404, "no such media")
        path = ensure_preview(row[0], size)
        if path is None:
            return error(404, "no analysis image for this media")
        return Response(path.read_bytes(), media_type="image/jpeg")

    @reads.get(
        "/search",
        summary="Photos whose read text matches",
        responses={200: {"model": contract.SearchResults | contract.Count}},
    )
    def search(request: Request, q: str = "", category: str | None = None, limit: Positive = 20):
        return queries.search(conn, q, category, limit, request.state.tier)

    @reads.get(
        "/visits", summary="Visits in a date range", responses={200: {"model": contract.Visits | contract.Count}}
    )
    def visits(request: Request, frm: Start = None, to: str | None = None):
        return queries.visits(conn, frm, to, request.state.tier)

    @reads.get(
        "/visit/{id}",
        summary="One visit with photos and candidate places",
        responses={200: {"model": contract.VisitDetails | contract.Unavailable}},
    )
    def visit(request: Request, id: Identifier):
        return queries.visit(conn, id, request.state.tier)

    @reads.get(
        "/places", summary="Registry places by name", responses={200: {"model": contract.Places | contract.Count}}
    )
    def places(request: Request, q: str = "", sector: Sector | None = None):
        return queries.places(conn, q, request.state.tier, sector)

    @reads.get(
        "/nearby",
        summary="Registry places near the owner's current location",
        responses={200: {"model": contract.Nearby | contract.Count | contract.Unavailable}},
    )
    def nearby(
        request: Request,
        near: Literal["current"] | None = None,
        radius_m: Positive = 1000,
        kind: str | None = None,
        sector: Sector | None = None,
        lat: Latitude = None,
        lon: Longitude = None,
    ):
        return queries.nearby(conn, near, lat, lon, radius_m, kind, request.state.tier, sector)

    @reads.get("/anchor", include_in_schema=False)
    def anchor(
        request: Request,
        name: str = "",
        lat: Latitude = None,
        lon: Longitude = None,
        frm: Start = None,
        to: str = "9999",
        radius_m: Positive = 1500,
    ):
        return queries.anchor(conn, name, lat, lon, frm or "0000", to, radius_m, request.state.tier)

    @owner.get("/status")
    def status():
        return {**owner_status(conn), **updates.progress()}

    @owner.get("/storage")
    def storage():
        return updates.storage(conn)

    @owner.post("/backups")
    def create_backup(item: contract.DatabaseBackup):
        return updates.snapshot(conn, item.confirmation)

    @owner.get("/imports")
    def imports(source: str | None = None, before: int | None = None):
        from ..sources import ledger

        return ledger.read(conn, source, before)

    @owner.get("/imports/{id}/removal")
    def preview_removal(id: Identifier):
        from ..sources import ledger, removal

        try:
            return removal.remove(conn, id)
        except ledger.MissingBatch:
            return error(404, "Import unavailable. Refresh the import list.")

    @owner.post("/imports/{id}/removal")
    def remove_import(id: Identifier, item: contract.RemoveImport):
        return updates.remove_import(conn, id, item.confirmation)

    @owner.post("/imports/file")
    async def upload(request: Request, source: Format, x_crumbs_confirm: Annotated[
            str | None, Header(pattern=r"^[0-9a-f]{64}$")] = None):
        if len(request.query_params.getlist("source")) != 1:
            return error(400, "select one file format")
        try:
            upload_slot.acquire_nowait()
        except anyio.WouldBlock:
            return error(409, "Another file import is in progress.")
        try:
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > guard.MAX_FILE:
                    return error(413, "file exceeds the import limit")
                data.extend(chunk)
            return await anyio.to_thread.run_sync(updates.upload, conn, source, bytes(data), x_crumbs_confirm)
        finally:
            upload_slot.release()

    @owner.get("/sync/foursquare")
    def sync_progress():
        return updates.progress()["checkin_sync"]

    @owner.post("/sync/foursquare")
    def sync_checkins(body: contract.FoursquareSync):
        return updates.checkins(conn)

    @owner.get("/rebuild")
    def rebuild_progress():
        return updates.progress()["rebuild"]

    @owner.post("/rebuild")
    def rebuild(body: contract.LocalRebuild):
        return updates.rebuild(conn)

    @owner.get("/map")
    def map_snapshot():
        return Response(map_data.read(conn), media_type="application/json")

    @owner.get("/media/{id}/regions")
    def regions(id: Identifier):
        from ..crops import list_regions

        return {"regions": list_regions(conn, id)}

    @owner.get("/media/{id}/regions/{region_id}")
    async def crop(id: Identifier, region_id: Identifier):
        from ..crops import crop as render

        result = await anyio.to_thread.run_sync(render, conn, id, region_id, limiter=crop_slots)
        if result is None:
            return error(404, "region unavailable")
        data, origin = result
        return Response(data, media_type="image/jpeg", headers={
            "X-Crumbs-Crop-Source": origin,
            "Access-Control-Expose-Headers": "X-Crumbs-Crop-Source",
        })

    @owner.get("/media/{id}/offset")
    def photo_offset(id: Identifier):
        from ..clock_review import read

        try:
            return read(conn, id)
        except LookupError:
            return error(404, "Photo unavailable.")

    @owner.post("/media/{id}/offset")
    def save_photo_offset(id: Identifier, item: contract.PhotoOffset):
        return updates.edit_offset(conn, id, item)

    @owner.get("/media/{id}/similar")
    def similar(id: Identifier, limit: Positive = 12):
        try:
            return similar_photos(conn, id, limit, index=similarity_index)
        except LookupError as e:
            return error(404, str(e))

    @owner.get("/cues")
    def cue_form(request: Request, cue: str = "evidence_types.dish",
                 mode: Literal["sample", "stratified", "review"] = "sample", after: Positive | None = None):
        from .. import cues

        if any(k not in ("cue", "mode", "after") or len(v) != 1 for k, v in _params(request).items()):
            return error(400, "Invalid cue sample")
        try:
            return cues.form(conn, cue, mode, after)
        except ValueError:
            return error(400, "Choose a valid cue")
        except LookupError:
            return error(409, "Sample changed. Restart this cue.")

    @owner.get("/labels/sample")
    def sample(after: Positive | None = None):
        return _form(None, after)

    @owner.get("/labels/{id}")
    def label_form(id: Identifier, after: Positive | None = None):
        return _form(id, after)

    def _form(mid, after):
        from ..labels import form

        try:
            return form(conn, mid, after)
        except LookupError:
            return error(404, "no such photo")

    @owner.get("/home-periods")
    def home_periods():
        from ..home_review import summary

        return summary(conn)

    @owner.post("/home-periods")
    def review_home(item: contract.HomeReview):
        return updates.review_home(conn, item)

    @owner.get("/trip-boundaries")
    def trip_boundaries(request: Request, trip: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None):
        from ..trip_boundaries import StaleBoundary, review

        if any(k != "trip" or len(v) != 1 for k, v in _params(request).items()):
            return error(400, "Invalid trip parameters.")
        try:
            return review(conn, trip)
        except StaleBoundary:
            return error(409, "Reopen Trips and check for pending stages in Status.")

    @owner.post("/trip-boundaries")
    def edit_trip(item: contract.BoundaryEdit):
        return updates.edit_trip(conn, item)

    @owner.get("/stop-boundaries")
    def stop_boundaries(request: Request, visit: Positive | None = None):
        from ..stop_boundaries import StaleBoundary, review

        if any(k != "visit" or len(v) != 1 for k, v in _params(request).items()):
            return error(400, "Invalid stop parameters.")
        try:
            return review(conn, visit)
        except StaleBoundary:
            return error(409, "Reopen the stop and check for pending stages in Status.")

    @owner.post("/stop-boundaries")
    def edit_stop(item: contract.BoundaryEdit):
        return updates.edit_stop(conn, item)

    @owner.post("/trip-name")
    def rename_trip(item: contract.TripName):
        from ..trip_names import StaleTrip, rename

        try:
            return rename(conn, **item.model_dump())
        except StaleTrip:
            return error(409, "The trip or its name changed. Reopen Trips to edit it again.")
        except ValueError as e:
            return error(400, str(e))
        except sqlite3.Error:
            return error(503, "Could not save the name. Please try again.")

    @owner.get("/lodging")
    def lodging():
        from ..lodging import overview

        return overview(conn)

    @owner.post("/lodging/plans")
    def review_stay_plan(item: contract.PlanStayReview):
        from ..plan_reviews import StalePlan, review

        try:
            return review(conn, **item.model_dump())
        except StalePlan:
            return error(409, "The plan or its answer changed. Reopen Stays to review it again.")
        except ValueError as e:
            return error(400, str(e))
        except sqlite3.Error:
            return error(503, "Could not save the answer. Please try again.")

    @owner.post("/lodging")
    def review_lodging(item: contract.LodgingReview):
        from ..lodging import StaleNight, review

        try:
            return review(conn, **item.model_dump())
        except StaleNight:
            return error(409, "The night or its answer changed. Reopen Stays to review it again.")
        except ValueError as e:
            return error(400, str(e))
        except sqlite3.Error:
            return error(503, "Could not save the answer. Please try again.")

    @owner.get("/events")
    def source_events():
        from ..events import calendar

        return calendar(conn)

    @owner.get("/history")
    def history(request: Request):
        from ..history import read

        return _history(conn, request, read)

    @owner.get("/photos")
    def photos(request: Request):
        try:
            return _history(conn, request, photo_index.read)
        except RelatedUnavailable:
            return error(409, "Check the local text model, run crumbs index-text and restart the API")

    @owner.get("/videos")
    def videos(request: Request):
        from ..videos import page

        return _history(conn, request, page)

    @owner.get("/videos/{id}/frames/{at_ms}")
    def keyframe(id: Identifier, at_ms: Annotated[int, PathParam(ge=0, lt=2**63)]):
        from ..videos import frame

        data = frame(conn, id, at_ms)
        if data is None:
            return error(404, "Keyframe unavailable")
        return Response(data, media_type="image/jpeg")

    @owner.get("/documents")
    def saved_documents(request: Request):
        from ..documents import page

        return _history(conn, request, page)

    @owner.get("/checkins")
    def checkins(request: Request):
        from ..checkins import owner_timeline

        return _history(conn, request, owner_timeline)

    @owner.post("/checkins/{id}/preference")
    def venue_preference(id: Identifier, item: contract.VenuePreference):
        return updates.venue_preference(conn, id, item)

    @owner.get("/plans/{provider}/{id}/checkins")
    def plan_checkins(provider: Literal["tripit", "flighty", "msgvault"], id: Identifier):
        from ..plan_checkins import read

        try:
            return read(conn, provider, id)
        except LookupError:
            return error(404, "Plan no longer available. Refresh History.")

    @owner.get("/review/inbox")
    def inbox(kind: ReviewKind | None = None):
        from ..review import inbox

        return inbox(conn, kind=kind)

    @owner.get("/review")
    def review(limit: Positive = 20, kind: ReviewKind | None = None):
        from ..review import open_questions

        return {"questions": open_questions(conn, limit=min(limit, 100), kind=kind)}

    @owner.get("/review/{id}/directory")
    def review_directory(request: Request, id: Identifier, q: str = "", sector: Sector | None = None,
                         offset: Annotated[int, Query(ge=0, lt=2**63)] = 0):
        from ..directory_review import page

        if any(k not in ("q", "sector", "offset") or len(v) != 1 for k, v in _params(request).items()):
            return error(400, "invalid directory parameters")
        try:
            return page(conn, id, q=q, sector=sector, offset=offset)
        except LookupError:
            return error(404, "Question unavailable. Refresh review.")

    @owner.post("/current")
    def post_current(position: contract.Position):
        at = current.record(conn, position.lat, position.lon, position.accuracy_m)
        return {"ok": True, "current_set": True, "as_of": at}

    @owner.post("/cues/{id}")
    def save_cue(id: Identifier, answer: contract.CueAnswer):
        from .. import cues, labels

        try:
            return cues.save(conn, id, **answer.model_dump())
        except labels.StaleLabel:
            return error(409, "This photo or judgment changed. Restart this cue.")
        except ValueError:
            return error(400, "Invalid cue answer")
        except sqlite3.Error:
            return error(503, "Could not save. Please try again.")

    @owner.post("/labels/{id}")
    def save_labels(id: Identifier, label: contract.Label):
        from ..labels import StaleLabel, save

        try:
            return save(conn, id, label.model_dump(), method="sample" if label.sample else "viewer")
        except LookupError:
            return error(404, "no such photo")
        except StaleLabel:
            return error(409, "Labels changed. Reopen the photo to see the new labels.")
        except ValueError as e:
            return error(400, str(e))
        except sqlite3.Error:
            return error(503, "Could not save. Please try again.")

    @owner.post("/review/request")
    def request_review(item: contract.RequestReview):
        from ..review import request_review

        try:
            return request_review(conn, **item.model_dump())
        except ValueError:
            return error(409, "The stop or question changed. Reopen the evidence.")

    @owner.post("/review/reopen")
    def reopen_review(item: contract.ReopenReview):
        from ..review import reopen

        try:
            return reopen(conn, **item.model_dump())
        except ValueError:
            return error(409, "Answer or photos changed. Refresh Review places.")

    @owner.post("/review/{id}")
    def answer(id: Identifier, review: contract.Review):
        from ..review import answer_question

        try:
            return answer_question(conn, id, review.answer, review.name, choice=review.choice)
        except ValueError as e:
            return error(400, str(e))

    @reads.get("/openapi.json", include_in_schema=False)
    def schema():
        return contract.public_schema(app)

    app.include_router(reads)
    app.include_router(owner)
    return app


def serve(host: str = "127.0.0.1", port: int = 8770):
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback and not os.environ.get("CRUMBS_API_TOKEN", "").strip():
        raise ValueError("CRUMBS_API_TOKEN is required when binding the API outside localhost")
    conn = db.connect(config.DB_PATH)
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    app = create_app(db.ThreadLocalConnection(config.DB_PATH))
    uvicorn.run(app, host=host, port=port, proxy_headers=False, access_log=False, ws="none", log_level="warning")
