"""Geolocation validation and Haversine distance computation (server-side)."""
import math

EARTH_RADIUS_METERS = 6_371_000.0


def parse_coordinates(latitude, longitude) -> tuple[float, float] | None:
    """Validate and return (lat, lng) floats or None if invalid/missing/Null Island."""
    if latitude is None or longitude is None or isinstance(latitude, bool) or isinstance(longitude, bool):
        return None
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (ValueError, TypeError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    # Reject Null Island (0, 0), a common placeholder/broken GPS reading.
    if abs(lat) < 1e-6 and abs(lng) < 1e-6:
        return None
    return lat, lng


def parse_accuracy(accuracy_meters) -> tuple[float | None, bool]:
    """Validate optional GPS accuracy (meters). Returns (value_or_none, is_valid)."""
    if accuracy_meters is None or accuracy_meters == "":
        return None, True
    if isinstance(accuracy_meters, bool):
        return None, False
    try:
        acc = float(accuracy_meters)
    except (ValueError, TypeError):
        return None, False
    if not math.isfinite(acc) or acc < 0 or acc > 100_000.0:
        return None, False
    return acc, True


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_METERS * c
