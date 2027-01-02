# app.py
# ====================================================================
# SMART ATTENDANCE SYSTEM — v4.7
# Changes vs v4.6:
#   B1/B2: /mark no longer requires selfie; accuracy passed to geofence;
#          /mark/offline added (SDG 10)
#   A1:    homepage SDG block removed (index.html)
#   A3:    Green IT page reframed as Green Panel (green_panel.html)
#   A4:    Gender-Safe renamed SafeVoice (base.html + gender_safe.html)
#   A5:    wellbeing student mood check-in removed (wellbeing.html)
#   C8:    date filters on PDF exports
#   D9:    /certificate/<roll_no>, /verify_cert/<cert_id>
#   D10:   Green Panel shows paper/carbon (utils/green.get_green_metrics)
#   D11:   multi-zone geofence settings + /admin/emergency_rollcall
#   D12:   /api/v1/* requires X-API-Key; low-attendance signed webhook
#   D13:   /mark/offline validated via utils/offline.validate_offline_scan
# ====================================================================

from flask import (Flask, render_template, request, session, redirect,
                   url_for, jsonify, send_file, flash, g, Response,
                   stream_with_context, abort)
from config import (SECRET_KEY, SESSION_COOKIE_SECURE, SESSION_COOKIE_HTTPONLY,
                    SESSION_COOKIE_SAMESITE, THEME, APP_VERSION)
from datetime import datetime, timedelta
import uuid
import os
import time
import json
import logging
from dateutil import parser
from urllib.parse import urlparse, parse_qs

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config['SESSION_COOKIE_SECURE'] = SESSION_COOKIE_SECURE
app.config['SESSION_COOKIE_HTTPONLY'] = SESSION_COOKIE_HTTPONLY
app.config['SESSION_COOKIE_SAMESITE'] = SESSION_COOKIE_SAMESITE
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=4)
app.config['WTF_CSRF_ENABLED'] = True
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024

from extensions import csrf, cache, compress
csrf.init_app(app)
cache.init_app(app)
compress.init_app(app)

if not os.path.exists('logs'):
    os.makedirs('logs')
from logging.handlers import RotatingFileHandler
file_handler = RotatingFileHandler(
    'logs/smart_attendance.log', maxBytes=10485760, backupCount=10
)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
))
file_handler.setLevel(logging.INFO)
app.logger.addHandler(file_handler)
app.logger.setLevel(logging.INFO)
app.logger.info('Smart Attendance System v4.7 Startup')

from utils.database import db, init_db, get_db
from utils.auth import (login_required, faculty_required,
                         student_required, admin_required)
from utils.helpers import (
    get_settings, get_college_header, get_sidebar_links, get_dashboard_stats,
    generate_secure_qr_hash, verify_qr_hash, get_client_ip, is_session_active,
    check_low_attendance, log_activity,
)
from utils.pdf_export import (
    export_attendance_report, export_student_report, export_all_students_report,
    export_subject_report, export_overall_report, export_all_attendance_report,
    export_faculty_report, export_students_directory, export_certificate_pdf,
)
from utils.risk import predict_student_risk, get_class_risk_summary, get_risk_counts
from utils.geofence import validate_location
from utils.wellbeing import (
    create_leave_request, approve_leave, reject_leave, get_leave_requests,
    detect_burnout, submit_wellness_checkin, get_wellness_summary,
    get_recent_checkins, MOODS,
)
from utils.gender_safe import (
    submit_anonymous_report, list_reports, update_report_status,
    get_parity_dashboard, CATEGORIES,
)
from utils.green import (
    get_green_metrics, cleanup_old_qr_files, track_request, reset_metrics,
)
from utils.audit_chain import (
    append_audit_entry, verify_chain, get_chain_stats, get_recent_entries,
)
from utils.api_keys import (
    api_key_required, generate_api_key, revoke_api_key, list_api_keys,
)
from utils.webhook import fire_webhook, check_low_attendance_and_fire
from utils.offline import validate_offline_scan

ALL_SUBJECTS = ["CNS", "RM", "M.Com", "OE-2", "SFT", "SEM"]
COMMON_SUBJECTS = ["SEM", "OE-2"]


def _face_library_available():
    try:
        from utils.face_verify import FACE_AVAILABLE
        return FACE_AVAILABLE
    except Exception:
        return False


def _should_require_face_login(settings):
    if not _face_library_available():
        return False
    return bool(settings.get('require_face_login', False))


def _safe_delete_face(user_id):
    try:
        from utils.face_verify import delete_enrollment
        delete_enrollment(user_id)
    except Exception as e:
        app.logger.warning(f"face cleanup failed for {user_id}: {e}")


if not init_db(app):
    app.logger.error("FATAL: Database init failed")


@app.context_processor
def inject_csrf():
    try:
        from flask_wtf.csrf import generate_csrf
        return {'csrf_token': generate_csrf}
    except Exception:
        return {'csrf_token': lambda: ''}


@app.errorhandler(400)
def handle_400(e):
    if request.path.startswith(('/admin/', '/faculty/')) and request.method == 'POST':
        return jsonify({'ok': False, 'error': f'Bad request: {e}'}), 400
    return render_template('message.html', title='Bad Request', message=str(e), type='error'), 400


@app.errorhandler(404)
def handle_404(e):
    if request.path.startswith(('/admin/', '/faculty/')) and request.method == 'POST':
        return jsonify({'ok': False, 'error': 'Endpoint not found'}), 404
    return render_template('message.html', title='Not Found', message='Page not found.', type='error'), 404


@app.errorhandler(500)
def handle_500(e):
    app.logger.error(f"500 on {request.path}: {e}")
    if request.path.startswith(('/admin/', '/faculty/')) and request.method == 'POST':
        return jsonify({'ok': False, 'error': 'Internal server error'}), 500
    return render_template('message.html', title='Server Error', message='Something went wrong.', type='error'), 500


def get_session_attendance(session_id, recent_limit=None):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        return None
    total_students = db.students.count_documents({})
    present_count = db.attendance.count_documents({"session_id": session_id})
    query = db.attendance.find({"session_id": session_id}).sort("time", -1)
    if recent_limit:
        query = query.limit(recent_limit)
    recent_attendees = list(query)
    attendees_list = []
    for record in recent_attendees:
        student = db.students.find_one({"roll_no": record['student_id']})
        if student:
            if record.get('time'):
                if isinstance(record['time'], str):
                    utc_time = parser.parse(record['time'])
                else:
                    utc_time = record['time']
                local_time = utc_time + timedelta(hours=5, minutes=30)
                time_str = local_time.strftime('%H:%M:%S')
            else:
                time_str = 'N/A'
            attendees_list.append({
                'roll_no': student['roll_no'],
                'name': student['name'],
                'branch': student['branch'],
                'time': time_str,
            })
    return {
        'session_id': session_id,
        'subject': session_data.get('subject', 'Unknown'),
        'total_students': total_students,
        'present_count': present_count,
        'absent_count': total_students - present_count,
        'percentage': round((present_count / total_students) * 100, 2) if total_students > 0 else 0,
        'recent_attendees': attendees_list,
        'is_active': session_data.get('is_active', False),
        'end_time': session_data.get('end_time').isoformat() if session_data.get('end_time') else None,
    }


@app.before_request
def before_request():
    g.start_time = time.time()
    track_request()
    settings = get_settings()
    if settings.get('maintenance_mode'):
        allowed = (
            request.path.startswith('/admin') or
            request.path.startswith('/static') or
            request.path == '/login' or
            request.path.startswith('/set_language')
        )
        if not allowed:
            return render_template('maintenance.html'), 503
    if 'user_id' in session:
        session.permanent = True


@app.after_request
def after_request(response):
    if hasattr(g, 'start_time'):
        elapsed = time.time() - g.start_time
        app.logger.info(f"{request.method} {request.path} - {elapsed:.3f}s")
    return response


@app.context_processor
def inject_theme():
    return {
        'theme': THEME,
        'app_version': APP_VERSION,
        'current_year': datetime.now().year,
    }


@app.route('/set_language/<lang>')
def set_language(lang):
    if lang in ('en', 'hi', 'mr'):
        session['language'] = lang
    return redirect(request.referrer or url_for('home'))


@app.route('/')
def home():
    if 'user_id' in session:
        role = session.get('role')
        if role == 'faculty':
            return redirect(url_for('faculty_dashboard'))
        if role == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('student_dashboard'))
    stats = get_dashboard_stats()
    settings = get_settings()
    return render_template("index.html",
                           stats=stats, settings=settings,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header())


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    redirect_to = request.args.get('redirect', '')
    settings = get_settings()
    if request.method == 'POST':
        user_id = request.form['user_id'].strip()
        role = request.form.get('role', 'student')
        password = request.form.get('password', '')
        ip_address = get_client_ip()
        require_face = _should_require_face_login(settings)

        if role == 'admin':
            admin = db.admins.find_one({"admin_id": user_id})
            if not admin:
                error = "Invalid Admin ID"
            elif password != admin['password']:
                error = "Invalid Password"
            else:
                session.clear()
                session['user_id'] = user_id
                session['user_name'] = admin['name']
                session['role'] = 'admin'
                session['email'] = admin.get('email', '')
                session.permanent = True
                log_activity('admin_login', user_id, ip_address, 'Successful login')
                append_audit_entry('admin_login', f"{user_id} logged in", actor=user_id)
                return redirect(redirect_to or url_for('admin_dashboard'))
        elif role == 'faculty':
            if require_face:
                error = "This role requires face login."
            else:
                faculty = db.faculty.find_one({"faculty_id": user_id})
                if not faculty:
                    error = "Invalid Faculty ID"
                elif password != faculty['password']:
                    error = "Invalid Password"
                else:
                    session.clear()
                    session['user_id'] = user_id
                    session['user_name'] = faculty['name']
                    session['role'] = 'faculty'
                    session['department'] = faculty.get('department', '')
                    session['subjects'] = faculty.get('subjects', [])
                    session['email'] = faculty.get('email', '')
                    session.permanent = True
                    log_activity('faculty_login', user_id, ip_address, 'Successful login')
                    append_audit_entry('faculty_login', f"{user_id} logged in", actor=user_id)
                    return redirect(redirect_to or url_for('faculty_dashboard'))
        else:
            if require_face:
                error = "This role requires face login."
            else:
                student = db.students.find_one({"roll_no": user_id})
                if not student:
                    error = "Invalid Roll Number"
                else:
                    session.clear()
                    session['user_id'] = user_id
                    session['user_name'] = student['name']
                    session['role'] = 'student'
                    session['branch'] = student.get('branch', '')
                    session['email'] = student.get('email', '')
                    session.permanent = True
                    log_activity('student_login', user_id, ip_address, 'Successful login')
                    return redirect(redirect_to or url_for('student_dashboard'))

    return render_template("login.html", error=error,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           redirect_to=redirect_to)


