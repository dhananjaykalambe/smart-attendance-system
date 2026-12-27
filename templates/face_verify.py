# utils/face_verify.py
# ====================================================================
# Face Verification — supports LIVE (3 frames) + UPLOAD (1 photo)
# ====================================================================

import logging
import numpy as np
from datetime import datetime

logger = logging.getLogger(__name__)

FACE_AVAILABLE = False
FACE_IMPORT_ERROR = None

try:
    import face_recognition  # type: ignore
    FACE_AVAILABLE = True
    logger.info("face_recognition loaded")
except Exception as e:
    FACE_IMPORT_ERROR = str(e)
    logger.warning(f"face_recognition NOT installed: {e}")

INSTALL_HINT = "pip install face-recognition opencv-python-headless"


def _not_installed_message():
    return (
        f"Face recognition library is not installed on the server. "
        f"Install with: {INSTALL_HINT}. After install, restart the app."
    )


# ====================================================================
# LIVENESS (3-frame check)
# ====================================================================
def _box_size(box):
    top, right, bottom, left = box
    return (right - left, bottom - top)


def _boxes_similar(b1, b2, tolerance=0.35):
    w1, h1 = _box_size(b1)
    w2, h2 = _box_size(b2)
    if w1 == 0 or h1 == 0:
        return False
    if min(w1, w2) / max(w1, w2) < (1 - tolerance):
        return False
    c1x, c1y = (b1[1] + b1[3]) / 2, (b1[0] + b1[2]) / 2
    c2x, c2y = (b2[1] + b2[3]) / 2, (b2[0] + b2[2]) / 2
    if abs(c1x - c2x) > (w1 * 0.5) or abs(c1y - c2y) > (h1 * 0.5):
        return False
    return True


def _liveness_from_frames(images):
    """Check 3 live frames to reject static photos."""
    encodings, boxes, arrs = [], [], []
    for i, img_bytes in enumerate(images):
        arr = _bytes_to_rgb_array(img_bytes)
        if arr is None:
            return False, f"Frame {i+1} could not be decoded."
        arrs.append(arr)

        locs = face_recognition.face_locations(arr)
        if not locs:
            return False, f"No face detected in frame {i+1}. Please face the camera."
        if len(locs) > 1:
            return False, f"Multiple faces in frame {i+1}. Only one person please."

        encs = face_recognition.face_encodings(arr, locs)
        if not encs:
            return False, f"Could not encode face in frame {i+1}."

        encodings.append(encs[0])
        boxes.append(locs[0])

    for i in range(1, 3):
        if not _boxes_similar(boxes[0], boxes[i]):
            return False, "Face position moved too much. Please hold still."

    try:
        import cv2
        s1 = cv2.resize(arrs[0], (160, 120))
        s2 = cv2.resize(arrs[1], (160, 120))
        s3 = cv2.resize(arrs[2], (160, 120))
        diff12 = float(np.mean(np.abs(s1.astype(int) - s2.astype(int))))
        diff23 = float(np.mean(np.abs(s2.astype(int) - s3.astype(int))))
        avg_diff = (diff12 + diff23) / 2
        if avg_diff < 1.5:
            return False, "This looks like a static photo. Please use a live camera."
        if avg_diff > 45:
            return False, "Camera moved too much. Please hold steady."
    except Exception:
        pass

    try:
        d12 = float(face_recognition.face_distance([encodings[0]], encodings[1])[0])
        d23 = float(face_recognition.face_distance([encodings[1]], encodings[2])[0])
        if d12 > 0.6 or d23 > 0.6:
            return False, "Face changed between frames. Please hold still and retry."
    except Exception:
        pass

    return True, "Live face detected."


# ====================================================================
# ENROLLMENT
# ====================================================================
def enroll_face(user_id, image_bytes):
    """Enroll using 1 uploaded photo."""
    if not FACE_AVAILABLE:
        return False, _not_installed_message()
    try:
        from utils.database import db
        arr = _bytes_to_rgb_array(image_bytes)
        if arr is None:
            return False, "Could not decode the image file."
        encodings = face_recognition.face_encodings(arr)
        if not encodings:
            return False, "No face detected. Try a clearer, front-facing photo."
        db.face_embeddings.update_one(
            {"student_id": user_id},
            {"$set": {
                "student_id": user_id,
                "embedding": encodings[0].tolist(),
                "enrolled_at": datetime.now(),
                "enrollment_type": "upload",
            }},
            upsert=True,
        )
        return True, "Face enrolled successfully (photo)."
    except Exception as e:
        logger.error(f"enroll_face error: {e}")
        return False, f"Enrollment failed: {e}"


