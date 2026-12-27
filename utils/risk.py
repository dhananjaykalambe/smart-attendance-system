# utils/risk.py
# ====================================================================
# SDG 4 — EDUCATION INTELLIGENCE
# Early-warning / risk scoring for students
# ====================================================================

from datetime import datetime
import logging

logger = logging.getLogger(__name__)


# ====================================================================
# Core risk calculation
# ====================================================================
def predict_student_risk(student_id):
    """Return risk profile for a student.

    Output:
        {
            "student_id": ...,
            "overall_percentage": float,
            "risk_level": "low" | "medium" | "high",
            "subjects_at_risk": [ {subject, percentage, required, shortage} ],
            "sessions_needed": int,     # to reach threshold overall
            "remaining_sessions": int,
            "message": str,
        }
    """
    from utils.database import db
    from utils.helpers import get_settings

    settings = get_settings()
    threshold = float(settings.get("attendance_threshold", 75))

    student = db.students.find_one({"roll_no": student_id})
    if not student:
        return None

    # Sessions the student is expected to attend (branch-aware if possible)
    session_filter = {}
    branch = student.get("branch")
    if branch:
        any_branch = db.sessions.count_documents(
            {"branch": {"$exists": True, "$ne": None}}
        )
        if any_branch:
            session_filter["branch"] = branch

    sessions = list(db.sessions.find(session_filter))
    records = list(db.attendance.find({"student_id": student_id}))

    total = len(sessions)
    attended = len(records)
    overall_pct = round((attended / total) * 100, 2) if total > 0 else 0.0

    # Per-subject risk
    subj_map = {}
    for s in sessions:
        subj = s.get("subject")
        if not subj:
            continue
        subj_map.setdefault(subj, {"total": 0, "attended": 0})
        subj_map[subj]["total"] += 1

    for r in records:
        subj = r.get("subject")
        if subj in subj_map:
            subj_map[subj]["attended"] += 1

    subjects_at_risk = []
    for subj, data in subj_map.items():
        if data["total"] == 0:
            continue
        pct = (data["attended"] / data["total"]) * 100
        if pct < threshold:
            subjects_at_risk.append({
                "subject": subj,
                "percentage": round(pct, 2),
                "required": threshold,
                "shortage": round(threshold - pct, 2),
            })

    # Overall: how many more sessions needed to reach threshold?
    sessions_needed = 0
    if total > 0 and overall_pct < threshold:
        # need: (attended + x) / (total + x) >= threshold/100
        # solve for x
        target = threshold / 100.0
        if target < 1.0:
            x = (target * total - attended) / (1 - target)
            sessions_needed = max(0, int(x + 0.999))  # ceil
        else:
            sessions_needed = total  # extreme

    # Risk level — simple rule-based, extendable to ML
    if overall_pct >= 85:
        risk_level = "low"
    elif overall_pct >= threshold:
        risk_level = "medium"
    else:
        risk_level = "high"

    # Message
    if risk_level == "high":
        message = (f"⚠️ High risk — attend next {sessions_needed} class(es) "
                   f"to reach {threshold:.0f}%.")
    elif risk_level == "medium":
        message = f"👍 On track — maintain attendance above {threshold:.0f}%."
    else:
        message = "🌟 Excellent attendance — keep it up!"

    return {
        "student_id": student_id,
        "student_name": student.get("name", ""),
        "overall_percentage": overall_pct,
        "risk_level": risk_level,
        "subjects_at_risk": subjects_at_risk,
        "sessions_needed": sessions_needed,
        "remaining_sessions": total - attended,
        "message": message,
    }


# ====================================================================
# Class-level summary (admin / faculty dashboard)
# ====================================================================
def get_class_risk_summary():
    """Return list of all students with their risk profile."""
    from utils.database import db

    students = list(db.students.find({}).sort("roll_no", 1))
    out = []
    for s in students:
        r = predict_student_risk(s["roll_no"])
        if r:
            out.append(r)

    # Sort by highest risk first
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (order.get(x["risk_level"], 3), x["overall_percentage"]))
    return out


def get_risk_counts():
    """Quick counts for dashboard cards."""
    summary = get_class_risk_summary()
    return {
        "high": sum(1 for s in summary if s["risk_level"] == "high"),
        "medium": sum(1 for s in summary if s["risk_level"] == "medium"),
        "low": sum(1 for s in summary if s["risk_level"] == "low"),
        "total": len(summary),
    }