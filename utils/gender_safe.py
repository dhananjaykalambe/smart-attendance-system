# utils/gender_safe.py
# ====================================================================
# SDG 5 — GENDER EQUALITY
# Anonymous reporting + gender-masked analytics + parity dashboard
# ====================================================================

from datetime import datetime
import uuid
import logging

logger = logging.getLogger(__name__)

CATEGORIES = ("harassment", "discrimination", "ragging", "safety", "other")


# ====================================================================
# ANONYMOUS REPORTING
# ====================================================================
def submit_anonymous_report(category, content):
    """Store an anonymous complaint. No user_id, no IP."""
    from utils.database import db

    if category not in CATEGORIES:
        category = "other"
    if not content or not content.strip():
        return False, "Please describe the issue."

    doc = {
        "report_id": str(uuid.uuid4())[:8].upper(),
        "category": category,
        "content": content.strip()[:2000],
        "status": "open",
        "created_at": datetime.now(),
        "reviewed_at": None,
        "resolution_notes": "",
    }
    db.anonymous_reports.insert_one(doc)
    return True, f"Report submitted (ID: {doc['report_id']}). Thank you for speaking up."


def list_reports(status=None):
    from utils.database import db
    q = {}
    if status:
        q["status"] = status
    return list(db.anonymous_reports.find(q).sort("created_at", -1))


def update_report_status(report_id, status, notes=""):
    from utils.database import db
    if status not in ("open", "reviewed", "resolved"):
        return False
    r = db.anonymous_reports.update_one(
        {"report_id": report_id},
        {"$set": {
            "status": status,
            "reviewed_at": datetime.now(),
            "resolution_notes": notes,
        }},
    )
    return r.modified_count > 0


# ====================================================================
# GENDER-MASKED PARITY DASHBOARD
# ====================================================================
def get_parity_dashboard():
    """Aggregate-only stats by gender. Never exposes individuals."""
    from utils.database import db

    students = list(db.students.find({}))
    total_students = len(students)

    # Count students by gender (blank / unknown grouped separately)
    by_gender = {}
    for s in students:
        g = (s.get("gender") or "unspecified").lower()
        by_gender.setdefault(g, {"count": 0, "rolls": []})
        by_gender[g]["count"] += 1
        by_gender[g]["rolls"].append(s["roll_no"])

    # Attendance % per gender (aggregate)
    session_count = db.sessions.count_documents({})
    result = {}
    for g, info in by_gender.items():
        rolls = info["rolls"]
        if not rolls:
            result[g] = {"count": 0, "avg_attendance_pct": 0.0}
            continue
        attended = db.attendance.count_documents(
            {"student_id": {"$in": rolls}}
        )
        possible = session_count * len(rolls)
        pct = round((attended / possible) * 100, 2) if possible > 0 else 0.0
        result[g] = {"count": len(rolls), "avg_attendance_pct": pct}

    return {
        "total_students": total_students,
        "by_gender": result,
        "session_count": session_count,
    }