def enroll_face_live(user_id, frames):
    """Enroll using 3 live camera frames."""
    if not FACE_AVAILABLE:
        return False, _not_installed_message()
    if not frames or len(frames) < 3:
        return False, "3 live frames required."

    ok, reason = _liveness_from_frames(frames)
    if not ok:
        return False, reason

    try:
        from utils.database import db
        encodings = []
        for img_bytes in frames:
            arr = _bytes_to_rgb_array(img_bytes)
            if arr is None:
                return False, "Frame could not be decoded."
            encs = face_recognition.face_encodings(arr)
            if not encs:
                return False, "Face lost during capture."
            encodings.append(encs[0])

        avg_encoding = np.mean(encodings, axis=0).tolist()
        db.face_embeddings.update_one(
            {"student_id": user_id},
            {"$set": {
                "student_id": user_id,
                "embedding": avg_encoding,
                "enrolled_at": datetime.now(),
                "enrollment_type": "live",
            }},
            upsert=True,
        )
        return True, "Live face enrolled successfully."
    except Exception as e:
        logger.error(f"enroll_face_live error: {e}")
        return False, f"Enrollment failed: {e}"


# ====================================================================
# VERIFICATION
# ====================================================================
def verify_face(user_id, image_bytes):
    from utils.helpers import get_settings
    settings = get_settings()
    if not settings.get("enable_face_verification", False):
        return True, "Face verification disabled", None
    if not FACE_AVAILABLE:
        return True, "Face library unavailable — skipped", None

    try:
        from utils.database import db
        doc = db.face_embeddings.find_one({"student_id": user_id})
        if not doc or not doc.get("embedding"):
            return True, "No enrolled face — skipping", None

        arr = _bytes_to_rgb_array(image_bytes)
        if arr is None:
            return False, "Could not decode image.", None

        encs = face_recognition.face_encodings(arr)
        if not encs:
            return False, "No face detected. Please retake.", None

        stored = np.array(doc["embedding"])
        distance = float(face_recognition.face_distance([stored], encs[0])[0])
        tolerance = float(settings.get("face_match_tolerance", 0.55))

        if distance <= tolerance:
            return True, f"Face matched (distance={distance:.2f}).", distance
        return False, f"Face did not match (distance={distance:.2f}).", distance
    except Exception as e:
        logger.error(f"verify_face error: {e}")
        return False, f"Face verification failed: {e}", None


def verify_face_live(user_id, frames):
    from utils.helpers import get_settings
    if not FACE_AVAILABLE:
        return False, _not_installed_message(), None
    settings = get_settings()
    tolerance = float(settings.get("face_match_tolerance", 0.55))

    try:
        from utils.database import db
        doc = db.face_embeddings.find_one({"student_id": user_id})
        if not doc or not doc.get("embedding"):
            return False, "No face enrolled. Contact admin.", None
        if not frames or len(frames) < 3:
            return False, "Live capture required (3 frames).", None

        ok, reason = _liveness_from_frames(frames)
        if not ok:
            return False, reason, None

        stored = np.array(doc["embedding"])
        distances = []
        for img_bytes in frames:
            arr = _bytes_to_rgb_array(img_bytes)
            if arr is None:
                return False, "Frame could not be decoded.", None
            encs = face_recognition.face_encodings(arr)
            if not encs:
                return False, "Face lost during capture.", None
            distances.append(float(face_recognition.face_distance([stored], encs[0])[0]))

        avg_distance = float(np.mean(distances))
        if avg_distance <= tolerance:
            return True, f"Face matched (distance={avg_distance:.2f}).", avg_distance
        return False, f"Face did not match (distance={avg_distance:.2f}).", avg_distance
    except Exception as e:
        logger.error(f"verify_face_live error: {e}")
        return False, f"Face verification failed: {e}", None


# ====================================================================
# HELPERS
# ====================================================================
def _bytes_to_rgb_array(image_bytes):
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        img.thumbnail((800, 800))
        return np.array(img)
    except Exception as e:
        logger.warning(f"image decode error: {e}")
        return None


def has_enrolled(user_id):
    try:
        from utils.database import db
        return db.face_embeddings.find_one({"student_id": user_id}) is not None
    except Exception:
        return False


def delete_enrollment(user_id):
    try:
        from utils.database import db
        db.face_embeddings.delete_one({"student_id": user_id})
        return True
    except Exception:
        return False