# utils/pdf_export.py
# ====================================================================
# PDF EXPORT — Production Hardened
# Fixes vs original:
#   • Percentage math bug (3000%) fixed
#   • UTC → IST for all times
#   • HTML escaping (xml.sax.saxutils.escape)
#   • Returns (msg, 404) when record missing (not plain string)
# ====================================================================

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as xml_escape
import io
from flask import send_file, session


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
        return dt + timedelta(hours=5, minutes=30)
    except Exception:
        return dt


def _fmt_time(dt, fmt="%I:%M %p"):
    d = _utc_to_ist(dt)
    return d.strftime(fmt) if d else "N/A"


def _fmt_date(dt, fmt="%d %b %Y"):
    d = _utc_to_ist(dt)
    return d.strftime(fmt) if d else "N/A"


def _safe(text):
    if text is None:
        return ""
    return xml_escape(str(text))


# ====================================================================
# COLORS
# ====================================================================
BLACK = colors.black
DARK = colors.HexColor('#1a1a1a')
GRAY_DARK = colors.HexColor('#333333')
GRAY = colors.HexColor('#555555')
GRAY_MID = colors.HexColor('#777777')
GRAY_FAINT = colors.HexColor('#cccccc')
GRAY_ROW = colors.HexColor('#f2f2f2')
WHITE = colors.white


# ====================================================================
# HELPERS
# ====================================================================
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
        f'&nbsp;•&nbsp; Smart Attendance System',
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
# EXPORTS
# ====================================================================
def export_attendance_report(session_id, db):
    session_data = db.sessions.find_one({"session_id": session_id})
    if not session_data:
        return ("Session not found", 404)

    records = list(db.attendance.find({"session_id": session_id}).sort("time", 1))
    data = [["#", "Roll No", "Name", "Branch", "Time (IST)", "IP Address"]]
    for idx, r in enumerate(records, 1):
        st = db.students.find_one({"roll_no": r["student_id"]})
        data.append([
            str(idx),
            r["student_id"],
            st["name"] if st else "Unknown",
            st["branch"] if st else "-",
            _fmt_time(r.get("time"), "%d-%m-%Y %I:%M %p"),
            r.get("ip_address", "N/A"),
        ])

    meta = [
        f'<b>Session ID:</b> {_safe(session_id)}   •   '
        f'<b>Subject:</b> {_safe(session_data.get("subject", ""))}   •   '
        f'<b>Date:</b> {_fmt_date(session_data.get("start_time"))}',
        f'<b>Start Time:</b> {_fmt_time(session_data.get("start_time"))}   •   '
        f'<b>Duration:</b> {session_data.get("duration", "N/A")} min   •   '
        f'<b>Total Present:</b> {len(records)}',
    ]
    return _build_report(
        db,
        title=f'Attendance Report — {session_data.get("subject", "")}',
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER"],
        filename=f'attendance_{session_id}.pdf',
    )


def export_student_report(roll_no, db):
    student = db.students.find_one({"roll_no": roll_no})
    if not student:
        return ("Student not found", 404)

    attendance = list(db.attendance.find({"student_id": roll_no}))
    all_sessions = list(db.sessions.find({}))

    subject_stats = {}
    for s in all_sessions:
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
        data.append([
            str(idx), subj, str(d["attended"]), str(d["total"]),
            f"{d['percentage']}%", status,
        ])
    data.append(["", "OVERALL", str(total_attended), str(total_possible), f"{overall}%", "—"])

    meta = [
        f'<b>Name:</b> {_safe(student.get("name", ""))}   •   '
        f'<b>Roll No:</b> {_safe(student.get("roll_no", ""))}   •   '
        f'<b>Branch:</b> {_safe(student.get("branch", ""))}',
        f'<b>Overall Attendance:</b> {overall}%   •   '
        f'<b>Classes Attended:</b> {total_attended} / {total_possible}',
    ]
    return _build_report(
        db, title="Student Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename=f"student_{roll_no}_report.pdf",
        landscape_mode=False,
    )


