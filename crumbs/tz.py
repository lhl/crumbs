"""Camera UTC-offset estimation (IMP-03 v2; AUDIT BUG-05, BUG-08).

Photo times are camera wall-clock time. Most phones also record the UTC
offset (EXIF OffsetTimeOriginal, stored as `captured_offset_min`); that is
an observed fact and needs no estimate. For every other timed photo this
stage infers an offset, in 15-minute steps, from the strongest evidence
available, and records which method produced it:

1. ``gps-time``: the GPS fix carries its own UTC timestamp. Round the
   difference from the wall clock to a 15-minute step. Allow a residual
   of 5 minutes, reduced to 30 seconds if the step conflicts with the local
   time zone. An older fix can land close to a different step.
2. ``gps-zone``: the IANA zone at the photo's GPS position (offline
   boundary data via timezonefinder), with its DST-correct offset at that
   wall-clock time. Assumes the camera clock follows local time, which
   phones do.
3. ``track``: the location track overrides 2 for a camera-day when the
   zone offset leaves at least three of that day's GPS photos more than
   2 km from the track and one other offset puts the track within 300 m of
   at least three of them and 60% of such photos (a camera whose clock was
   not on local time). Among equally consistent offsets the one with the
   smallest total distance wins, then whole hours, then the smallest.
4. ``propagated``: photos without GPS take the offset of the nearest photo
   from the same known camera model within 24 h of wall-clock time, observed or
   estimated; then (``propagated-other``) the nearest photo from any
   camera within 24 h, since the owner's devices travel together (glasses
   and screenshots can lack offsets).
5. ``checkin-bracket``: if no such photo exists, require Foursquare check-ins
   before and after the camera time with a single offset throughout ±12 h.
   The final fallback is a known model's most common offset (``camera-default``).

Estimates are rows keyed by (photo, algorithm) and read through the
`current_media_time` view, which prefers a recorded offset and computes
UTC. Nothing here changes `media_items`.
"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .timeutil import utc_naive

ALGO = "tz-v5(exif>gps-time-5min-zone-conflict-30s>gps-zone>track>propagated>checkins-12h>camera,15min)"
PREFIX = "tz-"
STEP_MIN = 15
GPS_TIME_TOLERANCE_S = 5 * 60  # must be less than half a step to reject off-grid fixes
GPS_TIME_CONFLICT_S = 30
TRACK_AGREE_M = 300
TRACK_DISAGREE_M = 2000
PROPAGATE_HOURS = 24
CHECKIN_SPAN = timedelta(hours=12)


def snap(minutes: float) -> int:
    return int(round(minutes / STEP_MIN) * STEP_MIN)


@lru_cache(maxsize=1)
def _finder():
    from timezonefinder import TimezoneFinder

    return TimezoneFinder()


@lru_cache(maxsize=200_000)
def _zone_at(lat2: float, lon2: float) -> str | None:
    return _finder().timezone_at(lat=lat2, lng=lon2)


def zone_at(lat: float, lon: float) -> str | None:
    """IANA zone name at a position (cached on a ~1 km grid)."""
    return _zone_at(round(lat, 2), round(lon, 2))


def zone_offset_min(zone: str, local: datetime) -> int:
    off = ZoneInfo(zone).utcoffset(local)
    if off is None:
        raise ValueError("Time zone did not supply a UTC offset")
    return int(off.total_seconds() // 60)


def gps_time_offset(local: datetime, gps_utc: str | None, *, zone_offset: int | None = None) -> int | None:
    if not gps_utc:
        return None
    try:
        g = utc_naive(gps_utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None
    seconds = (local - g).total_seconds()
    step = snap(seconds / 60)
    conflict = zone_offset is not None and zone_offset != step
    tolerance = GPS_TIME_CONFLICT_S if conflict else GPS_TIME_TOLERANCE_S
    if abs(seconds - step * 60) > tolerance or not -12 * 60 <= step <= 14 * 60:
        return None
    return step


def _track_distances(track, ts_list, local: datetime, lat, lon, haversine_m, position_at) -> dict[int, float]:
    """Distance from the photo to the track at every 15-minute offset the track covers."""
    base = (local - datetime(1970, 1, 1)).total_seconds() * 1000
    dist = {}
    for step in range(-12 * 60, 14 * 60 + 1, STEP_MIN):
        pos = position_at(track, ts_list, base - step * 60_000)
        if pos is not None:
            dist[step] = haversine_m(lat, lon, pos[0], pos[1])
    return dist


class CheckinClocks:
    """Index provider wall clocks. No coordinates or venue identities are needed."""

    def __init__(self, conn):
        self.times, self.offsets = [], []
        for local, offset in conn.execute("""
                SELECT datetime(checked_utc,printf('%+d minutes',offset_min)) AS local,offset_min
                FROM checkins WHERE provider='foursquare' AND offset_min IS NOT NULL
                ORDER BY local"""):
            if local:
                self.times.append(datetime.fromisoformat(local))
                self.offsets.append(offset)

    def bracket(self, local: datetime) -> int | None:
        left = bisect_left(self.times, local - CHECKIN_SPAN)
        right = bisect_right(self.times, local + CHECKIN_SPAN)
        if right - left < 2 or not self.times[left] < local < self.times[right-1]:
            return None
        offsets = set(self.offsets[left:right])
        candidate = self.offsets[left]
        if len(offsets) == 1 and -720 <= candidate <= 840 and candidate % STEP_MIN == 0:
            return candidate
        return None


def _write_estimates(conn, estimates):
    # A check-in can change without affecting a single camera offset. Preserve
    # revision counters so those syncs do not trigger a full regroup.
    conn.execute("DELETE FROM tz_estimates WHERE created_by LIKE ? AND created_by!=?", (PREFIX + "%", ALGO))
    previous = {mid: tuple(fields) for mid, *fields in conn.execute(
        "SELECT media_id,offset_min,zone,method,track_distance_m FROM tz_estimates WHERE created_by=?", (ALGO,))}
    conn.executemany("DELETE FROM tz_estimates WHERE media_id=? AND created_by=?",
                     [(mid, ALGO) for mid, fields in previous.items() if estimates.get(mid) != fields])
    conn.executemany(
        "INSERT INTO tz_estimates (media_id, offset_min, zone, method, track_distance_m, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(mid, *fields, ALGO) for mid, fields in estimates.items() if previous.get(mid) != fields])


def estimate(conn, track_loader=None) -> dict:
    """Write this algorithm's estimates for every timed photo without a
    recorded offset (no commit; callers wrap it in a run)."""
    from .locations import _track, haversine_m, track_position_at

    track = (track_loader or _track)(conn)
    ts_list = [p[0] for p in track]
    t_lo, t_hi = (ts_list[0], ts_list[-1]) if ts_list else (0, -1)
    rows = conn.execute(
        """SELECT id, captured_local, captured_offset_min, gps_lat, gps_lon, gps_utc,
                  trim(COALESCE(camera_model, '')) AS camera
           FROM media_items WHERE captured_precision = 'second' ORDER BY captured_local, id""").fetchall()
    est: dict[int, tuple] = {}  # media_id -> (offset_min, zone, method, track_distance_m)
    observed: dict[int, int] = {}
    day_track: dict[tuple, list] = defaultdict(list)
    for r in rows:
        local = datetime.fromisoformat(r["captured_local"])
        if r["captured_offset_min"] is not None:
            observed[r["id"]] = r["captured_offset_min"]
            continue
        zone = zone_at(r["gps_lat"], r["gps_lon"]) if None not in (r["gps_lat"], r["gps_lon"]) else None
        z = zone_offset_min(zone, local) if zone is not None else None
        g = gps_time_offset(local, r["gps_utc"], zone_offset=z)
        if g is not None:
            est[r["id"]] = (g, None, "gps-time", None)
            continue
        if z is None:
            continue
        est[r["id"]] = (z, zone, "gps-zone", None)
        ms = (local - datetime(1970, 1, 1)).total_seconds() * 1000
        if track and t_lo - 15 * 3600_000 <= ms <= t_hi + 13 * 3600_000:
            dist = _track_distances(track, ts_list, local, r["gps_lat"], r["gps_lon"], haversine_m, track_position_at)
            if dist:
                est[r["id"]] = (z, zone, "gps-zone", round(dist[z], 1) if z in dist else None)
                if r["camera"] and dist.get(z, float("inf")) > TRACK_DISAGREE_M and min(dist.values()) <= TRACK_AGREE_M:
                    day_track[(r["camera"], r["captured_local"][:10])].append((r["id"], dist))

    overrides = 0
    for hits in day_track.values():
        if len(hits) < 3:
            continue
        fits: dict[int, list] = defaultdict(list)
        for mid, dist in hits:
            for step, d in dist.items():
                if d <= TRACK_AGREE_M:
                    fits[step].append((mid, d))
        step = max(fits, key=lambda s: (len(fits[s]), -sum(d for _, d in fits[s]), s % 60 == 0, -abs(s)))
        if len(fits[step]) < 3 or len(fits[step]) / len(hits) < 0.6:
            continue
        for mid, d in fits[step]:
            est[mid] = (step, est[mid][1], "track", round(d, 1))
            overrides += 1

    # 4. propagate along each camera's timeline, then across cameras
    def nearest(anchor_ts, anchors, t):
        i = bisect_left(anchor_ts, t)
        near = [anchors[j] for j in (i - 1, i) if 0 <= j < len(anchors)]
        near = [a for a in near if abs(a[0] - t) <= timedelta(hours=PROPAGATE_HOURS)]
        return min(near, key=lambda a: abs(a[0] - t))[1] if near else None

    def offset_of(r):
        return observed.get(r["id"], est.get(r["id"], (None,))[0])

    all_anchors = sorted((datetime.fromisoformat(r["captured_local"]), offset_of(r)) for r in rows if offset_of(r) is not None)
    all_ts = [t for t, _ in all_anchors]
    by_camera: dict[str, list] = defaultdict(list)
    for r in rows:
        by_camera[r["camera"]].append(r)
    clocks = None
    for camera, items in by_camera.items():
        anchors = [(datetime.fromisoformat(r["captured_local"]), offset_of(r))
                   for r in items if camera and offset_of(r) is not None]
        anchor_ts = [t for t, _ in anchors]
        common = Counter(o for _, o in anchors).most_common(1)
        for r in items:
            if offset_of(r) is not None:
                continue
            t = datetime.fromisoformat(r["captured_local"])
            for method, o in (("propagated", nearest(anchor_ts, anchors, t)),
                              ("propagated-other", nearest(all_ts, all_anchors, t))):
                if o is not None:
                    est[r["id"]] = (o, None, method, None)
                    break
            else:
                if clocks is None:
                    clocks = CheckinClocks(conn)
                if (offset := clocks.bracket(t)) is not None:
                    est[r["id"]] = (offset, None, "checkin-bracket", None)
                elif common:
                    est[r["id"]] = (common[0][0], None, "camera-default", None)

    _write_estimates(conn, est)
    methods = Counter(v[2] for v in est.values())
    return {
        "timed_photos": len(rows), "observed_offset": len(observed),
        "estimated": len(est), "by_method": dict(methods), "track_overrides": overrides,
        "no_offset": len(rows) - len(observed) - len(est),
    }
