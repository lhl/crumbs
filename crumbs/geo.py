"""Offline geography helpers: distances, grid cells, and reverse geocoding.

Reverse geocoding uses the reverse_geocoder package, whose GeoNames
cities1000 data ships with it (CC BY 4.0, GeoNames). Coordinates never
leave the machine. Results are coarse by design: the nearest town of 1,000+
people, its first-level region, and the country.
"""

import math
from functools import lru_cache

CC_NAMES = {
    "JP": "Japan", "TW": "Taiwan", "US": "United States", "KR": "South Korea",
    "CN": "China", "HK": "Hong Kong", "TH": "Thailand", "VN": "Vietnam",
    "SG": "Singapore", "MY": "Malaysia", "ID": "Indonesia", "PH": "Philippines",
    "GB": "United Kingdom", "FR": "France", "DE": "Germany", "IT": "Italy",
    "ES": "Spain", "PT": "Portugal", "NL": "Netherlands", "CH": "Switzerland",
    "AT": "Austria", "CZ": "Czechia", "AU": "Australia", "NZ": "New Zealand",
    "CA": "Canada", "MX": "Mexico", "IN": "India", "AE": "UAE", "TR": "Turkey",
    "MO": "Macau", "KH": "Cambodia", "LA": "Laos", "NP": "Nepal", "LK": "Sri Lanka",
}


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371000.0 * 2 * math.asin(math.sqrt(h))


def cell(lat: float, lon: float, deg: float = 0.01) -> tuple[int, int]:
    return math.floor(lat / deg), math.floor(lon / deg)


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
            "country_code": cc, "country": CC_NAMES.get(cc, cc)}


def locate(lat: float, lon: float) -> dict | None:
    """Nearest town, region, and country for a position (cached on a ~1 km grid)."""
    return _lookup(round(lat, 2), round(lon, 2))
