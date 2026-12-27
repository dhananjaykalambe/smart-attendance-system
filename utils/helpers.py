# utils/helpers.py
# ====================================================================
# HELPER FUNCTIONS — Production Hardened
# ====================================================================

from datetime import datetime, timedelta
import hashlib
import hmac
import logging
from flask import request, session

logger = logging.getLogger(__name__)


# ====================================================================
# SETTINGS
# ====================================================================
def get_settings():
    """Get system settings merged with defaults (per-request cached)."""
    from utils.database import db
    from config import DEFAULT_SETTINGS

    # per-request cache
    try:
        cached = getattr(request, "_settings_cache", None)
        if cached is not None:
            return cached
    except RuntimeError:
        pass

    doc = db.settings.find_one({}) or {}
    merged = dict(DEFAULT_SETTINGS)
    for k, v in doc.items():
        if k != "_id":
            merged[k] = v

    try:
        request._settings_cache = merged
    except RuntimeError:
        pass
    return merged


def get_college_header():
    settings = get_settings()
    name = settings.get("college_name", "Priyadarshini Bhagwati College of Engineering")
    location = settings.get("college_location", "Nagpur")
    return f"🎓 {name}, {location}"


# ====================================================================
# QR HASH — uses config.SECRET_KEY (same as Flask session key)
# ====================================================================
def generate_secure_qr_hash(session_id, timestamp):
    """HMAC-SHA256 of 'session_id:timestamp'."""
    from config import SECRET_KEY

    secret = SECRET_KEY
    if isinstance(secret, str):
        secret = secret.encode()
    message = f"{session_id}:{timestamp}".encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()[:16]


def verify_qr_hash(session_id, timestamp, provided_hash):
    """Constant-time verification."""
    if not provided_hash:
        return False
    expected = generate_secure_qr_hash(session_id, timestamp)
    return hmac.compare_digest(expected, provided_hash)


# ====================================================================
# CLIENT IP — proxy-aware (anti-spoof)
# ====================================================================
def get_client_ip():
    """Return the client IP, taking the RIGHT-most X-Forwarded-For entry."""
    xff = request.headers.get("X-Forwarded-For")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-1]
    real = request.headers.get("X-Real-IP")
    if real:
        return real.strip()
    return request.remote_addr or "unknown"


# ====================================================================
# SESSION STATE
# ====================================================================
def is_session_active(end_time):
    if not end_time:
        return True
    return datetime.now() <= end_time


# ====================================================================
# SIDEBAR (kept for backward compatibility)
# ====================================================================
def get_sidebar_links():
    role = session.get("role")
    common_links = [
        {"url": "/attendance", "icon": "📜", "text": "Attendance Records"},
        {"url": "/subject_details", "icon": "📚", "text": "Subject Details"},
        {"url": "/about", "icon": "ℹ️", "text": "About"},
    ]
    if role == "faculty":
        return {"main": [
            {"url": "/faculty_dashboard", "icon": "📊", "text": "Dashboard"},
            {"url": "/create_session", "icon": "➕", "text": "Create Session"},
            {"url": "/add_student", "icon": "👥", "text": "Manage Students"},
            {"url": "/students_report", "icon": "📑", "text": "Reports"},
        ], "common": common_links}
    if role == "admin":
        return {"main": [
            {"url": "/admin_dashboard", "icon": "👑", "text": "Dashboard"},
            {"url": "/admin/manage_faculty", "icon": "👥", "text": "Manage Faculty"},
            {"url": "/admin/manage_students", "icon": "👨‍🎓", "text": "Manage Students"},
            {"url": "/admin/manage_sessions", "icon": "📊", "text": "Manage Sessions"},
            {"url": "/admin/system_settings", "icon": "⚙️", "text": "System Settings"},
            {"url": "/admin/change_password", "icon": "🔐", "text": "Change Password"},
        ], "common": common_links}
    if role == "student":
        return {"main": [
            {"url": "/student_dashboard", "icon": "📊", "text": "Dashboard"},
            {"url": "/scan", "icon": "📷", "text": "Scan QR"},
        ], "common": common_links}
    return {"main": [
        {"url": "/", "icon": "🏠", "text": "Home"},
        {"url": "/login", "icon": "🔐", "text": "Login"},
    ], "common": [
        {"url": "/subject_details", "icon": "📚", "text": "Subject Details"},
        {"url": "/about", "icon": "ℹ️", "text": "About"},
    ]}


# ====================================================================
# DASHBOARD STATS
# ====================================================================
def get_dashboard_stats():
    from utils.database import db

    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    return {
        "total_students": db.students.count_documents({}),
        "total_faculty": db.faculty.count_documents({}),
        "total_sessions": db.sessions.count_documents({}),
        "total_attendance": db.attendance.count_documents({}),
        "today_sessions": db.sessions.count_documents({"created_at": {"$gte": today_start}}),
        "active_sessions": db.sessions.count_documents(
            {"end_time": {"$gt": datetime.now()}, "is_active": True}
        ),
        "recent_notices": list(
            db.notices.find({}).sort("created_at", -1).limit(5)
        ),
    }


# ====================================================================
# LOW ATTENDANCE
# ====================================================================
def check_low_attendance(student_id):
    """Return subjects where the student is below threshold."""
    from utils.database import db

    settings = get_settings()
    threshold = settings.get("attendance_threshold", 75)

    student = db.students.find_one({"roll_no": student_id})
    if not student:
        return []

    student_branch = student.get("branch")

    # If sessions carry a branch field, filter by it; otherwise all
    session_filter = {}
    if student_branch:
        any_branch = db.sessions.count_documents({"branch": {"$exists": True, "$ne": None}})
        if any_branch:
            session_filter["branch"] = student_branch

    all_sessions = list(db.sessions.find(session_filter))
    attendance_records = list(db.attendance.find({"student_id": student_id}))

    subject_stats = {}
    for s in all_sessions:
        subj = s.get("subject")
        if not subj:
            continue
        subject_stats.setdefault(subj, {"total": 0, "attended": 0})
        subject_stats[subj]["total"] += 1

    for r in attendance_records:
        subj = r.get("subject")
        if subj in subject_stats:
            subject_stats[subj]["attended"] += 1

    alerts = []
    for subject, data in subject_stats.items():
        if data["total"] == 0:
            continue
        pct = (data["attended"] / data["total"]) * 100
        if pct < threshold:
            alerts.append({
                "subject": subject,
                "percentage": round(pct, 2),
                "required": threshold,
                "shortage": round(threshold - pct, 2),
            })
    return alerts


# ====================================================================
# ACTIVITY LOG
# ====================================================================
def log_activity(action, user_id, ip_address, details=""):
    """Insert log entry — never raise into caller."""
    from utils.database import db
    try:
        db.logs.insert_one({
            "action": action,
            "user_id": user_id,
            "role": session.get("role", "unknown"),
            "ip_address": ip_address,
            "details": details,
            "timestamp": datetime.now(),
        })
    except Exception as e:
        logger.warning(f"log_activity failed: {e}")