@app.route('/login/face', methods=['POST'])
@csrf.exempt
def login_face():
    from utils.face_verify import FACE_AVAILABLE, verify_face, verify_face_live, has_enrolled
    user_id = (request.form.get('user_id') or '').strip().upper()
    role = request.form.get('role', 'student')
    frames = request.files.getlist('frames') or request.files.getlist('selfie')

    if not user_id:
        return jsonify({'ok': False, 'error': 'Please enter your ID'}), 400
    if not frames:
        return jsonify({'ok': False, 'error': 'No live capture received'}), 400
    if not FACE_AVAILABLE:
        return jsonify({'ok': False, 'error': 'Face library not installed'}), 503

    user = None
    if role == 'student':
        user = db.students.find_one({"roll_no": user_id})
    elif role == 'faculty':
        user = db.faculty.find_one({"faculty_id": user_id})
    elif role == 'admin':
        user = db.admins.find_one({"admin_id": user_id})

    if not user:
        return jsonify({'ok': False, 'error': f'{role.title()} ID not found'}), 404
    if not has_enrolled(user_id):
        return jsonify({'ok': False, 'error': 'Face not enrolled. Contact admin.'}), 400

    frame_bytes = [f.read() for f in frames]
    if len(frame_bytes) >= 3:
        ok, msg, distance = verify_face_live(user_id, frame_bytes)
    else:
        ok, msg, distance = verify_face(user_id, frame_bytes[0])

    if not ok:
        log_activity(f'{role}_face_login_failed', user_id, get_client_ip(), msg)
        return jsonify({'ok': False, 'error': msg}), 401

    session.clear()
    session['user_id'] = user_id
    session['user_name'] = user.get('name', '')
    session['role'] = role
    session['email'] = user.get('email', '')
    session.permanent = True
    if role == 'faculty':
        session['department'] = user.get('department', '')
        session['subjects'] = user.get('subjects', [])
    elif role == 'student':
        session['branch'] = user.get('branch', '')

    log_activity(f'{role}_face_login', user_id, get_client_ip(),
                 f'Face verified (distance={distance})')
    append_audit_entry(f'{role}_face_login', f'{user_id} logged in via face', actor=user_id)

    if role == 'faculty':
        redirect_url = url_for('faculty_dashboard')
    elif role == 'admin':
        redirect_url = url_for('admin_dashboard')
    else:
        redirect_url = url_for('student_dashboard')
    return jsonify({'ok': True, 'redirect': redirect_url})


@app.route('/logout')
def logout():
    if 'user_id' in session:
        log_activity('logout', session['user_id'], get_client_ip(),
                     f"Logged out from {session.get('role', 'unknown')} role")
    session.clear()
    flash('You have been logged out successfully.', 'info')
    return redirect(url_for('login'))


