"""Offline geography helpers: distances, grid cells, and reverse geocoding.

Reverse geocoding uses the reverse_geocoder package, whose GeoNames
cities1000 data ships with it (CC BY 4.0, GeoNames). Coordinates never
leave the machine. Results are coarse by design: the nearest town of 1,000+
people, its first-level region, and the country.
"""

import math
from functools import lru_cache

CC_NAMES = {
    "AE": "UAE", "AR": "Argentina", "AT": "Austria", "AU": "Australia", "BE": "Belgium", "BR": "Brazil",
    "CA": "Canada", "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia", "CZ": "Czechia",
    "DE": "Germany", "DK": "Denmark", "EG": "Egypt", "ES": "Spain", "FI": "Finland", "FJ": "Fiji",
    "FR": "France", "GB": "United Kingdom", "GH": "Ghana", "GR": "Greece", "GU": "Guam", "HK": "Hong Kong",
    "HR": "Croatia", "HU": "Hungary", "ID": "Indonesia", "IE": "Ireland", "IL": "Israel", "IN": "India",
    "IS": "Iceland", "IT": "Italy", "JP": "Japan", "KE": "Kenya", "KH": "Cambodia", "KR": "South Korea",
    "LA": "Laos", "LK": "Sri Lanka", "MA": "Morocco", "MM": "Myanmar", "MN": "Mongolia", "MO": "Macau",
    "MV": "Maldives", "MX": "Mexico", "MY": "Malaysia", "NL": "Netherlands", "NO": "Norway", "NP": "Nepal",
    "NR": "Nauru", "NZ": "New Zealand", "PE": "Peru", "PH": "Philippines", "PL": "Poland", "PR": "Puerto Rico",
    "PT": "Portugal", "QA": "Qatar", "RU": "Russia", "SA": "Saudi Arabia", "SE": "Sweden", "SG": "Singapore",
    "TH": "Thailand", "TR": "Turkey", "TW": "Taiwan", "US": "United States", "VN": "Vietnam", "ZA": "South Africa",
}


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371000.0 * 2 * math.asin(math.sqrt(min(1.0, max(0.0, h))))


def angular_radius(lat: float, radius_m: float) -> tuple[float, float]:
    """A conservative spherical bounding box for the exact distance test."""
    angle = max(0, radius_m) / 6371000.0
    dlat = math.degrees(angle)
    if abs(lat) + dlat >= 90:
        return dlat, 180.0
    return dlat, math.degrees(math.asin(min(1, math.sin(angle) / math.cos(math.radians(lat)))))


def cell(lat: float, lon: float, deg: float = 0.01) -> tuple[int, int]:
    return math.floor(lat / deg), math.floor(lon / deg)


def search_point(lat, lon, approximate):
    return (round(lat, 2), round(lon, 2)) if approximate else (lat, lon)


def windows(lat, lon, radius_m, *, approximate=False):
    """Disjoint R*Tree windows, including the opposite side of the date line."""
    dlat, dlon = angular_radius(lat, radius_m)
    if approximate:
        # The R*Tree holds unrounded source locations. A point up to half
        # a grid cell beyond the circle can round back into the search.
        dlat += 0.005
        dlon += 0.005
    west, east = lon - dlon, lon + dlon
    if dlon >= 180:
        spans = [(-180, 180)]
    elif west <= -180:
        spans = [(-180, east), (west + 360, 180)]
    elif east >= 180:
        spans = [(west, 180), (-180, east - 360)]
    else:
        spans = [(west, east)]
    for left, right in spans:
        yield lat - dlat, lat + dlat, left, right


def visits_within(conn, lat, lon, radius_m, *, newest=False, approximate=False):
    """Apply the same requested precision to both ends of a radius search."""
    found = []
    lat, lon = search_point(lat, lon, approximate)
    for bounds in windows(lat, lon, radius_m, approximate=approximate):
        for visit in conn.execute("""SELECT v.* FROM visit_bounds b JOIN visits v ON v.id=b.id
                WHERE b.north>=? AND b.south<=? AND b.east>=? AND b.west<=?""", bounds):
            center = search_point(visit["center_lat"], visit["center_lon"], approximate)
            distance = haversine_m(lat, lon, *center)
            if distance <= radius_m:
                found.append((distance, visit))
    return sorted(found, key=lambda hit: (hit[1]["started_at"] or "", hit[1]["id"]), reverse=newest)


@lru_cache(maxsize=1)
def _rg():
    try:
        import reverse_geocoder
    except ImportError:  # pragma: no cover - core dependency, but keep callers working
        return None
    return reverse_geocoder


@lru_cache(maxsize=100_000)
def _lookup(lat2: float, lon2: float):
    rg = _rg()
    if rg is None:
        return None
    try:
        hit = rg.search([(lat2, lon2)], mode=1, verbose=False)[0]
    except TypeError:  # older releases have no verbose flag
        hit = rg.search([(lat2, lon2)], mode=1)[0]
    cc = hit.get("cc")
    return {"city": hit.get("name"), "region": hit.get("admin1") or None,
            "country_code": cc, "country": CC_NAMES.get(cc, cc),
            "distance_m": haversine_m(lat2, lon2, float(hit["lat"]), float(hit["lon"]))}


def locate(lat: float, lon: float) -> dict | None:
    """Nearest town, region, and country for a position (cached on a ~1 km grid)."""
    return _lookup(round(lat, 2), round(lon, 2))
