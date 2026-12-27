# utils/wellbeing.py
# ====================================================================
# SDG 3 — GOOD HEALTH & WELL-BEING
# Leave management, burnout detection, wellness check-ins
# ====================================================================

from datetime import datetime, timedelta
import uuid
import logging

logger = logging.getLogger(__name__)


# ====================================================================
# LEAVE REQUESTS
# ====================================================================
def create_leave_request(student_id, date_from, date_to, leave_type, reason):
    """Create a pending leave request."""
    from utils.database import db

    if not student_id or not date_from or not date_to:
        return False, "Missing required fields."

    if leave_type not in ("medical", "family", "other"):
        leave_type = "other"

    doc = {
        "leave_id": str(uuid.uuid4())[:8].upper(),
        "student_id": student_id,
        "date_from": str(date_from),
        "date_to": str(date_to),
        "leave_type": leave_type,
        "reason": (reason or "").strip()[:500],
        "status": "pending",
        "created_at": datetime.now(),
        "reviewed_by": None,
        "reviewed_at": None,
        "review_notes": "",
    }
    db.leave_requests.insert_one(doc)
    return True, f"Leave request {doc['leave_id']} submitted."


def approve_leave(leave_id, reviewer_id, notes=""):
    from utils.database import db
    r = db.leave_requests.update_one(
        {"leave_id": leave_id, "status": "pending"},
        {
            "$set": {
                "status": "approved",
                "reviewed_by": reviewer_id,
                "reviewed_at": datetime.now(),
                "review_notes": notes,
            }
        },
    )
    return r.modified_count > 0


def reject_leave(leave_id, reviewer_id, notes=""):
    from utils.database import db
    r = db.leave_requests.update_one(
        {"leave_id": leave_id, "status": "pending"},
        {
            "$set": {
                "status": "rejected",
                "reviewed_by": reviewer_id,
                "reviewed_at": datetime.now(),
                "review_notes": notes,
            }
        },
    )
    return r.modified_count > 0


def get_leave_requests(student_id=None, status=None):
    from utils.database import db
    q = {}
    if student_id:
        q["student_id"] = student_id
    if status:
        q["status"] = status
    return list(db.leave_requests.find(q).sort("created_at", -1))


# ====================================================================
# BURNOUT DETECTION
# ====================================================================
def detect_burnout(min_days=30):
    """Flag students who attended 100% with zero approved leaves
    in the last `min_days` days."""
    from utils.database import db

    cutoff = datetime.now() - timedelta(days=min_days)
    students = list(db.students.find({}))
    flags = []

    for s in students:
        roll = s["roll_no"]
        # Approved leaves in window?
        leaves = db.leave_requests.count_documents(
            {"student_id": roll, "status": "approved",
             "created_at": {"$gte": cutoff}}
        )
        if leaves > 0:
            continue

        # Sessions in window
        sessions = db.sessions.count_documents(
            {"start_time": {"$gte": cutoff}}
        )
        if sessions == 0:
            continue

        attended = db.attendance.count_documents(
            {"student_id": roll, "time": {"$gte": cutoff}}
        )
        if attended == sessions and sessions >= min_days / 3:
            flags.append({
                "student_id": roll,
                "name": s.get("name", ""),
                "sessions": sessions,
                "attended": attended,
                "message": (
                    f"Attended {attended}/{sessions} — no leaves in "
                    f"{min_days} days. Consider a wellness check-in."
                ),
            })
    return flags


# ====================================================================
# WELLNESS CHECK-INS
# ====================================================================
MOODS = ("great", "ok", "stressed", "burnout")


def submit_wellness_checkin(student_id, mood, note=""):
    from utils.database import db
    if mood not in MOODS:
        return False, "Invalid mood."
    db.wellness_checkins.insert_one({
        "student_id": student_id,
        "mood": mood,
        "note": (note or "")[:300],
        "timestamp": datetime.now(),
    })
    return True, "Check-in recorded."


def get_wellness_summary(days=30):
    """Aggregate moods over the last `days` — for admin dashboard."""
    from utils.database import db

    cutoff = datetime.now() - timedelta(days=days)
    docs = list(db.wellness_checkins.find({"timestamp": {"$gte": cutoff}}))

    counts = {m: 0 for m in MOODS}
    for d in docs:
        m = d.get("mood")
        if m in counts:
            counts[m] += 1

    total = sum(counts.values())
    return {
        "counts": counts,
        "total": total,
        "window_days": days,
    }


def get_recent_checkins(limit=20):
    from utils.database import db
    return list(
        db.wellness_checkins.find({}).sort("timestamp", -1).limit(limit)
    )