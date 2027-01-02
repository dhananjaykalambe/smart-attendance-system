# utils/geofence.py
# ====================================================================
# SDG 9 + 11 — GEO-FENCING (Smart Campus, multi-zone)
# Fixes:
#   • Accuracy-aware validation (pads the radius with the reported
#     GPS accuracy — solves "I'm in the room but it says too far")
#   • Multi-zone support (admin can define several allowed zones)
#   • Detailed logging for debugging (coords, accuracy, dist, radius)
#   • Sensible upper bound on reported accuracy (ignores 1000m+ junk)
# ====================================================================

from math import radians, sin, cos, sqrt, atan2
import logging

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6371000.0
MAX_ACCURACY_M = 500.0     # ignore GPS readings worse than this for padding
DEFAULT_RADIUS_M = 150.0   # was 80 — too tight for laptop/browser GPS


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
        logger.warning("haversine error: %s", e)
        return float("inf")


def _normalize_zones(settings):
    """Return list of zones. Prefers new multi-zone list; falls back
    to single classroom_lat/lng for backward compatibility."""
    zones_raw = settings.get("geofence_zones") or []
    out = []
    for z in zones_raw:
        try:
            lat = float(z.get("lat"))
            lng = float(z.get("lng"))
            rad = float(z.get("radius_m", DEFAULT_RADIUS_M))
            if -90 <= lat <= 90 and -180 <= lng <= 180 and rad > 0:
                out.append({
                    "name": z.get("name") or "Zone",
                    "lat": lat,
                    "lng": lng,
                    "radius_m": rad,
                })
        except Exception:
            continue

    if out:
        return out

    # Fallback: legacy single classroom coords
    lat = settings.get("classroom_lat")
    lng = settings.get("classroom_lng")
    if lat not in (None, 0) and lng not in (None, 0):
        try:
            out.append({
                "name": settings.get("classroom_name", "Classroom"),
                "lat": float(lat),
                "lng": float(lng),
                "radius_m": float(settings.get("classroom_radius_m", DEFAULT_RADIUS_M)),
            })
        except Exception:
            pass
    return out


def is_within_geofence(user_lat, user_lng, center_lat, center_lng, radius_m):
    if user_lat is None or user_lng is None:
        return False
    try:
        return haversine(user_lat, user_lng, center_lat, center_lng) <= float(radius_m)
    except Exception:
        return False


def validate_location(user_lat, user_lng, accuracy_m=None, session_data=None):
    """Validate a user's location against configured zones.

    Args:
        user_lat, user_lng: float (or numeric string)
        accuracy_m:         browser-reported GPS accuracy, meters (optional)
        session_data:       optional session doc (not required)

    Returns:
        (allowed: bool, message: str, info: dict)
    """
    from utils.helpers import get_settings

    settings = get_settings()
    if not settings.get("enable_geofencing", False):
        return True, "Geo-fencing disabled", {"allowed": True, "reason": "disabled"}

    if user_lat is None or user_lng is None:
        return (
            False,
            "Location required. Please allow GPS access and retry.",
            {"allowed": False, "reason": "no_coords"},
        )

    try:
        u_lat = float(user_lat)
        u_lng = float(user_lng)
    except Exception:
        return False, "Invalid location coordinates.", {"allowed": False, "reason": "bad_coords"}

    # Normalize accuracy
    try:
        acc = float(accuracy_m) if accuracy_m is not None else 0.0
    except Exception:
        acc = 0.0
    if acc < 0:
        acc = 0.0
    acc_pad = min(acc, MAX_ACCURACY_M)

    zones = _normalize_zones(settings)
    if not zones:
        logger.warning("geofencing enabled but no zones configured — allowing scan")
        return True, "No zones configured — allowed", {"allowed": True, "reason": "no_zones"}

    # Find the nearest zone
    best = None  # (distance, zone)
    for z in zones:
        d = haversine(u_lat, u_lng, z["lat"], z["lng"])
        if best is None or d < best[0]:
            best = (d, z)

    distance, zone = best
    allowed_radius = zone["radius_m"] + acc_pad
    allowed = distance <= allowed_radius

    info = {
        "user_lat": u_lat,
        "user_lng": u_lng,
        "accuracy_m": acc,
        "zone": zone["name"],
        "zone_lat": zone["lat"],
        "zone_lng": zone["lng"],
        "distance_m": round(distance, 2),
        "radius_m": zone["radius_m"],
        "accuracy_pad_m": acc_pad,
        "allowed_radius_m": round(allowed_radius, 2),
        "allowed": allowed,
    }

    logger.info(
        "geofence: user=(%.6f,%.6f) acc=±%.0fm | nearest=%s (%.6f,%.6f) r=%.0fm "
        "| dist=%.1fm allowed=%.1fm → %s",
        u_lat, u_lng, acc, zone["name"], zone["lat"], zone["lng"],
        zone["radius_m"], distance, allowed_radius,
        "ALLOW" if allowed else "DENY",
    )

    if allowed:
        return (
            True,
            f"Inside {zone['name']} ({distance:.0f}m / {allowed_radius:.0f}m allowed)",
            info,
        )

    return (
        False,
        f"You are {distance:.0f}m from {zone['name']} "
        f"(allowed {allowed_radius:.0f}m incl. ±{acc:.0f}m GPS accuracy). "
        f"Move closer and retry.",
        info,
    )