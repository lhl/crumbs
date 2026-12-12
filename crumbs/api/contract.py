"""Typed write bodies and the limited contract for read-only clients."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Position(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)


class Review(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    answer: Literal["confirm", "reject", "name", "skip", "select", "link"]
    name: str | None = None
    choice: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class RequestReview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    visit_id: int = Field(gt=0, lt=2**63)
    key: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReopenReview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(gt=0, lt=2**63)
    key: str = Field(pattern=r"^[0-9a-f]{64}$")


class RemoveImport(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    action: Literal["remove"]
    confirmation: str = Field(pattern=r"^[0-9a-f]{20}$")


class DatabaseBackup(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    scope: Literal["database"]
    confirmation: str = Field(pattern=r"^[0-9a-f]{32}$")


class FoursquareSync(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    scope: Literal["checkins"]


class LocalRebuild(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    scope: Literal["derived"]


class HomeReview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=0, lt=2**63)
    decision: Literal["confirm", "exclude", "clear"]


class TripName(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    trip_id: int | None = Field(gt=0, lt=2**63)
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=0, lt=2**63)
    name: str | None = Field(max_length=160)


class VenuePreference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    saved: bool
    liked: bool


class PhotoOffset(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    offset_min: int | None = Field(ge=-720, le=840)


class BoundaryEdit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["split", "join", "clear"]


class PlanStayReview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: int = Field(ge=0, lt=2**63)
    decision: Literal["stay", "dismiss", "clear"]


class LodgingReview(PlanStayReview):
    name: str | None = Field(default=None, max_length=250)


class CueAnswer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    cue: str = Field(max_length=80)
    mode: Literal["sample", "stratified", "review"]
    revision: int = Field(ge=0)
    verdict: Literal["yes", "no", "unsure"]
    ticket: str = Field(pattern="^[0-9a-f]{64}$")


class Label(BaseModel):
    model_config = ConfigDict(strict=True)
    revision: int = Field(ge=0)
    category: str
    evidence: list[str] = Field(default_factory=list, max_length=64)
    evidence_complete: bool = False
    dishes: list[str] = Field(default_factory=list, max_length=64)
    place: str = ""
    visible_name: str | None = None
    sample: bool = False


class Place(BaseModel):
    name: str | None = None
    source: str | None = None
    status: str | None = None


class Dish(BaseModel):
    name: str
    basis: str = Field(description="How the dish is evidenced, such as seen, menu or receipt")


class Card(BaseModel):
    visit_id: int
    date: str | None = None
    moment: str | None = None
    place: Place | None = None
    text_names: list[str] = Field(default_factory=list, description="Unverified text read in photos")
    uncertain_reading: bool = Field(default=False, description="A matching or displayed photo reading was marked uncertain")
    dishes: list[Dish] = Field(default_factory=list)
    media: list[int] = Field(default_factory=list, description="Photo IDs for /v1/media/{id}/preview")


class AgentActivity(BaseModel):
    used: bool
    latency_s: float | None = None
    lookups: int
    error: str | None = None


class Age(BaseModel):
    as_of: str | None
    age_s: int | None


MAX_RESULTS = 10


class Answer(BaseModel):
    status: Literal["answered", "unknown"]
    answer: str = Field(description="Strip [p123] and [v45] citations when relaying the answer")
    results: list[Card] = Field(max_length=MAX_RESULTS)
    agent: AgentActivity | None = None
    current_location: Age | None = None


def agent_output(out: dict):
    """Expose only the published answer fields, including inside each card."""
    out = dict(out)
    out["results"] = out.get("results", [])[:MAX_RESULTS]
    if isinstance(out.get("agent"), dict):
        activity = out["agent"]
        out["agent"] = {k: activity.get(k) for k in ("used", "latency_s", "error")} | {
            "lookups": sum(1 for t in activity.get("trace", []) if t.get("step") == "tool")
        }
    return Answer.model_validate(out).model_dump(mode="json", exclude_unset=True)


def public_schema(app):
    """Generate once using only the included routes. No request or DB inputs."""
    spec = app.openapi()
    spec["servers"] = [
        {
            "url": "https://{host}:8443",
            "description": "Private HTTPS proxy",
            "variables": {"host": {"default": "crumbs-host"}},
        },
        {
            "url": "http://{host}:8770",
            "description": "Direct private connection",
            "variables": {"host": {"default": "crumbs-host"}},
        },
    ]
    spec["security"] = [{"bearer": []}]
    spec["components"]["securitySchemes"] = {
        "bearer": {
            "type": "http",
            "scheme": "bearer",
            "description": "Read-only agent token, capped at privacy tier 1. Never show in chat.",
        }
    }
    for path, routes in spec["paths"].items():
        operation = routes["get"]
        if path in ("/v1/health", "/v1/skill"):
            operation["security"] = []
        if operation["responses"].pop("422", None):
            operation["responses"]["400"] = {"description": "Invalid request parameters"}
    for name in ("HTTPValidationError", "ValidationError"):
        spec["components"]["schemas"].pop(name, None)
    return spec


class Liveness(BaseModel):
    status: Literal["ok"]


class Count(BaseModel):
    count: int


class Unavailable(BaseModel):
    error: str


class Media(BaseModel):
    media_id: int
    captured_at: str | None
    lat: float | None
    lon: float | None
    category: str | None
    evidence_types: list[str]


class SearchResults(BaseModel):
    results: list[Media]


class Visit(BaseModel):
    id: int
    started_at: str | None
    ended_at: str | None
    center_lat: float | None
    center_lon: float | None
    photo_count: int


class Visits(BaseModel):
    visits: list[Visit]


class PlaceCandidate(BaseModel):
    name: str
    kind: str | None
    cuisine: str | None
    evidence: str
    status: str


class DwellMatch(BaseModel):
    time_relation: str


class VisitDetails(BaseModel):
    visit: Visit
    photos: list[Media]
    place_candidates: list[PlaceCandidate]
    stay_matches: list[DwellMatch]


class DirectoryEntry(BaseModel):
    id: int
    lat: float
    lon: float
    name: str
    sector: str
    kind: str | None = None
    cuisine: str | None = None
    source: str
    provenance: str
    distance_m: float | None = None


class Places(BaseModel):
    places: list[DirectoryEntry]


class Nearby(Places):
    current_location: Age | None
    current_location_at: str | None
