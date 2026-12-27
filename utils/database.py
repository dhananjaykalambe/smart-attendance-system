# utils/database.py
# ====================================================================
# DATABASE UTILITIES — Production Hardened
# ====================================================================

from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError
from datetime import datetime
import logging

logger = logging.getLogger(__name__)


class Database:
    """MongoDB database wrapper."""

    def __init__(self):
        self.client = None
        self.db = None
        self.collections = {}
        self.connected = False

    def connect(self, uri, db_name):
        try:
            self.client = MongoClient(uri, serverSelectionTimeoutMS=5000)
            self.client.admin.command("ping")
            self.db = self.client[db_name]

            self.collections = {
                "students": self.db["students"],
                "faculty": self.db["faculty"],
                "admins": self.db["admins"],
                "sessions": self.db["sessions"],
                "attendance": self.db["attendance"],
                "notices": self.db["notices"],
                "settings": self.db["settings"],
                "logs": self.db["logs"],
                "leave_requests": self.db["leave_requests"],
                "anonymous_reports": self.db["anonymous_reports"],
                "wellness_checkins": self.db["wellness_checkins"],
                "audit_chain": self.db["audit_chain"],
                "webhook_configs": self.db["webhook_configs"],
                "face_embeddings": self.db["face_embeddings"],
            }

            self.connected = True
            logger.info(f"Connected to MongoDB: {db_name}")
            return True

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            logger.error(f"MongoDB connection failed: {e}")
            self.connected = False
            return False

    def __getattr__(self, name):
        if name in self.collections:
            return self.collections[name]
        raise AttributeError(f"'Database' object has no attribute '{name}'")


db = Database()


def get_db():
    return db


def init_db(app):
    """Initialize database with defaults + indexes. Returns True on success."""
    from config import MONGO_URI, DB_NAME, DEFAULT_SETTINGS

    if not db.connect(MONGO_URI, DB_NAME):
        logger.error("Database connection failed.")
        return False

    # ---- Settings ----
    if db.settings.count_documents({}) == 0:
        db.settings.insert_one(dict(DEFAULT_SETTINGS))
        logger.info("Settings initialized")

    # ---- Admin ----
    if db.admins.count_documents({}) == 0:
        db.admins.insert_one({
            "admin_id": "ADMIN001",
            "name": "System Administrator",
            "email": "admin@pbcoe.edu",
            "password": "admin123",
            "role": "super_admin",
            "created_at": datetime.now(),
        })
        logger.info("Admin created: ADMIN001 / admin123")

    # ---- Faculty ----
    if db.faculty.count_documents({}) == 0:
        db.faculty.insert_many([
            {"faculty_id": "FAC001", "name": "Prof. Rahul Khadse",
             "email": "khadse@pbcoe.edu", "department": "CSE",
             "password": "faculty123", "created_at": datetime.now()},
            {"faculty_id": "FAC002", "name": "Prof. Swati Tikle",
             "email": "tikle@pbcoe.edu", "department": "CSE",
             "password": "faculty123", "created_at": datetime.now()},
            {"faculty_id": "FAC003", "name": "Prof. Priyanka Katore",
             "email": "katore@pbcoe.edu", "department": "CSE",
             "password": "faculty123", "created_at": datetime.now()},
        ])
        logger.info("Faculty seeded")

    # ---- Students ----
    if db.students.count_documents({}) == 0:
        db.students.insert_many([
            {"roll_no": "CS001", "name": "Alice Johnson", "branch": "CSE",
             "year": 3, "semester": 6, "email": "alice@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "CS002", "name": "Bob Williams", "branch": "CSE",
             "year": 3, "semester": 6, "email": "bob@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "CS003", "name": "Charlie Brown", "branch": "CSE",
             "year": 3, "semester": 6, "email": "charlie@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "CS004", "name": "Diana Prince", "branch": "CSE",
             "year": 3, "semester": 6, "email": "diana@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "CS005", "name": "Evan Parker", "branch": "CSE",
             "year": 3, "semester": 6, "email": "evan@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "ME001", "name": "John Mechanical", "branch": "ME",
             "year": 3, "semester": 6, "email": "john@pbcoe.edu",
             "created_at": datetime.now()},
            {"roll_no": "CE001", "name": "Sarah Civil", "branch": "CE",
             "year": 3, "semester": 6, "email": "sarah@pbcoe.edu",
             "created_at": datetime.now()},
        ])
        logger.info("Students seeded")

    # ---- Notice ----
    if db.notices.count_documents({}) == 0:
        db.notices.insert_one({
            "title": "Welcome to Smart Attendance System",
            "content": "All students are requested to mark their attendance using the QR code system.",
            "author": "Admin",
            "created_at": datetime.now(),
            "is_active": True,
            "priority": "high",
        })
        logger.info("Sample notice created")

    create_indexes(db)
    logger.info("Database initialization complete")
    return True


def create_indexes(db):
    """Create indexes — including CRITICAL unique attendance index."""
    try:
        db.students.create_index("roll_no", unique=True)
        db.students.create_index("branch")
        db.faculty.create_index("faculty_id", unique=True)
        db.sessions.create_index("session_id", unique=True)
        db.sessions.create_index([("end_time", 1)])
        db.sessions.create_index([("is_active", 1)])
        db.sessions.create_index("subject")

        # CRITICAL: unique index prevents duplicate attendance
        db.attendance.create_index(
            [("student_id", 1), ("session_id", 1)],
            unique=True,
            name="uniq_student_session",
        )
        db.attendance.create_index("subject")
        db.attendance.create_index("time")

        db.logs.create_index("timestamp")
        db.logs.create_index("user_id")

        db.notices.create_index("created_at")

        # New collections — helpful indexes
        db.leave_requests.create_index("student_id")
        db.leave_requests.create_index("status")
        db.wellness_checkins.create_index("student_id")
        db.wellness_checkins.create_index("timestamp")
        db.face_embeddings.create_index("student_id", unique=True)
        db.audit_chain.create_index("timestamp")
        db.audit_chain.create_index("seq", unique=True)

        logger.info("Indexes ensured")
    except Exception as e:
        logger.error(f"Index creation error: {e}")