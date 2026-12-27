from math import asin, ceil, cos, radians, sin, sqrt

from app.errors import CommerceError

EARTH_RADIUS_KM = 6371
SPEED_KMH = 25

CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITY_NAMES = {city.lower(): city for city in CITY_CENTRES} | {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "madras": "Chennai",
    "new delhi": "Delhi",
}


def normalize_city(text: str) -> str:
    city = CITY_NAMES.get(" ".join(text.lower().split()))
    if city is None:
        raise CommerceError(
            "UNKNOWN_CITY",
            f"We do not deliver there. We deliver in {', '.join(CITY_CENTRES)}.",
        )
    return city


def user_location(city: str, lat: float | None, lng: float | None) -> tuple[float, float]:
    """The user's own coordinates when both are set, otherwise the city centre."""
    if lat is not None and lng is not None:
        return lat, lng
    return CITY_CENTRES[normalize_city(city)]


def distance_km(start: tuple[float, float], end: tuple[float, float]) -> float:
    """Straight-line (haversine) distance between two (lat, lng) points."""
    lat1, lng1, lat2, lng2 = map(radians, (*start, *end))
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(a))


def travel_minutes(km: float) -> int:
    # Rounding first stops float noise such as 12.000000000000002 from becoming 13.
    return ceil(round(km / SPEED_KMH * 60, 6))


def eta_minutes(prep_minutes: int, km: float) -> int:
    return prep_minutes + travel_minutes(km)
