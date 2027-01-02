# utils/pdf_export.py
# ====================================================================
# PDF EXPORT — v4.7
# Additions:
#   • From-date / To-date filters (IST-aware, invalid range rejected)
#   • Attendance Certificate PDF with unique ID + verification QR
# ====================================================================

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.lib.utils import ImageReader
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as xml_escape
import io
from flask import send_file, session

IST_OFFSET = timedelta(hours=5, minutes=30)


# ====================================================================
# TIME UTILS
# ====================================================================
def _utc_to_ist(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            from dateutil import parser as dparser
            dt = dparser.parse(dt)
        except Exception:
            return None
    try:
        return dt + IST_OFFSET
    except Exception:
        return dt


def _fmt_time(dt, fmt="%I:%M %p"):
    d = _utc_to_ist(dt)
    return d.strftime(fmt) if d else "N/A"


def _fmt_date(dt, fmt="%d %b %Y"):
    d = _utc_to_ist(dt)
    return d.strftime(fmt) if d else "N/A"


def _parse_ist_date(s):
    """Parse 'YYYY-MM-DD' as an IST day. Returns UTC datetime at 00:00 IST
    (for `from`) — caller flips to 23:59:59 IST for `to` if needed."""
    if not s:
        return None
    try:
        d = datetime.strptime(s.strip()[:10], "%Y-%m-%d")
        # We treat the given date as IST midnight → UTC = IST - 5:30
        return d - IST_OFFSET
    except Exception:
        return None


def _range_to_utc(date_from, date_to):
    """Return (start_utc, end_utc) or None on invalid range."""
    start = _parse_ist_date(date_from) if date_from else None
    end = _parse_ist_date(date_to) if date_to else None
    if end:
        end = end + timedelta(days=1)  # end of that IST day (exclusive)
    if start and end and start >= end:
        return None, "From date must be before To date"
    return (start, end), None


def _range_label(date_from, date_to):
    if not date_from and not date_to:
        return "All time"
    if date_from and date_to:
        return f"{date_from} to {date_to} (IST)"
    if date_from:
        return f"From {date_from} (IST)"
    return f"Up to {date_to} (IST)"


def _filter_records(records, date_from=None, date_to=None, time_key="time"):
    """Filter iterable by UTC date window. Returns (filtered, error)."""
    (start, end), err = _range_to_utc(date_from, date_to)
    if err:
        return None, err
    out = []
    for r in records:
        t = r.get(time_key)
        if t is None:
            continue
        if isinstance(t, str):
            try:
                from dateutil import parser as dparser
                t = dparser.parse(t)
            except Exception:
                continue
        if start and t < start:
            continue
        if end and t >= end:
            continue
        out.append(r)
    return out, None


def _safe(text):
    if text is None:
        return ""
    return xml_escape(str(text))


BLACK = colors.black
DARK = colors.HexColor('#1a1a1a')
GRAY_DARK = colors.HexColor('#333333')
GRAY = colors.HexColor('#555555')
GRAY_MID = colors.HexColor('#777777')
GRAY_FAINT = colors.HexColor('#cccccc')
GRAY_ROW = colors.HexColor('#f2f2f2')
WHITE = colors.white


def _college_info(db):
    settings = db.settings.find_one({}) or {}
    return {
        "name": settings.get("college_name", "Priyadarshini Bhagwati College of Engineering"),
        "location": settings.get("college_location", "Nagpur"),
        "year": settings.get("academic_year", "2024-25"),
    }


def _exporter_name():
    return session.get("user_name", "Faculty")


def _exporter_role():
    return session.get("role", "faculty")


def _send(buffer, filename):
    buffer.seek(0)
    return send_file(buffer, download_name=filename,
                     as_attachment=True, mimetype="application/pdf")


def _styles():
    s = getSampleStyleSheet()
    return {
        "college": ParagraphStyle(
            "College", parent=s["Normal"], fontSize=15, alignment=TA_CENTER,
            textColor=BLACK, fontName="Helvetica-Bold", leading=18, spaceAfter=2),
        "location": ParagraphStyle(
            "Location", parent=s["Normal"], fontSize=9.5, alignment=TA_CENTER,
            textColor=GRAY, fontName="Helvetica", spaceAfter=4),
        "report_title": ParagraphStyle(
            "ReportTitle", parent=s["Normal"], fontSize=12, alignment=TA_CENTER,
            textColor=BLACK, fontName="Helvetica-Bold", leading=15,
            spaceBefore=4, spaceAfter=2),
        "meta_line": ParagraphStyle(
            "MetaLine", parent=s["Normal"], fontSize=9, alignment=TA_LEFT,
            textColor=GRAY_DARK, fontName="Helvetica", leading=13),
        "footer": ParagraphStyle(
            "Footer", parent=s["Normal"], fontSize=7.5, alignment=TA_CENTER,
            textColor=GRAY_MID, fontName="Helvetica-Oblique"),
        "sig_label": ParagraphStyle(
            "SigLabel", parent=s["Normal"], fontSize=9, alignment=TA_CENTER,
            textColor=BLACK, fontName="Helvetica-Bold", leading=12),
    }


def _auto_widths(data, available_width, padding=6):
    if not data or not data[0]:
        return []
    n = len(data[0])
    mins = [0] * n
    for ri, row in enumerate(data):
        size = 9 if ri == 0 else 8.5
        name = "Helvetica-Bold" if ri == 0 else "Helvetica"
        for ci in range(n):
            txt = str(row[ci]) if ci < len(row) else ""
            if not txt:
                txt = " "
            w = stringWidth(txt, name, size) + padding * 2 + 2
            if w > mins[ci]:
                mins[ci] = w
    mins = [w + 2 for w in mins]
    total_min = sum(mins)
    if total_min >= available_width:
        scale = available_width / total_min
        return [w * scale for w in mins]
    extra = (available_width - total_min) / n
    return [w + extra for w in mins]


def _cell(text, align="LEFT", bold=False, size=8.5, color=DARK):
    style = ParagraphStyle(
        "Cell", fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size, textColor=color, leading=size + 3,
        alignment={"LEFT": TA_LEFT, "CENTER": TA_CENTER, "RIGHT": TA_RIGHT}[align],
        spaceBefore=0, spaceAfter=0,
    )
    return Paragraph(_safe(text), style)


def _header(db, title, meta_lines, styles, page_width):
    info = _college_info(db)
    els = []
    els.append(Paragraph(_safe(info["name"]).upper(), styles["college"]))
    els.append(Paragraph(_safe(info["location"]), styles["location"]))
    rule = Table([[""]], colWidths=[page_width], rowHeights=[1])
    rule.setStyle(TableStyle([
        ("LINEABOVE", (0, 0), (-1, -1), 1.2, BLACK),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    els.append(rule)
    els.append(Spacer(1, 6))
    els.append(Paragraph(_safe(title).upper(), styles["report_title"]))
    rule2 = Table([[""]], colWidths=[page_width], rowHeights=[1])
    rule2.setStyle(TableStyle([
        ("LINEABOVE", (0, 0), (-1, -1), 0.6, GRAY_DARK),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    els.append(rule2)
    els.append(Spacer(1, 8))
    if meta_lines:
        for line in meta_lines:
            els.append(Paragraph(line, styles["meta_line"]))
        els.append(Spacer(1, 10))
    return els


def _data_table(data, available_width, align_map=None):
    if not data:
        return None
    n = len(data[0])
    widths = _auto_widths(data, available_width)
    if align_map is None:
        align_map = ["CENTER"] * n
    rows = []
    for ri, row in enumerate(data):
        pr = []
        for ci, cell in enumerate(row):
            al = align_map[ci] if ci < len(align_map) else "LEFT"
            is_h = ri == 0
            pr.append(_cell(
                cell,
                align="CENTER" if is_h else al,
                bold=is_h,
                size=9 if is_h else 8.5,
                color=BLACK if is_h else DARK,
            ))
        rows.append(pr)
    tbl = Table(rows, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), WHITE),
        ("LINEBELOW", (0, 0), (-1, 0), 1.2, BLACK),
        ("LINEABOVE", (0, 0), (-1, 0), 0.6, GRAY_DARK),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 9),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("TOPPADDING", (0, 1), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("BOX", (0, 0), (-1, -1), 0.8, BLACK),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, GRAY_FAINT),
    ]
    for i in range(1, len(rows)):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), GRAY_ROW))
    tbl.setStyle(TableStyle(style))
    return tbl


def _signatures(styles, page_width):
    role = _exporter_role()
    faculty_name = _exporter_name()
    if role == "admin":
        third = page_width / 3
        data = [["", Paragraph(
            '<br/><br/><br/><font color="#555555">_______________________________</font><br/>'
            '<b>Head of Department</b><br/><font size="8" color="#777777">HOD</font>',
            styles["sig_label"]), ""]]
        t = Table(data, colWidths=[third, third, third])
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 12),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        return t
    if role == "student":
        right_label, right_sub = "Class Incharge", "Faculty"
    else:
        right_label, right_sub = faculty_name, "Faculty"
    half = page_width / 2
    data = [[
        Paragraph(
            '<br/><br/><br/><font color="#555555">_______________________________</font><br/>'
            '<b>Head of Department</b><br/><font size="8" color="#777777">HOD</font>',
            styles["sig_label"]),
        Paragraph(
            '<br/><br/><br/><font color="#555555">_______________________________</font><br/>'
            f'<b>{_safe(right_label)}</b><br/>'
            f'<font size="8" color="#777777">{_safe(right_sub)}</font>',
            styles["sig_label"]),
    ]]
    t = Table(data, colWidths=[half, half])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 12),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return t


