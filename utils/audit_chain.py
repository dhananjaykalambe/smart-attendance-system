# utils/audit_chain.py
# ====================================================================
# SDG 16 — BLOCKCHAIN-INSPIRED AUDIT CHAIN
# Append-only, hash-chained log. Any tampering breaks the chain.
# ====================================================================

from datetime import datetime
import hashlib
import json
import logging

logger = logging.getLogger(__name__)


def _canonical(payload):
    """Stable JSON encoding for hashing."""
    return json.dumps(payload, sort_keys=True, default=str).encode()


def _hash(prev_hash, seq, entry):
    payload = {
        "prev": prev_hash,
        "seq": seq,
        "action": entry.get("action", ""),
        "details": entry.get("details", ""),
        "ts": str(entry.get("timestamp", "")),
    }
    return hashlib.sha256(_canonical(payload)).hexdigest()


def append_audit_entry(action, details="", actor=None):
    """Append a new entry to the audit chain."""
    from utils.database import db

    try:
        last = db.audit_chain.find_one({}, sort=[("seq", -1)])
        if last:
            prev_hash = last.get("hash", "GENESIS")
            seq = int(last.get("seq", 0)) + 1
        else:
            prev_hash = "GENESIS"
            seq = 1

        entry = {
            "seq": seq,
            "action": action,
            "details": details,
            "actor": actor or "system",
            "timestamp": datetime.now(),
            "prev_hash": prev_hash,
        }
        entry["hash"] = _hash(prev_hash, seq, entry)

        db.audit_chain.insert_one(entry)
        return True
    except Exception as e:
        logger.error(f"append_audit_entry failed: {e}")
        return False


def verify_chain():
    """Verify integrity of the entire chain.

    Returns:
        { "valid": bool, "count": int, "broken_at": int|None }
    """
    from utils.database import db

    try:
        entries = list(db.audit_chain.find({}).sort("seq", 1))
        if not entries:
            return {"valid": True, "count": 0, "broken_at": None}

        prev = "GENESIS"
        for e in entries:
            expected = _hash(prev, int(e["seq"]), e)
            if e.get("hash") != expected or e.get("prev_hash") != prev:
                return {
                    "valid": False,
                    "count": len(entries),
                    "broken_at": e.get("seq"),
                }
            prev = e["hash"]

        return {"valid": True, "count": len(entries), "broken_at": None}
    except Exception as e:
        logger.error(f"verify_chain error: {e}")
        return {"valid": False, "count": 0, "broken_at": None, "error": str(e)}


def get_chain_stats():
    from utils.database import db
    count = db.audit_chain.count_documents({})
    last = db.audit_chain.find_one({}, sort=[("seq", -1)])
    return {
        "count": count,
        "last_seq": last.get("seq") if last else 0,
        "last_hash": last.get("hash") if last else "GENESIS",
        "last_timestamp": last.get("timestamp") if last else None,
    }


def get_recent_entries(limit=20):
    from utils.database import db
    return list(db.audit_chain.find({}).sort("seq", -1).limit(limit))