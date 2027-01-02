# utils/offline.py
# ====================================================================
# SDG 10 — OFFLINE QUEUE VALIDATION
# Validates offline-scanned QR payloads on sync.
# ====================================================================

import logging
from datetime import datetime

logger = logging.getLogger(__name__)


def validate_offline_scan(payload, student_id):
    """Validate an offline-scanned payload.

    payload = {
        "session_id": "...",
        "qr_timestamp": int,
        "qr_hash": "...",
        "lat": float, "lng": float, "accuracy_m": float,
        "scanned_at": iso-string (client, informational only)
    }

    Returns:
        (ok, message, session_data | None)
    """
    from utils.helpers import verify_qr_hash, get_settings
    from utils.database import db
    from utils.geofence import validate_location

    session_id = (payload or {}).get("session_id")
    qr_ts = (payload or {}).get("qr_timestamp")
    qr_hash = (payload or {}).get("qr_hash")

    if not session_id or not qr_ts or not qr_hash:
        return False, "Missing QR data", None

    # Verify HMAC signature
    if not verify_qr_hash(session_id, qr_ts, qr_hash):
        return False, "Invalid QR signature", None

    # Session must exist
    sess = db.sessions.find_one({"session_id": session_id})
    if not sess:
        return False, "Session not found", None

    # Age check: offline payloads can be older than qr_expiry_seconds
    # but should not be arbitrarily old.
    settings = get_settings()
    max_age = int(settings.get("offline_max_age_seconds", 3600))
    try:
        age = int(datetime.now().timestamp()) - int(qr_ts)
    except Exception:
        return False, "Invalid QR timestamp", None
    if age > max_age:
        return False, f"QR too old ({age}s > {max_age}s)", None

    # Session must still be active or at least not hard-expired
    if not sess.get("is_active", True):
        return False, "Session closed", None
    if sess.get("end_time") and datetime.now() > sess["end_time"]:
        return False, "Session expired", None

    # Duplicate check
    dup = db.attendance.find_one({"student_id": student_id, "session_id": session_id})
    if dup:
        return False, "Duplicate attendance", None

    # Geo-fence check using the saved lat/lng + accuracy
    allowed, msg, _info = validate_location(
        payload.get("lat"), payload.get("lng"),
        accuracy_m=payload.get("accuracy_m"),
        session_data=sess,
    )
    if not allowed:
        return False, f"Geofence: {msg}", None

    return True, "OK", sess