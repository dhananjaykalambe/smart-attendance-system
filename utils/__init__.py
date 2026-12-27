# utils/__init__.py
# Utility modules for Smart Attendance System

from .database import db, init_db, get_db
from .auth import login_required, faculty_required, student_required, admin_required
from .helpers import (
    get_settings,
    get_college_header,
    get_sidebar_links,
    get_dashboard_stats,
    generate_secure_qr_hash,
    verify_qr_hash,
    get_client_ip,
    is_session_active,
    check_low_attendance,
    log_activity,
)
from .pdf_export import (
    export_attendance_report,
    export_student_report,
    export_all_students_report,
    export_subject_report,
    export_overall_report,
    export_all_attendance_report,
    export_faculty_report,
    export_students_directory,
)