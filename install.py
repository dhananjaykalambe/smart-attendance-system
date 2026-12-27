# Run once inside your project folder:  python install.py
import os
import re
import shutil

def patch(path, change):
    if not os.path.exists(path):
        raise SystemExit(f"NOT FOUND: {path}. Put install.py in your project folder.")
    with open(path, encoding='utf-8-sig', newline='') as f:
        old = f.read()
    newline = '\r\n' if '\r\n' in old else '\n'
    new = change(old.replace('\r\n', '\n')).replace('\n', newline)
    if new != old:
        if not os.path.exists(path + '.bak'):
            shutil.copy(path, path + '.bak')
        with open(path, 'w', encoding='utf-8', newline='') as f:
            f.write(new)

def check(ok, name):
    print(('OK      ' if ok else 'SKIPPED ') + name)

MARK = '''    # Every QR must carry a valid signature (camera app or in-app scanner)
    if qr_data:
        params = parse_qs(urlparse(qr_data).query)
        session_id = params.get('session_id', [None])[0]
        qr_timestamp = params.get('t', [None])[0]
        qr_hash = params.get('h', [None])[0]

    try:
        valid = bool(session_id and qr_timestamp and qr_hash
                     and verify_qr_hash(session_id, qr_timestamp, qr_hash))
        age = int(datetime.now().timestamp()) - int(qr_timestamp or 0)
    except Exception as e:
        app.logger.error(f"QR validation error: {e}")
        valid, age = False, 0

    if not valid:
        return render_template("message.html", title="Invalid QR Code",
                               message="Please scan a valid QR code.", type="error")

    # A link opened from the camera app expires quickly
    if not qr_data and age > settings.get("qr_expiry_seconds", 60):
        return render_template("message.html", title="QR Code Expired",
                               message="Please scan the QR code again.", type="error")

'''

def change_app(text):
    if 'register_blueprint(sdg)' not in text:
        key = 'if __name__ == "__main__":'
        ok = key in text
        text = text.replace(key, 'from features import sdg\napp.register_blueprint(sdg)\n\n' + key, 1)
        check(ok, 'add new features')

    a = text.find('    # Case 1: Direct QR scan')
    b = text.find('    if not session_id:', a)
    if 'Every QR must carry' not in text:
        ok = a != -1 and b != -1
        if ok:
            text = text[:a] + MARK + text[b:]
        check(ok, 'fix fake attendance using only the session ID')

    key = '    return export_student_report(roll_no, db)'
    guard = ("    if session.get('role') == 'student' and roll_no != session['user_id']:\n"
             "        flash('Access denied', 'error')\n"
             "        return redirect(url_for('attendance'))\n")
    if guard not in text:
        check(key in text, "stop students downloading others' reports")
        text = text.replace(key, guard + key, 1)
    return text

def change_login(text):
    text = re.sub(r'\s*<div class="demo-credentials">.*?</div>', '', text, flags=re.S)
    text = text.replace('Password (faculty123)', 'Password').replace('Password (admin123)', 'Password')
    check('faculty123' not in text, 'remove passwords from login page')
    return text

patch('app.py', change_app)
patch(os.path.join('templates', 'login.html'), change_login)
print('Done. Now run: python app.py')
