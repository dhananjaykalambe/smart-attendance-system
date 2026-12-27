# features.py - 5 new SDG features (Flask Blueprint)
import secrets
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from utils.auth import faculty_required, login_required, student_required
from utils.database import db
from utils.helpers import get_client_ip, get_college_header, get_settings, log_activity

sdg = Blueprint('sdg', __name__, url_prefix='/sdg')


def page(template, **data):
    return render_template('sdg/' + template, settings=get_settings(),
                           college_header=get_college_header(), csrf=csrf_token(), **data)


def csrf_token():
    if 'sdg_csrf' not in session:
        session['sdg_csrf'] = secrets.token_hex(16)
    return session['sdg_csrf']


@sdg.before_request
def check_csrf():
    if request.method == 'POST' and request.form.get('csrf') != session.get('sdg_csrf', ''):
        abort(400)


def admin_only():
    if session.get('role') != 'admin':
        abort(403)


def attendance_percent(roll_no):
    total = db.sessions.count_documents({})
    attended = db.attendance.count_documents({"student_id": roll_no})
    return round(attended * 100 / total, 2) if total else 100.0


@sdg.after_app_request
def add_menu_link(response):
    """Adds a 'New Features' link to every sidebar, so old HTML files stay unchanged."""
    if 'user_id' in session and response.mimetype == 'text/html' and not response.is_streamed:
        html = response.get_data(as_text=True)
        marker = 'GENERAL</div>'
        if marker in html:
            link = marker + '<a href="/sdg/">New Features</a>'
            response.set_data(html.replace(marker, link, 1))
    return response


@sdg.route('/')
@login_required
def home():
    warning = None
    if session.get('role') == 'student':
        student = db.students.find_one({"roll_no": session['user_id']}) or {}
        percent = attendance_percent(session['user_id'])
        limit = get_settings().get('attendance_threshold', 75)
        if student.get('scholarship') and percent < limit:
            warning = (f"Your attendance is {percent}%. Scholarship students need {limit}%. "
                       "Please meet your mentor.")
    return page('home.html', warning=warning)


# ---------- 1. Manual attendance (SDG 10) ----------
@sdg.route('/manual', methods=['GET', 'POST'])
@login_required
@faculty_required
def manual():
    if request.method == 'POST':
        roll = request.form['roll_no'].strip().upper()
        reason = request.form['reason'].strip()
        record = db.sessions.find_one({"session_id": request.form['session_id']})
        if not record or not db.students.find_one({"roll_no": roll}):
            flash('Student or session not found', 'danger')
        elif not reason:
            flash('Please write the reason', 'danger')
        elif db.attendance.find_one({"student_id": roll, "session_id": record['session_id']}):
            flash('Attendance is already marked', 'warning')
        else:
            now = datetime.utcnow()
            db.attendance.insert_one({
                "student_id": roll, "session_id": record['session_id'],
                "subject": record['subject'], "time": now, "marked_at": now,
                "ip_address": get_client_ip(), "method": "manual",
                "reason": reason, "marked_by": session['user_id']})
            log_activity('manual_attendance', session['user_id'], get_client_ip(), f"{roll}: {reason}")
            flash(f'{roll} marked present', 'success')
        return redirect(url_for('sdg.manual'))
    return page('manual.html',
                sessions=list(db.sessions.find({}).sort("start_time", -1).limit(30)),
                students=list(db.students.find({}).sort("roll_no", 1)))