# ====================================================================
# STUDENT ROUTES
# ====================================================================
@app.route('/student_dashboard')
@login_required
@student_required
def student_dashboard():
    student_id = session['user_id']
    attendance_records = list(db.attendance.find({"student_id": student_id}))
    all_sessions = list(db.sessions.find({}))

    subject_stats = {}
    total_sessions_by_subject = {}
    for session_item in all_sessions:
        subject = session_item.get("subject")
        if subject:
            total_sessions_by_subject[subject] = total_sessions_by_subject.get(subject, 0) + 1
            if subject not in subject_stats:
                subject_stats[subject] = {"attended": 0, "total": 0, "percentage": 0}
            subject_stats[subject]["total"] = total_sessions_by_subject[subject]

    for record in attendance_records:
        subject = record.get("subject")
        if subject and subject in subject_stats:
            subject_stats[subject]["attended"] = subject_stats[subject].get("attended", 0) + 1

    for subject in subject_stats:
        total = subject_stats[subject]["total"]
        attended = subject_stats[subject]["attended"]
        subject_stats[subject]["percentage"] = round((attended / total) * 100, 2) if total > 0 else 0

    total_attended = len(attendance_records)
    total_sessions = len(all_sessions)
    overall_percentage = round((total_attended / total_sessions) * 100, 2) if total_sessions > 0 else 0

    stats = {
        "subject_stats": subject_stats,
        "total_attended": total_attended,
        "total_sessions": total_sessions,
        "overall_percentage": overall_percentage,
    }
    alerts = check_low_attendance(student_id)
    recent_attendance = list(db.attendance.find(
        {"student_id": student_id}).sort("time", -1).limit(10))
    for record in recent_attendance:
        if record.get('time'):
            if isinstance(record['time'], str):
                utc_time = parser.parse(record['time'])
            else:
                utc_time = record['time']
            local_time = utc_time + timedelta(hours=5, minutes=30)
            record['time_display'] = local_time.strftime('%d %b %Y, %H:%M')
        else:
            record['time_display'] = 'N/A'

    today_sessions = list(db.sessions.find({
        "end_time": {"$gt": datetime.now()},
        "is_active": True,
    }).limit(5))
    risk = predict_student_risk(student_id)

    return render_template("student_dashboard.html",
                           name=session['user_name'],
                           stats=stats, alerts=alerts,
                           recent_attendance=recent_attendance,
                           today_sessions=today_sessions, risk=risk,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/scan')
@login_required
@student_required
def scan():
    return render_template("scan.html",
                           name=session['user_name'],
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# FACULTY ROUTES
# ====================================================================
@app.route('/faculty_dashboard')
@login_required
@faculty_required
def faculty_dashboard():
    total_students = db.students.count_documents({})
    total_sessions = db.sessions.count_documents({})
    total_attendance = db.attendance.count_documents({})
    subject_stats = []
    for subject in ALL_SUBJECTS:
        sessions_count = db.sessions.count_documents({"subject": subject})
        attended_count = db.attendance.count_documents({"subject": subject})
        if sessions_count > 0 and total_students > 0:
            percent = round((attended_count / (sessions_count * total_students)) * 100, 2)
        else:
            percent = 0
        subject_stats.append({
            "subject": subject, "total": sessions_count,
            "attended": attended_count, "percentage": percent,
        })
    recent_sessions = list(db.sessions.find({}).sort("start_time", -1).limit(10))
    return render_template("faculty_dashboard.html",
                           name=session['user_name'],
                           total_students=total_students,
                           total_sessions=total_sessions,
                           total_attendance=total_attendance,
                           subject_stats=subject_stats,
                           recent_sessions=recent_sessions,
                           now=datetime.now(),
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/create_session', methods=['GET', 'POST'])
@login_required
@faculty_required
def create_session():
    import qrcode
    settings = get_settings()
    faculty = db.faculty.find_one({"faculty_id": session['user_id']})
    allowed_subjects = list(faculty.get('subjects', [])) if faculty else []
    for s in COMMON_SUBJECTS:
        if s not in allowed_subjects:
            allowed_subjects.append(s)

    if request.method == 'POST':
        subject = request.form.get('subject')
        duration = int(request.form.get('duration', settings.get("session_duration_minutes", 5)))
        if not subject:
            flash('Please select a subject', 'error')
            return redirect(url_for('create_session'))
        if subject not in allowed_subjects:
            flash(f'You are not assigned to {subject}.', 'error')
            return redirect(url_for('create_session'))

        session_id = str(uuid.uuid4())[:8].upper()
        timestamp = int(datetime.now().timestamp())
        qr_hash = generate_secure_qr_hash(session_id, timestamp)
        qr_folder = os.path.join("static", "qr_codes")
        os.makedirs(qr_folder, exist_ok=True)
        BASE_URL = os.getenv("BASE_URL", request.url_root.rstrip('/'))
        url = f"{BASE_URL}/mark?session_id={session_id}&t={timestamp}&h={qr_hash}"
        qr_filename = f"qr_{session_id}.png"
        qr_path = os.path.join(qr_folder, qr_filename)
        try:
            qrcode.make(url).save(qr_path)
        except Exception as e:
            app.logger.error(f"Failed to generate QR code: {e}")
            flash('Error generating QR code.', 'error')
            return redirect(url_for('create_session'))

        start_time = datetime.now()
        end_time = start_time + timedelta(minutes=duration)
        db.sessions.insert_one({
            "session_id": session_id, "subject": subject,
            "start_time": start_time, "end_time": end_time,
            "duration": duration, "qr_hash": qr_hash,
            "qr_filename": qr_filename, "is_active": True,
            "created_at": datetime.now(),
            "created_by": session['user_id'], "qr_url": url,
        })
        log_activity('session_created', session['user_id'], get_client_ip(),
                     f"Created session for {subject} (ID: {session_id})")
        append_audit_entry('session_created',
                           f"{session['user_id']} -> {session_id} ({subject})",
                           actor=session['user_id'])
        end_time_timestamp = int(end_time.timestamp() * 1000)
        return render_template("session.html",
                               session_id=session_id, subject=subject,
                               qr=qr_filename,
                               end_time_timestamp=end_time_timestamp,
                               duration=duration,
                               sidebar_links=get_sidebar_links(),
                               college_header=get_college_header(),
                               settings=settings)
    return render_template("create_session.html",
                           allowed_subjects=allowed_subjects,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=settings)


@app.route('/add_student', methods=['GET', 'POST'])
@login_required
@faculty_required
def add_student():
    from utils.face_verify import has_enrolled, FACE_AVAILABLE
    message = None
    error = None
    if request.method == 'POST':
        roll = request.form['roll'].strip().upper()
        name = request.form['name'].strip()
        branch = request.form['branch'].strip().upper()
        email = request.form.get('email', '').strip()
        if not roll or not name or not branch:
            error = "Please fill all required fields"
        elif db.students.find_one({"roll_no": roll}):
            error = f"Student {roll} already exists"
        else:
            try:
                db.students.insert_one({
                    "roll_no": roll, "name": name, "branch": branch,
                    "year": 3, "semester": 6, "email": email,
                    "created_at": datetime.now(),
                    "created_by": session['user_id'],
                })
                message = f"Student added successfully! ({roll})"
                log_activity('student_added', session['user_id'], get_client_ip(),
                             f"Added student {roll}")
            except Exception as e:
                error = f"Error adding student: {str(e)}"
    students = list(db.students.find({}).sort("roll_no", 1))
    for s in students:
        s['has_face'] = has_enrolled(s['roll_no'])
    return render_template("add_student.html",
                           students=students, message=message, error=error,
                           face_available=FACE_AVAILABLE,
                           enroll_url_base='/faculty/face_enroll',
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/faculty_bulk_upload', methods=['POST'])
@login_required
@faculty_required
def faculty_bulk_upload():
    if 'file' not in request.files:
        flash('No file selected', 'error')
        return redirect(url_for('add_student'))
    file = request.files['file']
    if file.filename == '' or not file.filename.endswith(('.xlsx', '.xls', '.csv')):
        flash('Please upload Excel or CSV only', 'error')
        return redirect(url_for('add_student'))
    try:
        import pandas as pd
        df = pd.read_csv(file) if file.filename.endswith('.csv') else pd.read_excel(file)
        df.columns = [str(col).strip().lower().replace(' ', '_') for col in df.columns]
        roll_no_col = name_col = branch_col = None
        for col in df.columns:
            if 'roll' in col: roll_no_col = col
            if 'name' in col: name_col = col
            if 'branch' in col or 'dept' in col: branch_col = col
        if not roll_no_col or not name_col or not branch_col:
            flash('Missing required column', 'error')
            return redirect(url_for('add_student'))
        success_count = error_count = 0
        errors = []
        for idx, row in df.iterrows():
            try:
                roll_no = str(row[roll_no_col]).strip().upper()
                name = str(row[name_col]).strip()
                branch = str(row[branch_col]).strip().upper()
                if not roll_no or not name or not branch or roll_no == 'NAN' or name == 'NAN':
                    continue
                bl = branch.lower()
                if 'cse' in bl or 'computer' in bl: branch = 'CSE'
                elif 'it' in bl: branch = 'IT'
                elif 'ece' in bl or 'electronics' in bl: branch = 'ECE'
                elif 'me' in bl or 'mech' in bl: branch = 'ME'
                elif 'ce' in bl or 'civil' in bl: branch = 'CE'
                if db.students.find_one({"roll_no": roll_no}):
                    error_count += 1
                    errors.append(f"Row {idx+2}: Roll {roll_no} exists")
                    continue
                email = ''
                if 'email' in df.columns and pd.notna(row['email']):
                    email = str(row['email']).strip()
                year = 3
                if 'year' in df.columns and pd.notna(row['year']):
                    try:
                        year_val = str(row['year']).strip().lower()
                        year = int(year_val[0]) if 'rd' in year_val else int(float(year_val))
                    except Exception:
                        year = 3
                semester = 6
                if 'semester' in df.columns and pd.notna(row['semester']):
                    try: semester = int(float(row['semester']))
                    except Exception: semester = 6
                db.students.insert_one({
                    "roll_no": roll_no, "name": name, "branch": branch,
                    "year": year, "semester": semester, "email": email,
                    "created_at": datetime.now(),
                    "created_by": session['user_id'],
                })
                success_count += 1
            except Exception as e:
                error_count += 1
                errors.append(f"Row {idx+2}: {str(e)}")
        if success_count > 0:
            flash(f"Successfully added {success_count} students!", 'success')
        if error_count > 0:
            for err in errors[:5]:
                flash(err, 'warning')
    except Exception as e:
        flash(f"Error reading file: {str(e)}", 'error')
    return redirect(url_for('add_student'))


@app.route('/delete_student/<roll_no>')
@login_required
@faculty_required
def delete_student(roll_no):
    db.attendance.delete_many({"student_id": roll_no})
    db.students.delete_one({"roll_no": roll_no})
    _safe_delete_face(roll_no)
    log_activity('student_deleted', session['user_id'], get_client_ip(),
                 f"Deleted student {roll_no}")
    flash(f'Student {roll_no} deleted successfully', 'success')
    return redirect(url_for('add_student'))


# ====================================================================
# FACE ENROLL — FACULTY
# ====================================================================
@app.route('/faculty/face_enroll')
@login_required
@faculty_required
def faculty_face_enroll():
    from utils.face_verify import FACE_AVAILABLE, FACE_IMPORT_ERROR, has_enrolled
    students = list(db.students.find({}).sort("roll_no", 1))
    for s in students:
        s['has_face'] = has_enrolled(s['roll_no'])
    return render_template("face_enroll.html",
                           students=students,
                           face_available=FACE_AVAILABLE,
                           face_import_error=FACE_IMPORT_ERROR,
                           is_faculty_view=True,
                           enroll_url_base='/faculty/face_enroll',
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/faculty/face_enroll/<roll_no>', methods=['POST'])
@csrf.exempt
@login_required
@faculty_required
def faculty_face_enroll_upload(roll_no):
    try:
        from utils.face_verify import enroll_face_live, enroll_face
        frames = request.files.getlist('frames')
        if frames and len(frames) >= 3:
            ok, msg = enroll_face_live(roll_no, [f.read() for f in frames])
            if ok:
                log_activity('student_face_enrolled_by_faculty', session['user_id'],
                             get_client_ip(), f"Live-enrolled face for {roll_no}")
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        photo = request.files.get('photo') or request.files.get('image')
        if photo and photo.filename:
            ok, msg = enroll_face(roll_no, photo.read())
            if ok:
                log_activity('student_face_enrolled_by_faculty', session['user_id'],
                             get_client_ip(), f"Upload-enrolled face for {roll_no}")
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        return jsonify({'ok': False, 'error': 'No frames or photo provided.'}), 400
    except Exception as e:
        app.logger.exception("faculty_face_enroll_upload crashed")
        return jsonify({'ok': False, 'error': f'Internal error: {e}'}), 500


@app.route('/faculty/face_enroll/<roll_no>/delete', methods=['POST'])
@csrf.exempt
@login_required
@faculty_required
def faculty_face_enroll_delete(roll_no):
    try:
        from utils.face_verify import delete_enrollment
        ok = delete_enrollment(roll_no)
        return jsonify({'ok': bool(ok)})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ====================================================================
# MARK ATTENDANCE (B1 + B2: no selfie req; accuracy passed)
# ====================================================================
def _persist_attendance(student_id, session_data, session_id, ip_address,
                        user_agent, geofence_info=None):
    """Insert attendance record + audit + low-attendance webhook."""
    now_utc = datetime.utcnow()
    doc = {
        "student_id": student_id,
        "session_id": session_id,
        "subject": session_data['subject'],
        "time": now_utc,
        "ip_address": ip_address,
        "user_agent": (user_agent or '')[:200],
        "marked_at": now_utc,
    }
    if geofence_info:
        doc["geofence_info"] = geofence_info
    db.attendance.insert_one(doc)
    log_activity('attendance_marked', student_id, ip_address,
                 f"Marked attendance for {session_data['subject']}")
    append_audit_entry('attendance_marked',
                       f"{student_id} -> {session_id}", actor=student_id)
    # D12: fire low-attendance webhook if threshold crossed
    try:
        check_low_attendance_and_fire(student_id)
    except Exception as e:
        app.logger.warning("low-attendance webhook failed: %s", e)


def _wants_json_response():
    """Detect AJAX callers so /mark can return JSON instead of HTML."""
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return True
    accept = request.headers.get('Accept', '')
    return 'application/json' in accept


def _mark_reply(ok, title, message, redirect_url=None,
                error_code=None, marked_at=None, html_type=None):
    """Unified reply for /mark.

    AJAX callers get JSON: {ok, title, message, error_code, marked_at, redirect_url}
    Browser/direct callers still get the existing message.html page.
    """
    payload = {
        'ok': ok,
        'title': title,
        'message': message,
        'error_code': error_code,
        'marked_at': marked_at,
        'redirect_url': redirect_url,
    }
    if _wants_json_response():
        return jsonify(payload)
    html_kind = html_type or ('success' if ok else 'error')
    return render_template(
        "message.html",
        title=title,
        message=message,
        type=html_kind,
        redirect_url=redirect_url,
    )


@app.route('/mark', methods=['GET', 'POST'])
@csrf.exempt
def mark():
    session_id = None
    qr_timestamp = None
    qr_hash = None
    if request.method == 'GET':
        session_id = request.args.get('session_id')
        qr_timestamp = request.args.get('t')
        qr_hash = request.args.get('h')
    else:
        qr_data = request.form.get('qr_data')
        post_session_id = request.form.get('session_id')
        if qr_data:
            if '|' in qr_data:
                session_id = qr_data.split('|')[0]
            else:
                try:
                    parsed = urlparse(qr_data)
                    if parsed.query:
                        params = parse_qs(parsed.query)
                        session_id = params.get('session_id', [None])[0]
                        qr_timestamp = params.get('t', [None])[0]
                        qr_hash = params.get('h', [None])[0]
                    else:
                        session_id = qr_data
                except Exception:
                    session_id = qr_data
        elif post_session_id:
            session_id = post_session_id

    if 'user_id' not in session:
        return _mark_reply(
            False,
            "Login Required",
            "You need to log in before marking attendance. "
            "Please log in and scan the QR again.",
            redirect_url=url_for('login', redirect=request.url),
            error_code='not_logged_in',
        )

    student_id = session['user_id']
    settings = get_settings()

    if not (qr_timestamp and qr_hash):
        return _mark_reply(
            False,
            "Invalid QR Code",
            "QR code is missing security parameters. "
            "Ask your faculty to display a fresh QR and scan again.",
            error_code='invalid_qr',
        )
    try:
        timestamp_int = int(qr_timestamp)
        current_time = int(datetime.now().timestamp())
        qr_expiry = settings.get("qr_expiry_seconds", 60)
        if current_time - timestamp_int > qr_expiry:
            return _mark_reply(
                False,
                "QR Code Expired",
                f"This QR code has expired (valid for {qr_expiry}s only). "
                f"Ask your faculty to show a fresh QR and scan again.",
                error_code='qr_expired',
            )
        if not verify_qr_hash(session_id, qr_timestamp, qr_hash):
            return _mark_reply(
                False,
                "Invalid QR Code",
                "This QR code is not valid for this session. "
                "Ask your faculty to display a fresh QR and scan again.",
                error_code='invalid_qr',
            )
    except ValueError:
        return _mark_reply(
            False,
            "Error",
            "QR code format is not valid. Ask your faculty to show a fresh QR.",
            error_code='invalid_qr',
        )

    if not session_id:
        return _mark_reply(
            False,
            "Invalid Session",
            "Session ID is missing from the QR code.",
            error_code='session_not_found',
        )

    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        return _mark_reply(
            False,
            "Invalid Session",
            f"Session {session_id} does not exist. Ask your faculty to confirm.",
            error_code='session_not_found',
        )

    now = datetime.now()
    end_time = session_data.get('end_time')
    if end_time and now > end_time:
        db.sessions.update_one({"session_id": session_id}, {"$set": {"is_active": False}})
        return _mark_reply(
            False,
            "Session Expired",
            f"Session {session_id} for {session_data.get('subject','')} has already ended.",
            error_code='session_expired',
        )
    if not session_data.get('is_active', True):
        return _mark_reply(
            False,
            "Session Closed",
            "This session has been closed by the faculty.",
            error_code='session_closed',
        )

    existing = db.attendance.find_one({"student_id": student_id, "session_id": session_id})
    if existing:
        existing_time = existing.get('time')
        marked_at_str = None
        if existing_time:
            try:
                if isinstance(existing_time, str):
                    utc_time = parser.parse(existing_time)
                else:
                    utc_time = existing_time
                ist_time = utc_time + timedelta(hours=5, minutes=30)
                marked_at_str = ist_time.strftime('%d %b %Y, %I:%M %p IST')
            except Exception:
                marked_at_str = str(existing_time)
        return _mark_reply(
            True,
            "Already Marked",
            f"Your attendance for {session_data['subject']} was already recorded"
            + (f" at {marked_at_str}." if marked_at_str else "."),
            error_code='already_marked',
            marked_at=marked_at_str,
            html_type='warning',
        )

    # Geofence with accuracy padding
    geofence_info = None
    if settings.get('enable_geofencing', False):
        try:
            lat_raw = request.form.get('lat') or request.args.get('lat')
            lng_raw = request.form.get('lng') or request.args.get('lng')
            acc_raw = request.form.get('accuracy') or request.args.get('accuracy')
            lat = float(lat_raw) if lat_raw else None
            lng = float(lng_raw) if lng_raw else None
            acc = float(acc_raw) if acc_raw else None
        except Exception:
            lat = lng = acc = None
        allowed, msg, geofence_info = validate_location(lat, lng, accuracy_m=acc,
                                                        session_data=session_data)
        if not allowed:
            return _mark_reply(
                False,
                "Location Not Allowed",
                msg,
                error_code='location_denied',
            )

    _persist_attendance(student_id, session_data, session_id,
                        get_client_ip(), request.headers.get('User-Agent', ''),
                        geofence_info=geofence_info)

    ist_now = datetime.utcnow() + timedelta(hours=5, minutes=30)
    marked_at_str = ist_now.strftime('%d %b %Y, %I:%M %p IST')
    return _mark_reply(
        True,
        "Attendance Marked!",
        f"Your attendance for {session_data['subject']} was recorded at {marked_at_str}.",
        redirect_url="/student_dashboard",
        marked_at=marked_at_str,
    )


@app.route('/mark/offline', methods=['POST'])
@csrf.exempt
@login_required
@student_required
def mark_offline():
    """D13: sync offline-queued scan. JSON body."""
    payload = request.get_json(silent=True) or {}
    student_id = session['user_id']
    ok, msg, session_data = validate_offline_scan(payload, student_id)
    if not ok:
        return jsonify({'ok': False, 'error': msg}), 200
    try:
        _persist_attendance(student_id, session_data, session_data['session_id'],
                            get_client_ip(), request.headers.get('User-Agent', ''),
                            geofence_info=None)
    except Exception as e:
        app.logger.warning("offline insert failed: %s", e)
        return jsonify({'ok': False, 'error': 'Insert failed (possibly duplicate)'}), 200
    return jsonify({'ok': True, 'message': 'Synced'})


# ====================================================================
# ATTENDANCE & REPORTS
# ====================================================================
@app.route('/attendance')
@login_required
def attendance():
    if session.get('role') == 'student':
        records = list(db.attendance.find({"student_id": session['user_id']}).sort("time", -1))
    else:
        records = list(db.attendance.find({}).sort("time", -1))
    enriched = []
    for record in records:
        student = db.students.find_one({"roll_no": record['student_id']})
        if record.get('time'):
            if isinstance(record['time'], str):
                utc_time = parser.parse(record['time'])
            else:
                utc_time = record['time']
            time_str = (utc_time + timedelta(hours=5, minutes=30)).strftime('%Y-%m-%d %H:%M:%S')
        else:
            time_str = 'N/A'
        enriched.append({
            "roll_no": record['student_id'],
            "name": student['name'] if student else 'Unknown',
            "branch": student['branch'] if student else 'Unknown',
            "session_id": record['session_id'],
            "subject": record['subject'],
            "time": time_str,
            "ip_address": record.get('ip_address', 'N/A'),
        })
    return render_template("attendance.html", data=enriched,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/students_report', methods=['GET', 'POST'])
@login_required
@faculty_required
def students_report():
    students_list = list(db.students.find({}))
    all_sessions = list(db.sessions.find({}))
    total_sessions_dict = {}
    for s in all_sessions:
        subject = s['subject']
        total_sessions_dict[subject] = total_sessions_dict.get(subject, 0) + 1
    report_data = []
    for student in students_list:
        student_attendance = []
        total_attended_all = 0
        total_possible_all = 0
        for subject, total in total_sessions_dict.items():
            attendance_count = db.attendance.count_documents({
                "student_id": student['roll_no'], "subject": subject})
            percent = round((attendance_count / total) * 100, 2) if total > 0 else 0
            student_attendance.append({
                "subject": subject, "attended": attendance_count,
                "total": total, "percentage": percent})
            total_attended_all += attendance_count
            total_possible_all += total
        overall = round((total_attended_all / total_possible_all) * 100, 2) if total_possible_all > 0 else 0
        report_data.append({
            "roll_no": student['roll_no'], "name": student['name'],
            "branch": student['branch'], "overall_percentage": overall,
            "subjects": student_attendance,
        })
    total_pct = sum(r['overall_percentage'] for r in report_data)
    avg_percentage = round(total_pct / len(report_data), 1) if report_data else 0
    excellent_count = sum(1 for r in report_data if r['overall_percentage'] >= 85)
    low_count = sum(1 for r in report_data if r['overall_percentage'] < 75)
    return render_template("students_report.html", data=report_data,
                           total_sessions_dict=total_sessions_dict,
                           avg_percentage=avg_percentage,
                           excellent_count=excellent_count,
                           low_count=low_count,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# PDF EXPORT ROUTES (C8: date filters via ?from=YYYY-MM-DD&to=YYYY-MM-DD)
# ====================================================================
def _date_args():
    return request.args.get('from') or None, request.args.get('to') or None


@app.route('/export_report/<session_id>')
@login_required
def export_attendance(session_id):
    if session.get('role') not in ['faculty', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('attendance'))
    df, dt = _date_args()
    return export_attendance_report(session_id, db, date_from=df, date_to=dt)


@app.route('/export_student_pdf/<roll_no>')
@login_required
def export_student(roll_no):
    if session.get('role') == 'student' and session.get('user_id') != roll_no:
        flash('Access denied', 'error')
        return redirect(url_for('student_dashboard'))
    df, dt = _date_args()
    return export_student_report(roll_no, db, date_from=df, date_to=dt)


@app.route('/export_all_students_pdf')
@login_required
def export_all_students():
    if session.get('role') not in ['faculty', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('attendance'))
    df, dt = _date_args()
    return export_all_students_report(db, date_from=df, date_to=dt)


@app.route('/export_subject_pdf/<subject>')
@login_required
def export_subject(subject):
    if session.get('role') not in ['faculty', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('attendance'))
    df, dt = _date_args()
    return export_subject_report(subject, db, date_from=df, date_to=dt)


@app.route('/export_overall_pdf')
@login_required
def export_overall():
    if session.get('role') not in ['faculty', 'admin']:
        flash('Access denied', 'error')
        return redirect(url_for('attendance'))
    df, dt = _date_args()
    return export_overall_report(db, date_from=df, date_to=dt)


@app.route('/export_all_attendance_pdf')
@login_required
def export_all_attendance():
    df, dt = _date_args()
    return export_all_attendance_report(session, db, date_from=df, date_to=dt)


@app.route('/export_faculty_pdf')
@login_required
@admin_required
def export_faculty():
    return export_faculty_report(db)


@app.route('/export_students_pdf')
@login_required
@admin_required
def export_students():
    return export_students_directory(db)


# ====================================================================
# D9: CERTIFICATE + VERIFY
# ====================================================================
@app.route('/certificate/<roll_no>')
@login_required
def certificate(roll_no):
    if session.get('role') == 'student' and session.get('user_id') != roll_no:
        abort(403)
    df, dt = _date_args()
    return export_certificate_pdf(db, roll_no, date_from=df, date_to=dt,
                                  generated_by=session.get('user_name', 'system'))


@app.route('/verify_cert/<cert_id>')
def verify_cert(cert_id):
    cert = db.certificates.find_one({"cert_id": cert_id})
    valid = cert and not cert.get("revoked", False)
    return render_template("verify_cert.html", cert=cert, valid=valid,
                           college_header=get_college_header(),
                           sidebar_links=get_sidebar_links(),
                           settings=get_settings())


# ====================================================================
# ADMIN ROUTES
# ====================================================================
@app.route('/admin_dashboard')
@login_required
@admin_required
def admin_dashboard():
    stats = get_dashboard_stats()
    recent_sessions = list(db.sessions.find({}).sort("start_time", -1).limit(5))
    all_notices = list(db.notices.find({}).sort("created_at", -1))
    recent_logs = list(db.logs.find({}).sort("timestamp", -1).limit(10))
    risk_counts = get_risk_counts()
    green_metrics = get_green_metrics()
    chain_stats = get_chain_stats()
    chain_verify = verify_chain()
    wellbeing_summary = get_wellness_summary(days=30)
    leave_pending = len(get_leave_requests(status="pending"))
    reports_open = len(list_reports(status="open"))
    parity = get_parity_dashboard()
    return render_template("admin_dashboard.html",
                           name=session['user_name'], stats=stats,
                           recent_sessions=recent_sessions, notices=all_notices,
                           recent_logs=recent_logs, now=datetime.now(),
                           risk_counts=risk_counts, green_metrics=green_metrics,
                           chain_stats=chain_stats, chain_verify=chain_verify,
                           wellbeing_summary=wellbeing_summary,
                           leave_pending=leave_pending, reports_open=reports_open,
                           parity=parity,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/manage_faculty')
@login_required
@admin_required
def admin_manage_faculty():
    faculties = list(db.faculty.find({}).sort("faculty_id", 1))
    return render_template("admin_manage_faculty.html",
                           faculties=faculties,
                           all_subjects=ALL_SUBJECTS,
                           common_subjects=COMMON_SUBJECTS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/add_faculty', methods=['POST'])
@login_required
@admin_required
def admin_add_faculty():
    subjects = request.form.getlist('subjects')
    subjects = [s for s in subjects if s in ALL_SUBJECTS and s not in COMMON_SUBJECTS]
    faculty_data = {
        "faculty_id": request.form['faculty_id'].strip().upper(),
        "name": request.form['name'].strip(),
        "email": request.form['email'].strip(),
        "department": request.form['department'].strip(),
        "password": request.form['password'],
        "subjects": subjects,
        "created_at": datetime.now(),
        "created_by": session['user_id'],
    }
    if db.faculty.find_one({"faculty_id": faculty_data['faculty_id']}):
        flash(f"Faculty ID {faculty_data['faculty_id']} already exists", 'error')
        return redirect(url_for('admin_manage_faculty'))
    try:
        db.faculty.insert_one(faculty_data)
        log_activity('faculty_added', session['user_id'], get_client_ip(),
                     f"Added faculty {faculty_data['faculty_id']}")
        flash(f"Faculty {faculty_data['name']} added. Enroll face for face login.", 'success')
    except Exception as e:
        app.logger.warning(f"faculty add failed: {e}")
        flash("Error adding faculty", 'error')
    return redirect(url_for('admin_manage_faculty'))


@app.route('/admin/edit_faculty/<faculty_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_edit_faculty(faculty_id):
    faculty = db.faculty.find_one({"faculty_id": faculty_id})
    if not faculty:
        flash('Faculty not found', 'error')
        return redirect(url_for('admin_manage_faculty'))
    if request.method == 'POST':
        updated = {
            "name": request.form['name'].strip(),
            "email": request.form['email'].strip(),
            "department": request.form['department'].strip(),
        }
        if request.form.get('password'):
            updated["password"] = request.form['password']
        subjects = request.form.getlist('subjects')
        subjects = [s for s in subjects if s in ALL_SUBJECTS and s not in COMMON_SUBJECTS]
        updated["subjects"] = subjects
        db.faculty.update_one({"faculty_id": faculty_id}, {"$set": updated})
        log_activity('faculty_edited', session['user_id'], get_client_ip(),
                     f"Edited faculty {faculty_id}")
        flash('Faculty updated successfully', 'success')
        return redirect(url_for('admin_manage_faculty'))
    from utils.face_verify import has_enrolled, FACE_AVAILABLE
    return render_template("admin_edit_faculty.html",
                           faculty=faculty,
                           faculty_has_face=has_enrolled(faculty_id),
                           face_available=FACE_AVAILABLE,
                           all_subjects=ALL_SUBJECTS,
                           common_subjects=COMMON_SUBJECTS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/delete_faculty/<faculty_id>')
@login_required
@admin_required
def admin_delete_faculty(faculty_id):
    db.faculty.delete_one({"faculty_id": faculty_id})
    _safe_delete_face(faculty_id)
    log_activity('faculty_deleted', session['user_id'], get_client_ip(),
                 f"Deleted faculty {faculty_id}")
    flash('Faculty deleted successfully', 'success')
    return redirect(url_for('admin_manage_faculty'))


@app.route('/admin/faculty_subjects/<faculty_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_faculty_subjects(faculty_id):
    faculty = db.faculty.find_one({"faculty_id": faculty_id})
    if not faculty:
        flash('Faculty not found', 'error')
        return redirect(url_for('admin_system_settings'))
    if request.method == 'POST':
        subjects = request.form.getlist('subjects')
        subjects = [s for s in subjects if s in ALL_SUBJECTS and s not in COMMON_SUBJECTS]
        db.faculty.update_one({"faculty_id": faculty_id}, {"$set": {"subjects": subjects}})
        flash(f"Subjects updated for {faculty['name']}", 'success')
        return redirect(url_for('admin_system_settings'))
    return render_template("faculty_subjects.html", faculty=faculty,
                           all_subjects=ALL_SUBJECTS,
                           common_subjects=COMMON_SUBJECTS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/faculty/<faculty_id>/enroll_face', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_enroll_faculty_face(faculty_id):
    try:
        from utils.face_verify import FACE_AVAILABLE, enroll_face_live, enroll_face
        if not FACE_AVAILABLE:
            return jsonify({'ok': False, 'error': 'Face library not installed'}), 503
        faculty = db.faculty.find_one({"faculty_id": faculty_id})
        if not faculty:
            return jsonify({'ok': False, 'error': 'Faculty not found'}), 404
        frames = request.files.getlist('frames')
        if frames and len(frames) >= 3:
            ok, msg = enroll_face_live(faculty_id, [f.read() for f in frames])
            if ok:
                log_activity('faculty_face_enrolled', session['user_id'],
                             get_client_ip(), f"Enrolled face (live) for {faculty_id}")
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        photo = request.files.get('photo') or request.files.get('image')
        if photo and photo.filename:
            ok, msg = enroll_face(faculty_id, photo.read())
            if ok:
                log_activity('faculty_face_enrolled', session['user_id'],
                             get_client_ip(), f"Enrolled face (upload) for {faculty_id}")
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        return jsonify({'ok': False, 'error': 'No frames or photo provided.'}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Internal error: {e}'}), 500


@app.route('/admin/faculty/<faculty_id>/delete_face', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_delete_faculty_face(faculty_id):
    try:
        from utils.face_verify import delete_enrollment
        return jsonify({'ok': bool(delete_enrollment(faculty_id))})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/admin/faculty/<faculty_id>/face_status', methods=['GET'])
@login_required
@admin_required
def admin_faculty_face_status(faculty_id):
    try:
        from utils.face_verify import has_enrolled, FACE_AVAILABLE
        return jsonify({'face_available': FACE_AVAILABLE, 'has_face': has_enrolled(faculty_id)})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/admin/change_password/enroll_face', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_enroll_own_face():
    try:
        from utils.face_verify import FACE_AVAILABLE, enroll_face_live, enroll_face
        if not FACE_AVAILABLE:
            return jsonify({'ok': False, 'error': 'Face library not installed'}), 503
        frames = request.files.getlist('frames')
        if frames and len(frames) >= 3:
            ok, msg = enroll_face_live(session['user_id'], [f.read() for f in frames])
            if ok:
                log_activity('admin_face_enrolled', session['user_id'],
                             get_client_ip(), 'Admin enrolled own face (live)')
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        photo = request.files.get('photo') or request.files.get('image')
        if photo and photo.filename:
            ok, msg = enroll_face(session['user_id'], photo.read())
            if ok:
                log_activity('admin_face_enrolled', session['user_id'],
                             get_client_ip(), 'Admin enrolled own face (upload)')
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        return jsonify({'ok': False, 'error': 'No frames or photo provided.'}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Internal error: {e}'}), 500


@app.route('/admin/change_password/delete_face', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_delete_own_face():
    try:
        from utils.face_verify import delete_enrollment
        return jsonify({'ok': bool(delete_enrollment(session['user_id']))})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/admin/change_password/face_status', methods=['GET'])
@login_required
@admin_required
def admin_face_status():
    try:
        from utils.face_verify import has_enrolled, FACE_AVAILABLE
        return jsonify({'face_available': FACE_AVAILABLE, 'has_face': has_enrolled(session['user_id'])})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/admin/manage_students')
@login_required
@admin_required
def admin_manage_students():
    from utils.face_verify import has_enrolled, FACE_AVAILABLE
    students_list = list(db.students.find({}).sort("roll_no", 1))
    for s in students_list:
        s['has_face'] = has_enrolled(s['roll_no'])
    branch_counts = {}
    for s in students_list:
        b = (s.get("branch") or "UNKNOWN").upper()
        branch_counts[b] = branch_counts.get(b, 0) + 1
    return render_template("admin_manage_students.html",
                           students=students_list, branch_counts=branch_counts,
                           face_available=FACE_AVAILABLE,
                           enroll_url_base='/admin/face_enroll',
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/add_student', methods=['POST'])
@login_required
@admin_required
def admin_add_student():
    student_data = {
        "roll_no": request.form['roll_no'].strip().upper(),
        "name": request.form['name'].strip(),
        "branch": request.form['branch'].strip().upper(),
        "year": int(request.form.get('year', 3)),
        "semester": int(request.form.get('semester', 6)),
        "email": request.form.get('email', '').strip(),
        "created_at": datetime.now(),
        "created_by": session['user_id'],
    }
    if db.students.find_one({"roll_no": student_data['roll_no']}):
        flash(f"Student {student_data['roll_no']} already exists", 'error')
        return redirect(url_for('admin_manage_students'))
    try:
        db.students.insert_one(student_data)
        flash(f"Student {student_data['name']} added successfully", 'success')
    except Exception as e:
        flash(f"Error: {e}", 'error')
    return redirect(url_for('admin_manage_students'))


@app.route('/admin/edit_student/<roll_no>', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_edit_student(roll_no):
    student = db.students.find_one({"roll_no": roll_no})
    if not student:
        flash('Student not found', 'error')
        return redirect(url_for('admin_manage_students'))
    if request.method == 'POST':
        updated = {
            "name": request.form['name'].strip(),
            "branch": request.form['branch'].strip().upper(),
            "email": request.form.get('email', '').strip(),
            "year": int(request.form.get('year', 3)),
            "semester": int(request.form.get('semester', 6)),
        }
        db.students.update_one({"roll_no": roll_no}, {"$set": updated})
        flash('Student updated successfully', 'success')
        return redirect(url_for('admin_manage_students'))
    return render_template("admin_edit_student.html", student=student,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/delete_student/<roll_no>')
@login_required
@admin_required
def admin_delete_student(roll_no):
    db.attendance.delete_many({"student_id": roll_no})
    db.students.delete_one({"roll_no": roll_no})
    _safe_delete_face(roll_no)
    flash(f'Student {roll_no} deleted successfully', 'success')
    return redirect(url_for('admin_manage_students'))


@app.route('/admin/manage_sessions')
@login_required
@admin_required
def admin_manage_sessions():
    sessions_list = list(db.sessions.find({}).sort("start_time", -1))
    for s in sessions_list:
        s['attendance_count'] = db.attendance.count_documents({"session_id": s['session_id']})
    return render_template("admin_manage_sessions.html",
                           sessions=sessions_list, now=datetime.now(),
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/view_session/<session_id>')
@login_required
@admin_required
def admin_view_session(session_id):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        flash('Session not found', 'error')
        return redirect(url_for('admin_manage_sessions'))
    records = list(db.attendance.find({"session_id": session_id}).sort("time", 1))
    for record in records:
        student = db.students.find_one({"roll_no": record['student_id']})
        record['name'] = student['name'] if student else 'Unknown'
        record['branch'] = student['branch'] if student else 'Unknown'
    return render_template("admin_view_session.html",
                           session=session_data, records=records,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/delete_session/<session_id>')
@login_required
@admin_required
def admin_delete_session(session_id):
    db.attendance.delete_many({"session_id": session_id})
    db.sessions.delete_one({"session_id": session_id})
    flash('Session deleted successfully', 'success')
    return redirect(url_for('admin_manage_sessions'))


@app.route('/faculty/end_session/<session_id>', methods=['POST'])
@csrf.exempt
@login_required
@faculty_required
def faculty_end_session(session_id):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        return jsonify({'ok': False, 'error': 'Session not found'}), 404
    if session_data.get('created_by') and session_data.get('created_by') != session['user_id']:
        return jsonify({'ok': False, 'error': 'You can only end your own sessions'}), 403
    db.sessions.update_one({"session_id": session_id}, {"$set": {"is_active": False}})
    return jsonify({'ok': True})


@app.route('/admin/system_settings', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_system_settings():
    message = None
    settings = get_settings()
    if request.method == 'POST':
        try:
            updated = {
                "attendance_threshold": int(request.form.get('attendance_threshold', 75)),
                "qr_expiry_seconds": int(request.form.get('qr_expiry', 60)),
                "session_duration_minutes": int(request.form.get('session_duration', 5)),
                "college_name": request.form.get('college_name', settings.get('college_name', '')),
                "college_location": request.form.get('college_location', settings.get('college_location', '')),
                "college_header": request.form.get('college_header', settings.get('college_header', '')),
                "sidebar_footer": request.form.get('sidebar_footer', '').strip(),
                "academic_year": request.form.get('academic_year', settings.get('academic_year', '2024-25')),
                "maintenance_mode": request.form.get('maintenance_mode') == 'on',
                "enable_location_tracking": request.form.get('enable_location_tracking') == 'on',
                "enable_ip_tracking": request.form.get('enable_ip_tracking') == 'on',
                "enable_face_verification": request.form.get('enable_face_verification') == 'on',
                "require_face_login": request.form.get('require_face_login') == 'on',
                "enable_geofencing": request.form.get('enable_geofencing') == 'on',
                "green_metrics_enabled": request.form.get('green_metrics_enabled') == 'on',
                "webhook_enabled": request.form.get('webhook_enabled') == 'on',
                "webhook_url": request.form.get('webhook_url', '').strip(),
                "webhook_secret": request.form.get('webhook_secret', '').strip(),
                "webhook_low_attendance_threshold": int(request.form.get('webhook_low_attendance_threshold', 75)),
                "paper_sheets_per_30": float(request.form.get('paper_sheets_per_30', 1.0)),
                "co2e_per_sheet_g": float(request.form.get('co2e_per_sheet_g', 5.0)),
                "max_login_attempts": int(request.form.get('max_login_attempts', 5)),
                "session_timeout_minutes": int(request.form.get('session_timeout_minutes', 30)),
            }
            db.settings.update_one({}, {"$set": updated}, upsert=True)
            message = "Settings updated successfully!"
        except Exception as e:
            message = f"Error: {e}"
    settings = get_settings()
    faculties = list(db.faculty.find({}).sort("faculty_id", 1))
    return render_template("admin_system_settings.html", settings=settings,
                           message=message, faculties=faculties,
                           all_subjects=ALL_SUBJECTS,
                           common_subjects=COMMON_SUBJECTS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header())


@app.route('/admin/change_password', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_change_password():
    message = error = None
    settings = get_settings()
    if request.method == 'POST':
        current_password = request.form['current_password']
        new_password = request.form['new_password']
        confirm_password = request.form['confirm_password']
        admin = db.admins.find_one({"admin_id": session['user_id']})
        if current_password != admin['password']:
            error = "Current password is incorrect"
        elif new_password != confirm_password:
            error = "New passwords do not match"
        elif len(new_password) < 6:
            error = "Password must be at least 6 characters"
        else:
            db.admins.update_one({"admin_id": session['user_id']},
                                 {"$set": {"password": new_password}})
            message = "Password changed successfully!"
    from utils.face_verify import has_enrolled, FACE_AVAILABLE
    return render_template("admin_change_password.html",
                           message=message, error=error,
                           has_face=has_enrolled(session['user_id']),
                           face_available=FACE_AVAILABLE,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=settings)


@app.route('/admin/add_notice', methods=['POST'])
@login_required
@admin_required
def admin_add_notice():
    notice = {
        "title": request.form.get('title'),
        "content": request.form.get('content'),
        "author": session['user_name'],
        "created_at": datetime.now(),
        "is_active": True,
        "priority": request.form.get('priority', 'normal'),
    }
    db.notices.insert_one(notice)
    flash('Notice added successfully', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/delete_notice/<notice_id>')
@login_required
@admin_required
def admin_delete_notice(notice_id):
    from bson.objectid import ObjectId
    try:
        db.notices.delete_one({"_id": ObjectId(notice_id)})
        flash('Notice deleted successfully', 'success')
    except Exception:
        flash('Invalid notice ID', 'error')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/bulk_upload_students', methods=['POST'])
@login_required
@admin_required
def admin_bulk_upload_students():
    if 'file' not in request.files:
        flash('No file selected', 'error')
        return redirect(url_for('admin_manage_students'))
    file = request.files['file']
    if not file.filename or not file.filename.endswith(('.xlsx', '.xls', '.csv')):
        flash('Please upload Excel or CSV only', 'error')
        return redirect(url_for('admin_manage_students'))
    try:
        import pandas as pd
        df = pd.read_csv(file) if file.filename.endswith('.csv') else pd.read_excel(file)
        df.columns = [str(col).strip().lower().replace(' ', '_') for col in df.columns]
        roll_no_col = name_col = branch_col = None
        for col in df.columns:
            if 'roll' in col: roll_no_col = col
            if 'name' in col: name_col = col
            if 'branch' in col or 'dept' in col: branch_col = col
        if not roll_no_col or not name_col or not branch_col:
            flash('Missing required column', 'error')
            return redirect(url_for('admin_manage_students'))
        success_count = error_count = 0
        for idx, row in df.iterrows():
            try:
                roll_no = str(row[roll_no_col]).strip().upper()
                name = str(row[name_col]).strip()
                branch = str(row[branch_col]).strip().upper()
                if not roll_no or not name or not branch or roll_no == 'NAN':
                    continue
                if db.students.find_one({"roll_no": roll_no}):
                    error_count += 1
                    continue
                email = ''
                if 'email' in df.columns and pd.notna(row['email']):
                    email = str(row['email']).strip()
                db.students.insert_one({
                    "roll_no": roll_no, "name": name, "branch": branch,
                    "year": 3, "semester": 6, "email": email,
                    "created_at": datetime.now(),
                    "created_by": session['user_id'],
                })
                success_count += 1
            except Exception:
                error_count += 1
        flash(f"Successfully added {success_count} students. {error_count} skipped.", 'success')
    except Exception as e:
        flash(f"Error reading file: {str(e)}", 'error')
    return redirect(url_for('admin_manage_students'))


# ====================================================================
# LIVE ATTENDANCE SSE
# ====================================================================
@app.route('/live_attendance/<session_id>')
@login_required
@faculty_required
def live_attendance(session_id):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        flash('Session not found', 'error')
        return redirect(url_for('faculty_dashboard'))
    attendance_data = get_session_attendance(session_id, recent_limit=10)
    return render_template("live_attendance.html", session_id=session_id,
                           session_data=session_data,
                           attendance_data=attendance_data,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/api/attendance_stream/<session_id>')
@login_required
@faculty_required
def attendance_stream(session_id):
    def generate():
        last_count = -1
        last_roll_nos = set()
        while True:
            session_data = db.sessions.find_one({"session_id": session_id})
            if not session_data:
                yield f"data: {json.dumps({'event': 'session_ended', 'message': 'Session not found'})}\n\n"
                break
            attendance_data = get_session_attendance(session_id, recent_limit=None)
            if not attendance_data:
                yield f"data: {json.dumps({'event': 'error', 'message': 'Failed'})}\n\n"
                break
            if session_data.get('end_time') and datetime.now() > session_data['end_time']:
                if session_data.get('is_active'):
                    db.sessions.update_one({"session_id": session_id}, {"$set": {"is_active": False}})
                attendance_data['is_active'] = False
                yield f"data: {json.dumps({'event': 'session_expired', 'data': attendance_data})}\n\n"
                fire_webhook('session_ended', {
                    'session_id': session_id,
                    'subject': session_data.get('subject'),
                    'present': attendance_data['present_count'],
                    'total_students': attendance_data['total_students'],
                })
                break
            current_count = attendance_data['present_count']
            current_attendees = attendance_data['recent_attendees']
            current_roll_nos = {a['roll_no'] for a in current_attendees}
            new_attendees = [a for a in current_attendees if a['roll_no'] not in last_roll_nos]
            if current_count != last_count or new_attendees:
                last_count = current_count
                last_roll_nos = current_roll_nos
                attendance_data['recent_attendees'] = current_attendees[:10]
                yield f"data: {json.dumps({'event': 'attendance_update', 'data': attendance_data, 'new_attendees': new_attendees, 'timestamp': datetime.now().isoformat()})}\n\n"
            yield f"data: {json.dumps({'event': 'ping', 'timestamp': datetime.now().isoformat()})}\n\n"
            time.sleep(2)
    return Response(stream_with_context(generate()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/session_status/<session_id>')
@login_required
@faculty_required
def api_session_status(session_id):
    attendance_data = get_session_attendance(session_id, recent_limit=10)
    if not attendance_data:
        return jsonify({'error': 'Session not found'}), 404
    return jsonify(attendance_data)


# ====================================================================
# WELLBEING (A5: student view mood check-in removed in template)
# ====================================================================
@app.route('/wellbeing')
@login_required
@student_required
def wellbeing_page():
    student_id = session['user_id']
    leaves = get_leave_requests(student_id=student_id)
    recent_checkins = [c for c in get_recent_checkins(20) if c.get('student_id') == student_id]
    return render_template("wellbeing.html", leaves=leaves,
                           recent_checkins=recent_checkins, moods=MOODS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/wellbeing/leave', methods=['POST'])
@login_required
@student_required
def submit_leave():
    ok, msg = create_leave_request(
        session['user_id'],
        request.form.get('date_from'),
        request.form.get('date_to'),
        request.form.get('leave_type', 'other'),
        request.form.get('reason', ''))
    flash(msg, 'success' if ok else 'error')
    return redirect(url_for('wellbeing_page'))


@app.route('/wellbeing/checkin', methods=['POST'])
@login_required
@student_required
def wellness_checkin():
    ok, msg = submit_wellness_checkin(session['user_id'],
                                      request.form.get('mood', 'ok'),
                                      request.form.get('note', ''))
    flash(msg, 'success' if ok else 'error')
    return redirect(url_for('wellbeing_page'))


@app.route('/wellbeing/leave/<leave_id>/<action>', methods=['POST'])
@login_required
def review_leave(leave_id, action):
    if session.get('role') not in ('faculty', 'admin'):
        abort(403)
    if action == 'approve':
        ok = approve_leave(leave_id, session['user_id'], request.form.get('notes', ''))
    elif action == 'reject':
        ok = reject_leave(leave_id, session['user_id'], request.form.get('notes', ''))
    else:
        abort(400)
    flash('Leave ' + ('approved' if ok else 'not found'), 'success' if ok else 'error')
    return redirect(url_for('admin_wellbeing'))


@app.route('/admin/wellbeing')
@login_required
@admin_required
def admin_wellbeing():
    leaves = get_leave_requests()
    pending = [l for l in leaves if l.get('status') == 'pending']
    return render_template("wellbeing.html", admin_view=True, leaves=leaves,
                           pending_leaves=pending, burnout_flags=detect_burnout(),
                           wellness_summary=get_wellness_summary(days=30),
                           recent_checkins=get_recent_checkins(limit=30),
                           moods=MOODS,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# SAFEVOICE (A4: renamed from Gender-Safe)
# ====================================================================
@app.route('/gender_safe', methods=['GET', 'POST'])
@login_required
def gender_safe_report():
    if request.method == 'POST':
        ok, msg = submit_anonymous_report(request.form.get('category', 'other'),
                                          request.form.get('content', ''))
        flash(msg, 'success' if ok else 'error')
        return redirect(url_for('gender_safe_report'))
    return render_template("gender_safe.html", categories=CATEGORIES,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/gender_safe')
@login_required
@admin_required
def admin_gender_safe():
    return render_template("gender_safe.html", admin_view=True,
                           reports=list_reports(),
                           parity=get_parity_dashboard(),
                           categories=CATEGORIES,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/gender_safe/update/<report_id>', methods=['POST'])
@login_required
@admin_required
def admin_gender_safe_update(report_id):
    ok = update_report_status(report_id, request.form.get('status', 'reviewed'),
                              request.form.get('notes', ''))
    flash('Report updated' if ok else 'Update failed', 'success' if ok else 'error')
    return redirect(url_for('admin_gender_safe'))


# ====================================================================
# GREEN PANEL (A3 reframed; D10 paper/carbon)
# ====================================================================
@app.route('/admin/green')
@login_required
@admin_required
def admin_green():
    return render_template("green_panel.html", metrics=get_green_metrics(),
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/green/cleanup', methods=['POST'])
@login_required
@admin_required
def admin_green_cleanup():
    hours = int(get_settings().get('auto_cleanup_qr_hours', 24))
    deleted, freed_kb = cleanup_old_qr_files(hours=hours)
    flash(f"Removed {deleted} old QR files (freed {freed_kb} KB)", 'success')
    return redirect(url_for('admin_green'))


@app.route('/admin/green/savings', methods=['POST'])
@login_required
@admin_required
def admin_green_savings():
    try:
        db.settings.update_one({}, {"$set": {
            "paper_sheets_per_30": float(request.form.get('paper_sheets_per_30', 1.0)),
            "co2e_per_sheet_g": float(request.form.get('co2e_per_sheet_g', 5.0)),
        }}, upsert=True)
        flash('Paper/carbon estimate settings saved', 'success')
    except Exception as e:
        flash(f'Error: {e}', 'error')
    return redirect(url_for('admin_green'))


# ====================================================================
# RISK / AUDIT
# ====================================================================
@app.route('/admin/risk')
@login_required
@admin_required
def admin_risk():
    return render_template("admin_dashboard.html", risk_view=True,
                           risk_summary=get_class_risk_summary(),
                           risk_counts=get_risk_counts(),
                           name=session['user_name'], stats=get_dashboard_stats(),
                           recent_sessions=[], notices=[], recent_logs=[],
                           now=datetime.now(), green_metrics=get_green_metrics(),
                           chain_stats=get_chain_stats(), chain_verify=verify_chain(),
                           wellbeing_summary=get_wellness_summary(),
                           leave_pending=0, reports_open=0,
                           parity=get_parity_dashboard(),
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/api/risk/me')
@login_required
@student_required
def api_risk_me():
    return jsonify(predict_student_risk(session['user_id']) or {})


@app.route('/admin/audit_chain')
@login_required
@admin_required
def admin_audit_chain():
    return render_template("admin_dashboard.html", audit_view=True,
                           chain_verify=verify_chain(),
                           chain_stats=get_chain_stats(),
                           chain_entries=get_recent_entries(50),
                           name=session['user_name'], stats=get_dashboard_stats(),
                           recent_sessions=[], notices=[], recent_logs=[],
                           now=datetime.now(), risk_counts=get_risk_counts(),
                           green_metrics=get_green_metrics(),
                           wellbeing_summary=get_wellness_summary(),
                           leave_pending=0, reports_open=0,
                           parity=get_parity_dashboard(),
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/audit_chain/verify', methods=['POST'])
@login_required
@admin_required
def admin_audit_verify():
    result = verify_chain()
    if result['valid']:
        flash(f"Audit chain intact — {result['count']} entries verified", 'success')
    else:
        flash(f"Chain broken at entry #{result.get('broken_at')}", 'error')
    return redirect(url_for('admin_audit_chain'))


# ====================================================================
# FACE ENROLL — ADMIN students
# ====================================================================
@app.route('/admin/face_enroll')
@login_required
@admin_required
def admin_face_enroll():
    from utils.face_verify import FACE_AVAILABLE, FACE_IMPORT_ERROR, has_enrolled
    students = list(db.students.find({}).sort("roll_no", 1))
    for s in students:
        s['has_face'] = has_enrolled(s['roll_no'])
    return render_template("face_enroll.html", students=students,
                           face_available=FACE_AVAILABLE,
                           face_import_error=FACE_IMPORT_ERROR,
                           is_faculty_view=False,
                           enroll_url_base='/admin/face_enroll',
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/admin/face_enroll/<roll_no>', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_face_enroll_upload(roll_no):
    try:
        from utils.face_verify import enroll_face, enroll_face_live
        frames = request.files.getlist('frames')
        if frames and len(frames) >= 3:
            ok, msg = enroll_face_live(roll_no, [f.read() for f in frames])
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        photo = request.files.get('photo') or request.files.get('image')
        if photo and photo.filename:
            ok, msg = enroll_face(roll_no, photo.read())
            return jsonify({'ok': ok, 'message': msg} if ok else {'ok': False, 'error': msg})
        return jsonify({'ok': False, 'error': 'No frames or photo provided.'}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Internal error: {e}'}), 500


@app.route('/admin/face_enroll/<roll_no>/delete', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_face_enroll_delete(roll_no):
    try:
        from utils.face_verify import delete_enrollment
        return jsonify({'ok': bool(delete_enrollment(roll_no))})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/admin/face_enroll/delete/<roll_no>', methods=['POST'])
@csrf.exempt
@login_required
@admin_required
def admin_face_enroll_delete_legacy(roll_no):
    try:
        from utils.face_verify import delete_enrollment
        delete_enrollment(roll_no)
        flash(f'Face data removed for {roll_no}', 'success')
    except Exception as e:
        flash('Delete failed', 'error')
    return redirect(url_for('admin_face_enroll'))


# ====================================================================
# GEOFENCE SETTINGS (D11: multi-zone)
# ====================================================================
@app.route('/admin/geofence', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_geofence():
    message = None
    settings = get_settings()
    if request.method == 'POST':
        try:
            zones = []
            names = request.form.getlist('zone_name')
            lats = request.form.getlist('zone_lat')
            lngs = request.form.getlist('zone_lng')
            rads = request.form.getlist('zone_radius')
            for n, la, ln, ra in zip(names, lats, lngs, rads):
                try:
                    lat = float(la)
                    lng = float(ln)
                    rad = float(ra or 150)
                    if -90 <= lat <= 90 and -180 <= lng <= 180 and rad > 0:
                        zones.append({"name": n.strip() or "Zone",
                                      "lat": lat, "lng": lng, "radius_m": rad})
                except Exception:
                    continue
            enabled = request.form.get('enable_geofencing') == 'on'
            db.settings.update_one({}, {"$set": {
                'geofence_zones': zones,
                'enable_geofencing': enabled,
                # back-compat: keep first zone as classroom coords too
                'classroom_lat': zones[0]['lat'] if zones else None,
                'classroom_lng': zones[0]['lng'] if zones else None,
                'classroom_radius_m': zones[0]['radius_m'] if zones else 150,
                'classroom_name': zones[0]['name'] if zones else 'Classroom',
            }}, upsert=True)
            message = f"Saved {len(zones)} zone(s)"
            log_activity('geofence_updated', session['user_id'], get_client_ip(),
                         f"{len(zones)} zones")
        except Exception as e:
            message = f"Error: {e}"
    settings = get_settings()
    return render_template("geofence_settings.html", settings=settings,
                           message=message,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header())


# ====================================================================
# D11: EMERGENCY ROLL CALL
# ====================================================================
@app.route('/admin/emergency_rollcall')
@login_required
@admin_required
def admin_emergency_rollcall():
    session_id = request.args.get('session_id')
    sessions_list = list(db.sessions.find({}).sort("start_time", -1).limit(30))
    present_by_zone = {}
    session_data = None
    if session_id:
        session_data = db.sessions.find_one({"session_id": session_id})
        if session_data:
            records = list(db.attendance.find({"session_id": session_id}).sort("time", -1))
            for r in records:
                st = db.students.find_one({"roll_no": r["student_id"]})
                zone_name = (r.get('geofence_info') or {}).get('zone') or 'Unknown'
                present_by_zone.setdefault(zone_name, []).append({
                    "roll_no": r["student_id"],
                    "name": st["name"] if st else "Unknown",
                    "branch": st["branch"] if st else "-",
                    "time": r.get("time"),
                    "time_display": (r.get("time") + timedelta(hours=5, minutes=30)).strftime('%d %b %Y, %H:%M:%S')
                                    if r.get("time") else "N/A",
                })
    return render_template("admin_emergency_rollcall.html",
                           sessions=sessions_list, session_id=session_id,
                           session=session_data, present_by_zone=present_by_zone,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# API KEY MANAGEMENT (D12)
# ====================================================================
@app.route('/admin/api_keys', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_api_keys():
    new_key = None
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'create':
            label = request.form.get('label', 'default')
            raw, doc = generate_api_key(label)
            new_key = raw
            flash(f"New API key created (label: {doc['label']}). Copy it now — shown only once.", 'success')
        elif action == 'revoke':
            kid = request.form.get('key_id')
            if revoke_api_key(kid):
                flash('Key revoked', 'success')
            else:
                flash('Key not found or already revoked', 'error')
        return redirect(url_for('admin_api_keys'))
    return render_template("admin_api_keys.html",
                           keys=list_api_keys(), new_key=new_key,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# WEBHOOK SETTINGS
# ====================================================================
@app.route('/admin/webhook', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_webhook():
    message = None
    settings = get_settings()
    if request.method == 'POST':
        url = request.form.get('webhook_url', '').strip()
        enabled = request.form.get('webhook_enabled') == 'on'
        secret = request.form.get('webhook_secret', '').strip()
        threshold = int(request.form.get('webhook_low_attendance_threshold', 75))
        db.settings.update_one({}, {"$set": {
            'webhook_url': url,
            'webhook_enabled': enabled,
            'webhook_secret': secret,
            'webhook_low_attendance_threshold': threshold,
        }}, upsert=True)
        message = "Webhook settings saved"
        if request.form.get('test_webhook') == '1' and url:
            fire_webhook('test', {'message': 'This is a test event.'})
            message = "Saved and test webhook sent"
    settings = get_settings()
    return render_template("admin_webhook.html", settings=settings,
                           message=message,
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header())


# ====================================================================
# STATIC PAGES
# ====================================================================
@app.route('/subject_details')
def subject_details():
    return render_template("subject_details.html",
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


@app.route('/about')
def about():
    return render_template("about.html",
                           sidebar_links=get_sidebar_links(),
                           college_header=get_college_header(),
                           settings=get_settings())


# ====================================================================
# REST API v1 (D12: API-key required; session fallback preserved)
# ====================================================================
@app.route('/api/v1/health')
def api_v1_health():
    return jsonify({
        'status': 'ok', 'version': APP_VERSION,
        'time': datetime.now().isoformat(),
        'face_available': _face_library_available(),
    })


@app.route('/api/v1/attendance/session/<session_id>')
@api_key_required
def api_v1_attendance_session(session_id):
    if session.get('role') and session.get('role') not in ('faculty', 'admin'):
        return jsonify({'error': 'Forbidden'}), 403
    data = get_session_attendance(session_id, recent_limit=10)
    if not data:
        return jsonify({'error': 'Not found'}), 404
    return jsonify(data)


@app.route('/api/v1/sessions')
@api_key_required
def api_v1_sessions():
    sessions_list = list(db.sessions.find({}).sort("start_time", -1).limit(50))
    for s in sessions_list:
        s['_id'] = str(s['_id'])
        for k in ('start_time', 'end_time', 'created_at'):
            if s.get(k):
                try: s[k] = s[k].isoformat()
                except Exception: pass
    return jsonify({'sessions': sessions_list, 'count': len(sessions_list)})


@app.route('/api/v1/notices')
@api_key_required
def api_v1_notices():
    notices = list(db.notices.find({}).sort("created_at", -1).limit(20))
    out = []
    for n in notices:
        out.append({
            'title': n.get('title'), 'content': n.get('content'),
            'author': n.get('author'),
            'created_at': n['created_at'].isoformat() if n.get('created_at') else None,
            'priority': n.get('priority', 'normal'),
        })
    return jsonify({'notices': out, 'count': len(out)})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    debug_mode = os.environ.get("FLASK_DEBUG", "False").lower() == "true"
    print("\n" + "=" * 60)
    print(f"SMART ATTENDANCE SYSTEM v{APP_VERSION}")
    print("=" * 60)
    print(f"Database: {os.getenv('DB_NAME', 'smart_attendance')}")
    print(f"Server running on port: {port}")
    print(f"Face library available: {_face_library_available()}")
    print("\nLogin Credentials:")
    print("   Admin:   ADMIN001 / admin123")
    print("   Faculty: FAC001 / faculty123")
    print("   Student: CS001")
    print("\n" + "=" * 60 + "\n")
    app.run(debug=debug_mode, host='0.0.0.0', port=port)