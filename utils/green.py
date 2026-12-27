# utils/green.py
# ====================================================================
# SDG 7 + 12 — GREEN IT
# - Cache metrics (energy savings proxy)
# - QR cleanup scheduler
# - Config-compression awareness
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


# ====================================================================
# SIMPLE IN-PROCESS METRICS
# ====================================================================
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


# ====================================================================
# QR CLEANUP
# ====================================================================
def cleanup_old_qr_files(hours=24, qr_folder="static/qr_codes"):
    """Delete QR PNGs older than `hours`. Returns (deleted_count, freed_kb)."""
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
            logger.warning(f"QR cleanup skip {path}: {e}")

    with _metrics_lock:
        _metrics["qr_cleanups"] += 1
        _metrics["qr_files_removed"] += deleted

    return deleted, round(freed_bytes / 1024, 2)


# ====================================================================
# GREEN METRICS SNAPSHOT
# ====================================================================
def get_green_metrics():
    """Return current energy/efficiency snapshot."""
    with _metrics_lock:
        hits = _metrics["cache_hits"]
        misses = _metrics["cache_misses"]
        total = hits + misses
        hit_ratio = round((hits / total) * 100, 1) if total > 0 else 0.0

        # Rough energy estimate:
        #   - each DB round-trip ≈ 0.05 Wh (server + network + IO)
        #   - each cache hit saves ~1 DB round-trip
        #   - 1000 Wh = 1 kWh
        estimated_db_calls_saved = hits
        estimated_wh_saved = hits * 0.05
        estimated_kwh_saved = round(estimated_wh_saved / 1000, 4)

        return {
            "cache_hits": hits,
            "cache_misses": misses,
            "cache_hit_ratio_pct": hit_ratio,
            "requests_today": _metrics["requests_today"],
            "qr_cleanups_run": _metrics["qr_cleanups"],
            "qr_files_removed": _metrics["qr_files_removed"],
            "estimated_db_calls_saved": estimated_db_calls_saved,
            "estimated_wh_saved": round(estimated_wh_saved, 2),
            "estimated_kwh_saved": estimated_kwh_saved,
            "note": "Rough estimate for demonstration. Real numbers depend on infra.",
        }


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