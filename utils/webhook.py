# utils/webhook.py
# ====================================================================
# SDG 17 — SIGNED WEBHOOKS
# Payload signed with HMAC-SHA256 using configured webhook_secret.
# Header: X-Webhook-Signature
# ====================================================================

import hmac
import hashlib
import json
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


def sign_payload(payload, secret):
    if not secret:
        return ""
    data = json.dumps(payload, sort_keys=True, default=str).encode()
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


def fire_webhook(event, payload, settings=None):
    """Fire a signed webhook. Never raises."""
    try:
        from utils.helpers import get_settings
        if settings is None:
            settings = get_settings()
        if not settings.get("webhook_enabled") or not settings.get("webhook_url"):
            return False

        import requests
        body = {
            "event": event,
            "timestamp": datetime.now().isoformat(),
            "data": payload,
        }
        secret = settings.get("webhook_secret", "")
        signature = sign_payload(body, secret) if secret else ""

        headers = {"Content-Type": "application/json"}
        if signature:
            headers["X-Webhook-Signature"] = signature

        requests.post(settings["webhook_url"], json=body, headers=headers, timeout=5)
        logger.info("Webhook fired: %s", event)
        return True
    except Exception as e:
        logger.warning("Webhook failed: %s", e)
        return False


def check_low_attendance_and_fire(student_id):
    """If student's overall attendance < threshold → fire low_attendance webhook."""
    try:
        from utils.helpers import get_settings
        from utils.risk import predict_student_risk

        settings = get_settings()
        if not settings.get("webhook_enabled"):
            return
        threshold = float(settings.get("webhook_low_attendance_threshold", 75))
        risk = predict_student_risk(student_id)
        if not risk:
            return
        pct = risk.get("overall_percentage", 100)
        if pct < threshold:
            fire_webhook("low_attendance", {
                "student_id": student_id,
                "student_name": risk.get("student_name", ""),
                "percentage": pct,
                "threshold": threshold,
                "risk_level": risk.get("risk_level"),
            }, settings=settings)
    except Exception as e:
        logger.warning("low_attendance webhook check failed: %s", e)