# ---------- 2. Health leave and absence alert (SDG 3) ----------
@sdg.route('/leave', methods=['GET', 'POST'])
@login_required
def leave():
    role = session.get('role')
    if request.method == 'POST':
        if role == 'student':
            start, end = request.form['start'], request.form['end']
            reason = request.form['reason'].strip()
            if not reason or not start or end < start:
                flash('Please enter correct dates and a reason', 'danger')
            else:
                db.leaves.insert_one({
                    "leave_id": secrets.token_hex(8), "roll_no": session['user_id'],
                    "start": start, "end": end, "reason": reason,
                    "status": "Pending", "created_at": datetime.now()})
                flash('Leave request sent', 'success')
        else:
            status = request.form['status']
            if status in ('Approved', 'Rejected'):
                db.leaves.update_one({"leave_id": request.form['leave_id']},
                                     {"$set": {"status": status, "reviewed_by": session['user_id']}})
        return redirect(url_for('sdg.leave'))

    query = {"roll_no": session['user_id']} if role == 'student' else {}
    leaves = list(db.leaves.find(query).sort("created_at", -1))

    # Students who missed the last 3 finished classes without approved leave
    absent = []
    if role != 'student':
        last = list(db.sessions.find({"end_time": {"$lt": datetime.now()}}).sort("start_time", -1).limit(3))
        if len(last) == 3:
            ids = [s['session_id'] for s in last]
            days = [s['start_time'].strftime('%Y-%m-%d') for s in last]
            for st in db.students.find({}).sort("roll_no", 1):
                came = db.attendance.count_documents(
                    {"student_id": st['roll_no'], "session_id": {"$in": ids}})
                on_leave = any(db.leaves.find_one(
                    {"roll_no": st['roll_no'], "status": "Approved",
                     "start": {"$lte": d}, "end": {"$gte": d}}) for d in days)
                if not came and not on_leave:
                    absent.append(st)
    return page('leave.html', leaves=leaves, absent=absent)


# ---------- 3. Scholarship warning (SDG 1) ----------
@sdg.route('/scholarship', methods=['GET', 'POST'])
@login_required
@faculty_required
def scholarship():
    if request.method == 'POST':
        db.students.update_one({"roll_no": request.form['roll_no']},
                               {"$set": {"scholarship": request.form['value'] == '1'}})
        return redirect(url_for('sdg.scholarship'))
    students = list(db.students.find({}).sort("roll_no", 1))
    for st in students:
        st['percent'] = attendance_percent(st['roll_no'])
    return page('scholarship.html', students=students,
                limit=get_settings().get('attendance_threshold', 75))


# ---------- 4. Private safety complaint (SDG 5) ----------
@sdg.route('/safety', methods=['GET', 'POST'])
@login_required
@student_required
def safety():
    if request.method == 'POST':
        message = request.form['message'].strip()
        if message:
            anonymous = request.form.get('anonymous') == 'on'
            db.complaints.insert_one({
                "complaint_id": secrets.token_hex(8), "message": message[:2000],
                "roll_no": None if anonymous else session['user_id'],
                "status": "New", "created_at": datetime.now()})
            flash('Your complaint was sent to the admin', 'success')
        return redirect(url_for('sdg.safety'))
    return page('safety.html')


@sdg.route('/complaints', methods=['GET', 'POST'])
@login_required
def complaints():
    admin_only()
    if request.method == 'POST':
        db.complaints.update_one({"complaint_id": request.form['complaint_id']},
                                 {"$set": {"status": "Resolved"}})
        return redirect(url_for('sdg.complaints'))
    return page('complaints.html', items=list(db.complaints.find({}).sort("created_at", -1)))


# ---------- 5. Share report with parent or mentor (SDG 17) ----------
@sdg.route('/share', methods=['GET', 'POST'])
@login_required
@student_required
def share():
    roll = session['user_id']
    if request.method == 'POST':
        db.shares.delete_many({"roll_no": roll})  # old link stops working
        if request.form.get('action') == 'create':
            db.shares.insert_one({"token": secrets.token_urlsafe(24), "roll_no": roll,
                                  "expires": datetime.now() + timedelta(days=7)})
        return redirect(url_for('sdg.share'))
    link = db.shares.find_one({"roll_no": roll, "expires": {"$gt": datetime.now()}})
    url = url_for('sdg.shared_report', token=link['token'], _external=True) if link else None
    return page('share.html', url=url)


@sdg.route('/report/<token>')
def shared_report(token):
    link = db.shares.find_one({"token": token, "expires": {"$gt": datetime.now()}})
    if not link:
        abort(404)
    student = db.students.find_one({"roll_no": link['roll_no']})
    if not student:
        abort(404)
    totals = {}
    for s in db.sessions.find({}):
        totals[s['subject']] = totals.get(s['subject'], 0) + 1
    rows = []
    for subject, total in sorted(totals.items()):
        got = db.attendance.count_documents({"student_id": student['roll_no'], "subject": subject})
        rows.append((subject, got, total, round(got * 100 / total, 2)))
    return render_template('sdg/report.html', student=student, rows=rows)
