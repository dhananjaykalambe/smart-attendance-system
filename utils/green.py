# utils/green.py
# ====================================================================
# SDG 7 + 12 — GREEN IT (v4.7)
# Adds paper & carbon savings from real attendance records.
# ====================================================================

import os
import glob
import logging
from datetime import datetime, timedelta
from threading import Lock

logger = logging.getLogger(__name__)

_metrics_lock = Lock()
_metrics = {
    "cache_hits": 0,
    "cache_misses": 0,
    "qr_cleanups": 0,
    "qr_files_removed": 0,
    "requests_today": 0,
    "last_reset": datetime.now().date().isoformat(),
}


def track_cache_hit():
    with _metrics_lock:
        _metrics["cache_hits"] += 1
        _maybe_reset_day()


def track_cache_miss():
    with _metrics_lock:
        _metrics["cache_misses"] += 1
        _maybe_reset_day()


def track_request():
    with _metrics_lock:
        _metrics["requests_today"] += 1
        _maybe_reset_day()


def _maybe_reset_day():
    today = datetime.now().date().isoformat()
    if _metrics["last_reset"] != today:
        _metrics["requests_today"] = 0
        _metrics["last_reset"] = today


def cleanup_old_qr_files(hours=24, qr_folder="static/qr_codes"):
    if not os.path.isdir(qr_folder):
        return 0, 0

    cutoff = datetime.now() - timedelta(hours=hours)
    pattern = os.path.join(qr_folder, "qr_*.png")
    deleted = 0
    freed_bytes = 0

    for path in glob.glob(pattern):
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(path))
            if mtime < cutoff:
                size = os.path.getsize(path)
                os.remove(path)
                deleted += 1
                freed_bytes += size
        except Exception as e:
            logger.warning("QR cleanup skip %s: %s", path, e)

    with _metrics_lock:
        _metrics["qr_cleanups"] += 1
        _metrics["qr_files_removed"] += deleted

    return deleted, round(freed_bytes / 1024, 2)


def get_paper_savings():
    """Compute paper & carbon savings from real attendance records.

    Defaults (editable via settings):
        paper_sheets_per_30  = 1 sheet per 30 records per session (round up)
        co2e_per_sheet_g     = 5 g CO2e per sheet
    """
    from utils.database import db
    from utils.helpers import get_settings

    settings = get_settings()
    sheets_per_30 = float(settings.get("paper_sheets_per_30", 1.0))
    co2_per_sheet = float(settings.get("co2e_per_sheet_g", 5.0))

    total_sheets = 0.0
    total_records = 0
    sessions_considered = 0

    try:
        pipeline = [
            {"$group": {"_id": "$session_id", "count": {"$sum": 1}}},
        ]
        agg = list(db.attendance.aggregate(pipeline))
        for row in agg:
            recs = int(row.get("count", 0))
            if recs <= 0:
                continue
            sessions_considered += 1
            total_records += recs
            sheets = sheets_per_30 * ((recs + 29) // 30)  # ceil
            total_sheets += sheets
    except Exception as e:
        logger.warning("get_paper_savings error: %s", e)

    total_co2_g = total_sheets * co2_per_sheet
    return {
        "sheets_saved": round(total_sheets, 2),
        "co2e_saved_g": round(total_co2_g, 2),
        "co2e_saved_kg": round(total_co2_g / 1000, 4),
        "records_considered": total_records,
        "sessions_considered": sessions_considered,
        "sheets_per_30": sheets_per_30,
        "co2e_per_sheet_g": co2_per_sheet,
        "note": "Estimates — 1 sheet per 30 records per session, 5 g CO2e/sheet.",
    }


def get_green_metrics():
    with _metrics_lock:
        hits = _metrics["cache_hits"]
        misses = _metrics["cache_misses"]
        total = hits + misses
        hit_ratio = round((hits / total) * 100, 1) if total > 0 else 0.0
        estimated_wh_saved = hits * 0.05
        estimated_kwh_saved = round(estimated_wh_saved / 1000, 4)
        base = {
            "cache_hits": hits,
            "cache_misses": misses,
            "cache_hit_ratio_pct": hit_ratio,
            "requests_today": _metrics["requests_today"],
            "qr_cleanups_run": _metrics["qr_cleanups"],
            "qr_files_removed": _metrics["qr_files_removed"],
            "estimated_db_calls_saved": hits,
            "estimated_wh_saved": round(estimated_wh_saved, 2),
            "estimated_kwh_saved": estimated_kwh_saved,
            "note": "Rough energy estimate — see Green Panel for methodology.",
        }
    # Merge paper/carbon
    base.update(get_paper_savings())
    return base


def reset_metrics():
    with _metrics_lock:
        _metrics.update({
            "cache_hits": 0,
            "cache_misses": 0,
            "qr_cleanups": 0,
            "qr_files_removed": 0,
            "requests_today": 0,
            "last_reset": datetime.now().date().isoformat(),
        })