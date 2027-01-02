# utils/api_keys.py
# ====================================================================
# SDG 17 — API KEY AUTHENTICATION
# Keys stored hashed (SHA-256). Revocable. Per-key label.
# ====================================================================

import hashlib
import secrets
import logging
from datetime import datetime
from functools import wraps
from flask import request, jsonify, session

logger = logging.getLogger(__name__)


def _hash_key(raw_key):
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key(label="default"):
    """Generate a new API key. Returns (raw_key, doc). Raw is shown once."""
    from utils.database import db
    raw = "sa_" + secrets.token_urlsafe(32)
    doc = {
        "key_id": secrets.token_hex(6),
        "label": label or "default",
        "key_hash": _hash_key(raw),
        "created_at": datetime.now(),
        "revoked": False,
        "revoked_at": None,
        "last_used": None,
    }
    db.api_keys.insert_one(doc)
    return raw, doc


def revoke_api_key(key_id):
    from utils.database import db
    r = db.api_keys.update_one(
        {"key_id": key_id, "revoked": False},
        {"$set": {"revoked": True, "revoked_at": datetime.now()}},
    )
    return r.modified_count > 0


def list_api_keys():
    from utils.database import db
    keys = list(db.api_keys.find({}).sort("created_at", -1))
    for k in keys:
        k["_id"] = str(k["_id"])
        k.pop("key_hash", None)
    return keys


def verify_api_key(raw_key):
    from utils.database import db
    if not raw_key:
        return None
    doc = db.api_keys.find_one({"key_hash": _hash_key(raw_key), "revoked": False})
    if doc:
        db.api_keys.update_one(
            {"key_id": doc["key_id"]},
            {"$set": {"last_used": datetime.now()}},
        )
    return doc


def api_key_required(f):
    """Require `X-API-Key` header OR an authenticated session.

    Session fallback keeps the website's own AJAX calls working.
    """
    @wraps(f)
    def wrapper(*args, **kwargs):
        raw_key = request.headers.get("X-API-Key")
        if raw_key:
            doc = verify_api_key(raw_key)
            if doc:
                request.api_key = doc
                return f(*args, **kwargs)
            return jsonify({"error": "Invalid or revoked API key"}), 401

        if session.get("user_id"):
            return f(*args, **kwargs)

        return jsonify({"error": "API key required (X-API-Key header)"}), 401
    return wrapper