def _footer(styles, page_width):
    rule = Table([[""]], colWidths=[page_width], rowHeights=[1])
    rule.setStyle(TableStyle([
        ("LINEABOVE", (0, 0), (-1, -1), 0.5, GRAY_FAINT),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    ts = Paragraph(
        f'Generated on {datetime.now().strftime("%d %b %Y, %I:%M %p")} '
        f'&nbsp;•&nbsp; Smart Attendance System v4.7',
        styles["footer"],
    )
    return [rule, Spacer(1, 4), ts]


def _build_report(db, title, meta_lines, data, align_map, filename,
                  landscape_mode=True):
    buf = io.BytesIO()
    pagesize = landscape(A4) if landscape_mode else A4
    margin = 0.5 * inch
    doc = SimpleDocTemplate(
        buf, pagesize=pagesize,
        leftMargin=margin, rightMargin=margin,
        topMargin=margin, bottomMargin=margin,
        title=title,
    )
    styles = _styles()
    page_width = pagesize[0] - 2 * margin
    els = []
    els.extend(_header(db, title, meta_lines, styles, page_width))
    tbl = _data_table(data, page_width, align_map)
    if tbl is not None:
        els.append(tbl)
    els.append(Spacer(1, 22))
    els.append(_signatures(styles, page_width))
    els.append(Spacer(1, 18))
    els.extend(_footer(styles, page_width))
    doc.build(els)
    return _send(buf, filename)


# ====================================================================
# EXPORTS (date filters added where applicable)
# ====================================================================
def export_attendance_report(session_id, db, date_from=None, date_to=None):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        return ("Session not found", 404)
    records = list(db.attendance.find({"session_id": session_id}).sort("time", 1))
    records, err = _filter_records(records, date_from, date_to)
    if err:
        return (err, 400)

    data = [["#", "Roll No", "Name", "Branch", "Time (IST)", "IP Address"]]
    for idx, r in enumerate(records, 1):
        st = db.students.find_one({"roll_no": r["student_id"]})
        data.append([
            str(idx), r["student_id"],
            st["name"] if st else "Unknown",
            st["branch"] if st else "-",
            _fmt_time(r.get("time"), "%d-%m-%Y %I:%M %p"),
            r.get("ip_address", "N/A"),
        ])
    meta = [
        f'<b>Session ID:</b> {_safe(session_id)}   •   '
        f'<b>Subject:</b> {_safe(session_data.get("subject", ""))}   •   '
        f'<b>Date Range:</b> {_safe(_range_label(date_from, date_to))}',
        f'<b>Start Time:</b> {_fmt_time(session_data.get("start_time"))}   •   '
        f'<b>Total Present:</b> {len(records)}',
    ]
    return _build_report(
        db, title=f'Attendance Report — {session_data.get("subject", "")}',
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER"],
        filename=f'attendance_{session_id}.pdf',
    )


def export_student_report(roll_no, db, date_from=None, date_to=None):
    student = db.students.find_one({"roll_no": roll_no})
    if not student:
        return ("Student not found", 404)

    attendance_all = list(db.attendance.find({"student_id": roll_no}))
    attendance, err = _filter_records(attendance_all, date_from, date_to)
    if err:
        return (err, 400)

    sessions_all = list(db.sessions.find({}))
    sessions, err = _filter_records(sessions_all, date_from, date_to, time_key="start_time")
    if err:
        return (err, 400)

    subject_stats = {}
    for s in sessions:
        subj = s.get("subject")
        if subj:
            subject_stats.setdefault(subj, {"total": 0, "attended": 0})
            subject_stats[subj]["total"] += 1
    for r in attendance:
        subj = r.get("subject")
        if subj in subject_stats:
            subject_stats[subj]["attended"] += 1
    for d in subject_stats.values():
        d["percentage"] = round((d["attended"] / d["total"]) * 100, 2) if d["total"] else 0

    total_attended = len(attendance)
    total_possible = sum(d["total"] for d in subject_stats.values())
    overall = round((total_attended / total_possible) * 100, 2) if total_possible else 0

    data = [["#", "Subject", "Attended", "Total", "Percentage", "Status"]]
    for idx, (subj, d) in enumerate(subject_stats.items(), 1):
        status = "Good" if d["percentage"] >= 85 else ("Average" if d["percentage"] >= 75 else "Needs Improvement")
        data.append([str(idx), subj, str(d["attended"]), str(d["total"]), f"{d['percentage']}%", status])
    data.append(["", "OVERALL", str(total_attended), str(total_possible), f"{overall}%", "—"])

    meta = [
        f'<b>Name:</b> {_safe(student.get("name", ""))}   •   '
        f'<b>Roll No:</b> {_safe(student.get("roll_no", ""))}   •   '
        f'<b>Branch:</b> {_safe(student.get("branch", ""))}',
        f'<b>Date Range:</b> {_safe(_range_label(date_from, date_to))}   •   '
        f'<b>Overall Attendance:</b> {overall}%',
    ]
    return _build_report(
        db, title="Student Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename=f"student_{roll_no}_report.pdf",
        landscape_mode=False,
    )


def export_all_students_report(db, date_from=None, date_to=None):
    students = list(db.students.find({}).sort("roll_no", 1))
    sessions_all = list(db.sessions.find({}))
    sessions, err = _filter_records(sessions_all, date_from, date_to, time_key="start_time")
    if err:
        return (err, 400)

    totals = {}
    for s in sessions:
        subj = s.get("subject")
        totals[subj] = totals.get(subj, 0) + 1

    data = [["#", "Roll No", "Name", "Branch", "Attended", "Total", "Overall %", "Performance"]]
    for idx, st in enumerate(students, 1):
        att = 0
        pos = 0
        for subj, t in totals.items():
            q = {"student_id": st["roll_no"], "subject": subj}
            if date_from or date_to:
                (start, end), _ = _range_to_utc(date_from, date_to)
                if start or end:
                    q["time"] = {}
                    if start: q["time"]["$gte"] = start
                    if end: q["time"]["$lt"] = end
            att += db.attendance.count_documents(q)
            pos += t
        overall = round((att / pos) * 100, 2) if pos else 0
        perf = "Excellent" if overall >= 85 else ("Good" if overall >= 75 else "Needs Improvement")
        data.append([str(idx), st["roll_no"], st["name"], st["branch"],
                     str(att), str(pos), f"{overall}%", perf])

    meta = [
        f'<b>Total Students:</b> {len(students)}   •   '
        f'<b>Total Sessions (in range):</b> {len(sessions)}   •   '
        f'<b>Range:</b> {_safe(_range_label(date_from, date_to))}',
    ]
    return _build_report(
        db, title="Complete Student Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename="all_students_report.pdf",
    )


def export_subject_report(subject, db, date_from=None, date_to=None):
    sessions_all = list(db.sessions.find({"subject": subject}))
    sessions, err = _filter_records(sessions_all, date_from, date_to, time_key="start_time")
    if err:
        return (err, 400)
    students = list(db.students.find({}).sort("roll_no", 1))

    data = [["#", "Roll No", "Name", "Branch", "Attended", "Total", "Percentage", "Status"]]
    for idx, st in enumerate(students, 1):
        q = {"student_id": st["roll_no"], "subject": subject}
        (start, end), _ = _range_to_utc(date_from, date_to)
        if start or end:
            q["time"] = {}
            if start: q["time"]["$gte"] = start
            if end: q["time"]["$lt"] = end
        att = db.attendance.count_documents(q)
        pct = round((att / len(sessions)) * 100, 2) if sessions else 0
        status = "Good" if pct >= 85 else ("Average" if pct >= 75 else "Low")
        data.append([str(idx), st["roll_no"], st["name"], st["branch"],
                     str(att), str(len(sessions)), f"{pct}%", status])

    meta = [
        f'<b>Subject:</b> {_safe(subject)}   •   '
        f'<b>Sessions (in range):</b> {len(sessions)}   •   '
        f'<b>Range:</b> {_safe(_range_label(date_from, date_to))}',
    ]
    return _build_report(
        db, title=f"Subject Report — {subject}",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename=f"{subject}_report.pdf",
    )


def export_overall_report(db, date_from=None, date_to=None):
    subjects = ["CNS", "RM", "M.Com", "OE-2", "SFT", "SEM"]
    total_students = db.students.count_documents({})
    (start, end), err = _range_to_utc(date_from, date_to)
    if err:
        return (err, 400)

    data = [["#", "Subject", "Sessions", "Attendance Records", "Avg %", "Performance"]]
    for idx, subj in enumerate(subjects, 1):
        sq = {"subject": subj}
        if start or end:
            sq["start_time"] = {}
            if start: sq["start_time"]["$gte"] = start
            if end: sq["start_time"]["$lt"] = end
        sc = db.sessions.count_documents(sq)
        aq = {"subject": subj}
        if start or end:
            aq["time"] = {}
            if start: aq["time"]["$gte"] = start
            if end: aq["time"]["$lt"] = end
        ac = db.attendance.count_documents(aq)
        pct = round((ac / (sc * total_students)) * 100, 2) if sc > 0 and total_students > 0 else 0.0
        perf = "Good" if pct >= 85 else ("Average" if pct >= 75 else "Low")
        data.append([str(idx), subj, str(sc), str(ac), f"{pct}%", perf])

    meta = [
        f'<b>Total Students:</b> {total_students}   •   '
        f'<b>Range:</b> {_safe(_range_label(date_from, date_to))}',
    ]
    return _build_report(
        db, title="Overall Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename="overall_report.pdf",
        landscape_mode=False,
    )


def export_all_attendance_report(session, db, date_from=None, date_to=None):
    if session.get("role") == "student":
        records = list(db.attendance.find({"student_id": session["user_id"]}).sort("time", -1))
    else:
        records = list(db.attendance.find({}).sort("time", -1))
    records, err = _filter_records(records, date_from, date_to)
    if err:
        return (err, 400)

    data = [["#", "Roll No", "Name", "Branch", "Session ID", "Subject", "Date & Time (IST)"]]
    for idx, r in enumerate(records, 1):
        st = db.students.find_one({"roll_no": r["student_id"]})
        data.append([
            str(idx), r["student_id"],
            st["name"] if st else "Unknown",
            st["branch"] if st else "-",
            r["session_id"], r.get("subject", ""),
            _fmt_time(r.get("time"), "%d-%m-%Y %I:%M %p"),
        ])
    meta = [
        f'<b>Total Records:</b> {len(records)}   •   '
        f'<b>Range:</b> {_safe(_range_label(date_from, date_to))}',
    ]
    return _build_report(
        db, title="Complete Attendance Records",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename="all_attendance_records.pdf",
    )


def export_faculty_report(db):
    faculties = list(db.faculty.find({}).sort("faculty_id", 1))
    data = [["#", "Faculty ID", "Name", "Email", "Department", "Created"]]
    for idx, f in enumerate(faculties, 1):
        data.append([str(idx), f["faculty_id"], f["name"],
                     f.get("email", "N/A"), f.get("department", ""),
                     _fmt_date(f.get("created_at"), "%d-%m-%Y")])
    meta = [f'<b>Total Faculty Members:</b> {len(faculties)}']
    return _build_report(
        db, title="Faculty Directory", meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "LEFT", "CENTER", "CENTER"],
        filename="faculty_list.pdf",
    )


def export_students_directory(db):
    students = list(db.students.find({}).sort("roll_no", 1))
    data = [["#", "Roll No", "Name", "Branch", "Email", "Year", "Semester"]]
    for idx, s in enumerate(students, 1):
        data.append([str(idx), s["roll_no"], s["name"], s["branch"],
                     s.get("email", "N/A"),
                     f"Year {s.get('year', 'N/A')}",
                     f"Sem {s.get('semester', 'N/A')}"])
    meta = [f'<b>Total Students:</b> {len(students)}']
    return _build_report(
        db, title="Student Directory", meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "LEFT", "CENTER", "CENTER"],
        filename="student_list.pdf",
    )


# ====================================================================
# SDG 8 — ATTENDANCE CERTIFICATE
# ====================================================================
def export_certificate_pdf(db, student_id, date_from=None, date_to=None,
                           generated_by=None):
    """Generate a verifiable attendance certificate PDF.

    Returns (Response, None) on success or (message, status) on failure.
    """
    import uuid
    import qrcode
    from flask import request

    student = db.students.find_one({"roll_no": student_id})
    if not student:
        return ("Student not found", 404)

    # Date window for attendance % — default: all time
    attendance_all = list(db.attendance.find({"student_id": student_id}))
    sessions_all = list(db.sessions.find({}))
    attendance, err = _filter_records(attendance_all, date_from, date_to)
    if err:
        return (err, 400)
    sessions, _ = _filter_records(sessions_all, date_from, date_to, time_key="start_time")

    total = len(sessions)
    attended = len(attendance)
    pct = round((attended / total) * 100, 2) if total > 0 else 0.0

    # Certificate record
    cert_id = uuid.uuid4().hex[:12].upper()
    verify_url = request.url_root.rstrip("/") + f"/verify_cert/{cert_id}"

    db.certificates.insert_one({
        "cert_id": cert_id,
        "student_id": student_id,
        "student_name": student.get("name", ""),
        "branch": student.get("branch", ""),
        "date_from": date_from or "",
        "date_to": date_to or "",
        "attendance_percentage": pct,
        "sessions_total": total,
        "sessions_attended": attended,
        "issued_at": datetime.now(),
        "issued_by": generated_by or "system",
        "revoked": False,
        "verify_url": verify_url,
    })

    # QR code
    qr = qrcode.make(verify_url)
    qr_buf = io.BytesIO()
    qr.save(qr_buf, format="PNG")
    qr_buf.seek(0)
    qr_img = Image(ImageReader(qr_buf), width=1.2 * inch, height=1.2 * inch)

    # Build PDF
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=0.8 * inch, rightMargin=0.8 * inch,
                            topMargin=0.8 * inch, bottomMargin=0.8 * inch,
                            title="Attendance Certificate")
    styles = _styles()
    info = _college_info(db)
    page_width = A4[0] - 1.6 * inch

    els = []
    els.append(Paragraph(_safe(info["name"]).upper(), styles["college"]))
    els.append(Paragraph(_safe(info["location"]), styles["location"]))
    els.append(Spacer(1, 24))

    title_style = ParagraphStyle(
        "CertTitle", parent=getSampleStyleSheet()["Normal"],
        fontSize=22, alignment=TA_CENTER, textColor=BLACK,
        fontName="Helvetica-Bold", leading=26, spaceAfter=6,
    )
    els.append(Paragraph("CERTIFICATE OF ATTENDANCE", title_style))
    els.append(Spacer(1, 24))

    body_style = ParagraphStyle(
        "CertBody", parent=getSampleStyleSheet()["Normal"],
        fontSize=12, alignment=TA_CENTER, textColor=DARK,
        leading=20, spaceAfter=8,
    )
    els.append(Paragraph("This is to certify that", body_style))
    els.append(Paragraph(
        f'<b><font size="16">{_safe(student.get("name",""))}</font></b>',
        body_style,
    ))
    els.append(Paragraph(
        f'Roll No: <b>{_safe(student.get("roll_no",""))}</b> &nbsp;•&nbsp; '
        f'Branch: <b>{_safe(student.get("branch",""))}</b>',
        body_style,
    ))
    els.append(Spacer(1, 12))
    els.append(Paragraph(
        f'has attended <b>{attended} of {total}</b> sessions '
        f'(<b>{pct}%</b>) during the period '
        f'<b>{_safe(_range_label(date_from, date_to))}</b>.',
        body_style,
    ))
    els.append(Spacer(1, 20))
    els.append(Paragraph(
        f'Certificate ID: <b>{cert_id}</b> &nbsp;•&nbsp; '
        f'Issued: <b>{datetime.now().strftime("%d %b %Y")}</b>',
        body_style,
    ))
    els.append(Spacer(1, 16))

    qr_tbl = Table([[qr_img, Paragraph(
        f'Scan to verify<br/><font size="8" color="#777777">{_safe(verify_url)}</font>',
        ParagraphStyle("qrnote", parent=getSampleStyleSheet()["Normal"],
                       fontSize=10, alignment=TA_LEFT, textColor=DARK, leading=14),
    )]], colWidths=[1.5 * inch, page_width - 1.5 * inch])
    qr_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
    ]))
    els.append(qr_tbl)
    els.append(Spacer(1, 40))

    half = page_width / 2
    sig_tbl = Table([[
        Paragraph("_____________________________<br/><b>Class Incharge</b>", styles["sig_label"]),
        Paragraph("_____________________________<br/><b>Head of Department</b>", styles["sig_label"]),
    ]], colWidths=[half, half])
    sig_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    els.append(sig_tbl)
    els.append(Spacer(1, 14))
    els.extend(_footer(styles, page_width))

    doc.build(els)
    return _send(buf, f"certificate_{student_id}_{cert_id}.pdf")