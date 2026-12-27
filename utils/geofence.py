# utils/geofence.py
# ====================================================================
# SDG 9 + 11 — GEO-FENCING (Smart Campus)
# Validates that attendance is marked from inside the classroom.
# ====================================================================

from math import radians, sin, cos, sqrt, atan2
import logging

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6371000.0


def haversine(lat1, lng1, lat2, lng2):
    """Distance between two GPS points in meters."""
    try:
        phi1 = radians(float(lat1))
        phi2 = radians(float(lat2))
        dphi = radians(float(lat2) - float(lat1))
        dl = radians(float(lng2) - float(lng1))
        a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dl / 2) ** 2
        c = 2 * atan2(sqrt(a), sqrt(1 - a))
        return EARTH_RADIUS_M * c
    except Exception as e:
        logger.warning(f"haversine error: {e}")
        return float("inf")


def is_within_geofence(user_lat, user_lng, center_lat, center_lng, radius_m):
    """True if user is inside the radius (inclusive)."""
    if user_lat is None or user_lng is None:
        return False
    try:
        d = haversine(user_lat, user_lng, center_lat, center_lng)
        return d <= float(radius_m)
    except Exception:
        return False


def validate_location(user_lat, user_lng):
    """Validate against current settings.

    Returns:
        (allowed: bool, message: str, distance_m: float|None)

    Behaviour:
      - If geofencing is disabled in settings → always allowed.
      - If user didn't supply coordinates → denied only when geofencing is on.
      - Otherwise compares distance to configured classroom center/radius.
    """
    from utils.helpers import get_settings

    settings = get_settings()
    enabled = settings.get("enable_geofencing", False)

    if not enabled:
        return True, "Geo-fencing disabled", None

    if user_lat is None or user_lng is None:
        return False, "Location required. Please allow GPS access.", None

    c_lat = settings.get("classroom_lat", 0.0)
    c_lng = settings.get("classroom_lng", 0.0)
    radius = settings.get("classroom_radius_m", 80)

    if not c_lat or not c_lng:
        return True, "Classroom not configured", None

    try:
        d = haversine(user_lat, user_lng, c_lat, c_lng)
    except Exception:
        return False, "Invalid coordinates", None

    if d <= float(radius):
        return True, f"Inside classroom ({d:.0f} m)", d
    return (
        False,
        f"You are {d:.0f} m from the classroom (allowed: {radius} m). "
        f"Please move closer and try again.",
        d,
    )