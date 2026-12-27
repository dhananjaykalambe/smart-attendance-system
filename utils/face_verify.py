# utils/face_verify.py
# ====================================================================
# SDG 9 + 16 — AI FACE VERIFICATION (Anti-Proxy Attendance)
# Optional module — degrades gracefully if face_recognition /
# dlib are not installed.
# ====================================================================

import logging
import numpy as np
from datetime import datetime

logger = logging.getLogger(__name__)

# ---- Optional dependency detection ----
FACE_AVAILABLE = False
try:
    import face_recognition  # type: ignore
    FACE_AVAILABLE = True
except Exception as e:
    logger.info(f"face_recognition not installed — face verification disabled ({e})")


# ====================================================================
# Enrollment: store a face embedding for a student
# ====================================================================
def enroll_face(student_id, image_bytes):
    """Extract a face embedding from image_bytes and store it.

    Returns:
        (ok: bool, message: str)
    """
    if not FACE_AVAILABLE:
        return False, "Face recognition library not installed on server."

    try:
        from utils.database import db

        arr = _bytes_to_rgb_array(image_bytes)
        if arr is None:
            return False, "Could not decode image."

        encodings = face_recognition.face_encodings(arr)
        if not encodings:
            return False, "No face detected in the image. Please try a clearer photo."

        embedding = encodings[0].tolist()

        db.face_embeddings.update_one(
            {"student_id": student_id},
            {
                "$set": {
                    "student_id": student_id,
                    "embedding": embedding,
                    "enrolled_at": datetime.now(),
                }
            },
            upsert=True,
        )
        return True, "Face enrolled successfully."
    except Exception as e:
        logger.error(f"enroll_face error: {e}")
        return False, f"Enrollment failed: {e}"


# ====================================================================
# Verification: compare a live selfie to the stored embedding
# ====================================================================
def verify_face(student_id, image_bytes):
    """Compare selfie against the enrolled embedding.

    Returns:
        (ok: bool, message: str, distance: float|None)

    Behaviour:
      - If verification is disabled in settings → ok=True (skipped).
      - If library missing → ok=True (skipped, so app still runs).
      - If student never enrolled → ok=True (skipped; admin must enroll first).
      - If enrolled → compares using configured tolerance.
    """
    from utils.helpers import get_settings

    settings = get_settings()
    if not settings.get("enable_face_verification", False):
        return True, "Face verification disabled", None

    if not FACE_AVAILABLE:
        return True, "Face library unavailable — skipped", None

    try:
        from utils.database import db

        doc = db.face_embeddings.find_one({"student_id": student_id})
        if not doc or not doc.get("embedding"):
            return True, "No enrolled face — skipping verification", None

        arr = _bytes_to_rgb_array(image_bytes)
        if arr is None:
            return False, "Could not decode selfie.", None

        encodings = face_recognition.face_encodings(arr)
        if not encodings:
            return False, "No face detected in selfie. Please retake.", None

        stored = np.array(doc["embedding"])
        live = encodings[0]

        # face_recognition exposes face_distance for cosine-like distance
        distance = float(face_recognition.face_distance([stored], live)[0])
        tolerance = float(settings.get("face_match_tolerance", 0.55))

        if distance <= tolerance:
            return True, f"Face matched (distance={distance:.2f}).", distance
        return (
            False,
            f"Face did not match (distance={distance:.2f} > {tolerance}).",
            distance,
        )
    except Exception as e:
        logger.error(f"verify_face error: {e}")
        return False, f"Face verification failed: {e}", None


# ====================================================================
# Helpers
# ====================================================================
def _bytes_to_rgb_array(image_bytes):
    """Convert raw image bytes to an RGB numpy array."""
    try:
        import io
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        # Downscale for speed (face_recognition likes ≤ 1024 on long edge)
        img.thumbnail((800, 800))
        return np.array(img)
    except Exception as e:
        logger.warning(f"image decode error: {e}")
        return None


def has_enrolled(student_id):
    """True if the student has a stored face embedding."""
    try:
        from utils.database import db
        return db.face_embeddings.find_one({"student_id": student_id}) is not None
    except Exception:
        return False


def delete_enrollment(student_id):
    """Remove a student's face embedding."""
    try:
        from utils.database import db
        db.face_embeddings.delete_one({"student_id": student_id})
        return True
    except Exception:
        return False# ====================================================================
# LIVE (3-frame) EXTENSIONS — appended
# ====================================================================
try:
    FACE_IMPORT_ERROR
except NameError:
    FACE_IMPORT_ERROR = None


def _not_installed_message():
    return ("Face recognition library is not installed on the server. "
            "Install with: pip install face-recognition opencv-python-headless. "
            "After install, restart the app.")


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
    c1x, c1y = (b1[1] + b1[3]) / 2.0, (b1[0] + b1[2]) / 2.0
    c2x, c2y = (b2[1] + b2[3]) / 2.0, (b2[0] + b2[2]) / 2.0
    if abs(c1x - c2x) > (w1 * 0.5) or abs(c1y - c2y) > (h1 * 0.5):
        return False
    return True


def _liveness_from_frames(images):
    encodings, boxes, arrs = [], [], []
    for i, img_bytes in enumerate(images):
        arr = _bytes_to_rgb_array(img_bytes)
        if arr is None:
            return False, "Frame %d could not be decoded." % (i + 1)
        arrs.append(arr)

        locs = face_recognition.face_locations(arr)
        if not locs:
            return False, "No face detected in frame %d. Please face the camera." % (i + 1)
        if len(locs) > 1:
            return False, "Multiple faces in frame %d. Only one person please." % (i + 1)

        encs = face_recognition.face_encodings(arr, locs)
        if not encs:
            return False, "Could not encode face in frame %d." % (i + 1)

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
        avg_diff = (diff12 + diff23) / 2.0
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


def enroll_face_live(user_id, frames):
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
        logger.error("enroll_face_live error: %s" % e)
        return False, "Enrollment failed: %s" % e


def verify_face_live(user_id, frames):
    if not FACE_AVAILABLE:
        return False, _not_installed_message(), None

    try:
        from utils.helpers import get_settings
        settings = get_settings()
        tolerance = float(settings.get("face_match_tolerance", 0.55))
    except Exception:
        tolerance = 0.55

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
            return True, "Face matched (distance=%.2f)." % avg_distance, avg_distance
        return False, "Face did not match (distance=%.2f)." % avg_distance, avg_distance
    except Exception as e:
        logger.error("verify_face_live error: %s" % e)
        return False, "Face verification failed: %s" % e, None
