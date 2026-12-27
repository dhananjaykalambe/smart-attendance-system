# utils/auth.py
# ====================================================================
# AUTHENTICATION DECORATORS
# ====================================================================

from functools import wraps
from flask import session, redirect, url_for, flash, request


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login to access this page", "warning")
            return redirect(url_for("login", redirect=request.url))
        return f(*args, **kwargs)
    return decorated_function


def faculty_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login to access this page", "warning")
            return redirect(url_for("login"))
        if session.get("role") != "faculty":
            flash("Access Denied: Faculty only", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated_function


def student_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login to access this page", "warning")
            return redirect(url_for("login"))
        if session.get("role") != "student":
            flash("Access Denied: Students only", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login to access this page", "warning")
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            flash("Access Denied: Admin only", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated_function