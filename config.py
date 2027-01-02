# config.py
# ====================================================================
# SMART ATTENDANCE SYSTEM — PRODUCTION CONFIG (v4.7)
# ====================================================================

import os
import secrets
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/")
DB_NAME = os.getenv("DB_NAME", "smart_attendance")

COLLECTIONS = {
    "students": "students",
    "faculty": "faculty",
    "admins": "admins",
    "sessions": "sessions",
    "attendance": "attendance",
    "notices": "notices",
    "settings": "settings",
    "logs": "logs",
    "leave_requests": "leave_requests",
    "anonymous_reports": "anonymous_reports",
    "wellness_checkins": "wellness_checkins",
    "audit_chain": "audit_chain",
    "webhook_configs": "webhook_configs",
    "face_embeddings": "face_embeddings",
    "api_keys": "api_keys",
    "certificates": "certificates",
}

DEFAULT_SETTINGS = {
    "attendance_threshold": 75,
    "qr_expiry_seconds": 60,
    "session_duration_minutes": 5,
    "college_name": "Priyadarshini Bhagwati College of Engineering",
    "college_location": "Nagpur",
    "college_header": "Smart Attendance System",
    "sidebar_footer": "",
    "academic_year": "2024-25",
    "enable_location_tracking": True,
    "enable_ip_tracking": True,
    "maintenance_mode": False,
    "max_login_attempts": 5,
    "session_timeout_minutes": 30,
    "enable_face_verification": False,
    "require_face_login": False,
    "enable_geofencing": False,
    "default_language": "en",
    "green_metrics_enabled": True,
    "auto_cleanup_qr_hours": 24,
    "face_match_tolerance": 0.55,

    # Geo-fence defaults — WAS Nagpur city centre, now None so
    # geofence_settings page warns the admin to configure it.
    # (Backward-compat: if zones list empty AND lat/lng set, we still
    #  use them — see utils/geofence._normalize_zones.)
    "classroom_lat": None,
    "classroom_lng": None,
    "classroom_radius_m": 150,
    "classroom_name": "Classroom",
    "geofence_zones": [],   # v4.7 — list of {name, lat, lng, radius_m}

    # Webhook
    "webhook_url": "",
    "webhook_enabled": False,
    "webhook_secret": "",                    # v4.7 — HMAC signing secret
    "webhook_low_attendance_threshold": 75,  # v4.7 — fires below this %

    # Green Panel (SDG 12)
    "paper_sheets_per_30": 1.0,              # v4.7
    "co2e_per_sheet_g": 5.0,                 # v4.7

    # Offline queue grace window
    "offline_max_age_seconds": 3600,         # v4.7 — 1 hour
}

APP_NAME = "Smart Attendance System"
APP_VERSION = "4.7.0"

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    logger.warning(
        "SECRET_KEY is not set in environment. Using a random key for this run. "
        "Set SECRET_KEY in .env for production."
    )

SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "False").lower() == "true"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

THEME = {
    "primary": "#1a237e",
    "primary-dark": "#0d1445",
    "primary-light": "#283593",
    "primary-soft": "#e8eaf6",
    "accent": "#3f51b5",
    "success": "#1a237e",
    "warning": "#283593",
    "danger": "#1a237e",
    "info": "#3f51b5",
    "dark": "#0d1445",
    "light": "#f5f6fa",
    "gray": "#757575",
    "card-bg": "#ffffff",
    "text-primary": "#1a237e",
    "text-secondary": "#424242",
}

REDIS_URL = os.getenv("REDIS_URL", "")