def export_all_students_report(db):
    students = list(db.students.find({}).sort("roll_no", 1))
    all_sessions = list(db.sessions.find({}))

    totals = {}
    for s in all_sessions:
        subj = s.get("subject")
        totals[subj] = totals.get(subj, 0) + 1

    data = [["#", "Roll No", "Name", "Branch", "Attended", "Total", "Overall %", "Performance"]]
    for idx, st in enumerate(students, 1):
        att = 0
        pos = 0
        for subj, t in totals.items():
            att += db.attendance.count_documents(
                {"student_id": st["roll_no"], "subject": subj}
            )
            pos += t
        overall = round((att / pos) * 100, 2) if pos else 0
        perf = "Excellent" if overall >= 85 else ("Good" if overall >= 75 else "Needs Improvement")
        data.append([
            str(idx), st["roll_no"], st["name"], st["branch"],
            str(att), str(pos), f"{overall}%", perf,
        ])

    meta = [
        f'<b>Total Students:</b> {len(students)}   •   '
        f'<b>Total Sessions:</b> {len(all_sessions)}',
    ]
    return _build_report(
        db, title="Complete Student Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename="all_students_report.pdf",
    )


def export_subject_report(subject, db):
    sessions_list = list(db.sessions.find({"subject": subject}))
    students = list(db.students.find({}).sort("roll_no", 1))

    data = [["#", "Roll No", "Name", "Branch", "Attended", "Total", "Percentage", "Status"]]
    for idx, st in enumerate(students, 1):
        att = db.attendance.count_documents(
            {"student_id": st["roll_no"], "subject": subject}
        )
        pct = round((att / len(sessions_list)) * 100, 2) if sessions_list else 0
        status = "Good" if pct >= 85 else ("Average" if pct >= 75 else "Low")
        data.append([
            str(idx), st["roll_no"], st["name"], st["branch"],
            str(att), str(len(sessions_list)), f"{pct}%", status,
        ])

    meta = [
        f'<b>Subject:</b> {_safe(subject)}   •   '
        f'<b>Total Sessions:</b> {len(sessions_list)}   •   '
        f'<b>Total Students:</b> {len(students)}',
    ]
    return _build_report(
        db, title=f"Subject Report — {subject}",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename=f"{subject}_report.pdf",
    )


def export_overall_report(db):
    """FIXED: percentage = attended / (sessions × total_students)"""
    subjects = ["CNS", "RM", "M.Com", "OE-2", "SFT", "SEM"]
    total_students = db.students.count_documents({})

    data = [["#", "Subject", "Sessions", "Attendance Records", "Avg %", "Performance"]]
    for idx, subj in enumerate(subjects, 1):
        sc = db.sessions.count_documents({"subject": subj})
        ac = db.attendance.count_documents({"subject": subj})
        if sc > 0 and total_students > 0:
            pct = round((ac / (sc * total_students)) * 100, 2)
        else:
            pct = 0.0
        perf = "Good" if pct >= 85 else ("Average" if pct >= 75 else "Low")
        data.append([
            str(idx), subj, str(sc), str(ac), f"{pct}%", perf,
        ])

    meta = [
        f'<b>Total Students:</b> {total_students}   •   '
        f'<b>Total Sessions:</b> {db.sessions.count_documents({})}   •   '
        f'<b>Subjects:</b> {len(subjects)}',
    ]
    return _build_report(
        db, title="Overall Attendance Report",
        meta_lines=meta, data=data,
        align_map=["CENTER", "LEFT", "CENTER", "CENTER", "CENTER", "CENTER"],
        filename="overall_report.pdf",
        landscape_mode=False,
    )


def export_all_attendance_report(session, db):
    if session.get("role") == "student":
        records = list(db.attendance.find(
            {"student_id": session["user_id"]}
        ).sort("time", -1))
    else:
        records = list(db.attendance.find({}).sort("time", -1))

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

    meta = [f'<b>Total Records:</b> {len(records)}']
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
        data.append([
            str(idx), f["faculty_id"], f["name"],
            f.get("email", "N/A"), f.get("department", ""),
            _fmt_date(f.get("created_at"), "%d-%m-%Y"),
        ])
    meta = [f'<b>Total Faculty Members:</b> {len(faculties)}']
    return _build_report(
        db, title="Faculty Directory",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "LEFT", "CENTER", "CENTER"],
        filename="faculty_list.pdf",
    )


def export_students_directory(db):
    students = list(db.students.find({}).sort("roll_no", 1))
    data = [["#", "Roll No", "Name", "Branch", "Email", "Year", "Semester"]]
    for idx, s in enumerate(students, 1):
        data.append([
            str(idx), s["roll_no"], s["name"], s["branch"],
            s.get("email", "N/A"),
            f"Year {s.get('year', 'N/A')}",
            f"Sem {s.get('semester', 'N/A')}",
        ])
    meta = [f'<b>Total Students:</b> {len(students)}']
    return _build_report(
        db, title="Student Directory",
        meta_lines=meta, data=data,
        align_map=["CENTER", "CENTER", "LEFT", "CENTER", "LEFT", "CENTER", "CENTER"],
        filename="student_list.pdf",
    )