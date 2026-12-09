"""Comprehensive tests for StudyHub Admin Security, Single-Device Login & Admin Login History."""

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta

import pytest
from werkzeug.security import generate_password_hash

from config import Config
from models.admin_session import (
    ADMIN_IDLE_TIMEOUT_SECONDS,
    AdminLoginHistory,
    AdminSession,
    STATUS_LABEL_ACTIVE,
    STATUS_LABEL_EXPIRED,
    STATUS_LABEL_LOGGED_OUT,
    STATUS_LABEL_REPLACED,
)
from models.session import hash_session_token
from utils.database import close_cursor, get_connection, get_cursor


def _csrf_from(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    return match.group(1) if match else None


@pytest.fixture
def admin_sec_app(tmp_path):
    from app import create_app

    saved = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
        'SESSION_IDLE_TIMEOUT_MINUTES': Config.SESSION_IDLE_TIMEOUT_MINUTES,
    }
    db_file = tmp_path / 'admin_security.sqlite'
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(db_file)
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'admin-security-test-secret'
    Config.SESSION_COOKIE_SECURE = False

    conn = sqlite3.connect(str(db_file))
    conn.executescript("""
        CREATE TABLE admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            profile_image TEXT DEFAULT 'default.png',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME DEFAULT NULL,
            reset_token TEXT DEFAULT NULL,
            reset_token_expires_at DATETIME DEFAULT NULL
        );
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            profile_image TEXT DEFAULT 'default.png',
            is_active INTEGER DEFAULT 1,
            is_verified INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME DEFAULT NULL,
            deleted_by_user INTEGER DEFAULT 0,
            deletion_requested_at DATETIME DEFAULT NULL,
            deletion_processed DATETIME DEFAULT NULL
        );
        CREATE TABLE user_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            session_token_hash TEXT NOT NULL,
            device_name TEXT,
            browser_name TEXT,
            operating_system TEXT,
            ip_address TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_activity_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            expires_at DATETIME,
            revoked_at DATETIME,
            logout_at DATETIME,
            status TEXT DEFAULT 'active',
            termination_reason TEXT,
            ended_by_admin INTEGER DEFAULT 0
        );
        CREATE TABLE login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            device_description TEXT,
            browser_name TEXT,
            operating_system TEXT,
            ip_address TEXT,
            login_method TEXT,
            result TEXT DEFAULT 'info',
            failure_reason TEXT,
            related_session_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, code TEXT UNIQUE, description TEXT, icon TEXT,
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            material_id INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE, description TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT, description TEXT, subject_id INTEGER, category_id INTEGER,
            file_name TEXT, file_path TEXT, file_type TEXT, file_size INTEGER DEFAULT 0,
            uploaded_by INTEGER, uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            download_count INTEGER DEFAULT 0, view_count INTEGER DEFAULT 0,
            is_featured INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1
        );
        CREATE TABLE announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT, description TEXT, is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            published_at DATETIME, link TEXT, audience TEXT DEFAULT 'active'
        );
        CREATE TABLE contact_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, email TEXT, subject TEXT, message TEXT,
            is_read INTEGER DEFAULT 0, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE, value TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER, action TEXT, target_type TEXT, target_id INTEGER,
            details TEXT, ip_address TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE failed_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, email_masked TEXT, ip_address TEXT,
            device_description TEXT, failure_category TEXT, rate_limited INTEGER DEFAULT 0,
            attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) VALUES (1, 'Chief Admin', 'admin', 'admin@studyhub.edu', ?)",
        (generate_password_hash('AdminPass#123'),),
    )
    conn.execute(
        "INSERT INTO users (id, name, email, password_hash, is_active) VALUES (1, 'Student One', 'student@studyhub.edu', ?, 1)",
        (generate_password_hash('StudentPass#123'),),
    )
    conn.commit()
    conn.close()

    app = create_app()
    app.config['TESTING'] = True
    try:
        yield app
    finally:
        for k, v in saved.items():
            setattr(Config, k, v)


def _admin_login(client, headers=None, hints=None, confirm_replace=False):
    page = client.get('/admin/login', headers=headers or {})
    csrf = _csrf_from(page.get_data(as_text=True))
    data = {
        'username': 'admin',
        'password': 'AdminPass#123',
        'csrf_token': csrf,
    }
    if hints is not None:
        data['device_hints'] = json.dumps(hints)
    if confirm_replace:
        data['confirm_replace'] = '1'
    return client.post('/admin/login', data=data, headers=headers or {}, follow_redirects=False)


def _set_admin_last_activity(minutes_ago=0, seconds_ago=0):
    target = datetime.now() - timedelta(minutes=minutes_ago, seconds=seconds_ago)
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute(
        "UPDATE admin_sessions SET last_activity_at = ? WHERE admin_id = 1 AND status = 'active'",
        (target,),
    )
    cur.execute(
        "UPDATE admin_login_history SET last_activity_at = ? WHERE admin_id = 1 AND status_code = 'active'",
        (target,),
    )
    conn.commit()
    close_cursor(cur)
    conn.close()


def test_admin_inactivity_timeout_after_180_seconds_and_history_update(admin_sec_app):
    client = admin_sec_app.test_client()
    resp = _admin_login(client)
    assert resp.status_code == 302

    # 1. Protected page succeeds initially and renders warning modal markup
    dash = client.get('/admin/dashboard')
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    assert 'Session Expiring Soon' in html
    assert 'You will be logged out in 30 seconds due to inactivity.' in html
    assert 'Stay Logged In' in html
    assert 'Logout Now' in html
    assert '150 * 1000' in html
    assert '180 * 1000' in html

    # 2. Simulate 185 seconds of genuine inactivity on server
    _set_admin_last_activity(seconds_ago=185)

    expired_resp = client.get('/admin/dashboard', follow_redirects=False)
    assert expired_resp.status_code == 302
    assert '/admin/login' in expired_resp.headers['Location']

    # Session keys are cleared and history is updated to Session Expired
    with client.session_transaction() as sess:
        assert 'admin_id' not in sess
        assert 'admin_session_token' not in sess

    history, _ = AdminLoginHistory.get_for_admin(1)
    assert len(history) == 1
    assert history[0]['session_status'] == STATUS_LABEL_EXPIRED
    assert history[0]['status_code'] == 'expired'
    assert history[0]['logout_at'] is not None


def test_genuine_activity_resets_timer_while_background_requests_do_not(admin_sec_app):
    client = admin_sec_app.test_client()
    assert _admin_login(client).status_code == 302

    # Simulate 140s idle
    _set_admin_last_activity(seconds_ago=140)

    # Background status polling does NOT reset last_activity_at
    status_resp = client.get('/admin/session/status', headers={'X-Admin-Background': '1'})
    assert status_resp.status_code == 200
    payload = status_resp.get_json()
    assert payload['valid'] is True
    assert payload['warning_at_seconds'] == 150
    assert payload['timeout_seconds'] == ADMIN_IDLE_TIMEOUT_SECONDS
    assert payload['idle_seconds'] >= 139

    # Background protected request with X-Admin-Background: 1 also does NOT extend inactivity
    bg_resp = client.get('/admin/users', headers={'X-Admin-Background': '1'})
    assert bg_resp.status_code == 200
    status_after_bg = client.get('/admin/session/status').get_json()
    assert status_after_bg['idle_seconds'] >= 139

    # Genuine heartbeat ("Stay Logged In" / active interaction) DOES reset inactivity
    dash_html = client.get('/admin/dashboard').get_data(as_text=True)
    csrf = _csrf_from(dash_html)
    hb_resp = client.post(
        '/admin/session/heartbeat',
        json={'active': True},
        headers={'X-CSRF-Token': csrf, 'Accept': 'application/json'},
    )
    assert hb_resp.status_code == 200
    hb_data = hb_resp.get_json()
    assert hb_data['valid'] is True
    assert hb_data['idle_seconds'] == 0
    assert hb_data['remaining_seconds'] == 180

    # Advancing another 100s after reset stays valid (not 140 + 100 = 240s)
    _set_admin_last_activity(seconds_ago=100)
    assert client.get('/admin/dashboard').status_code == 200

    # Advancing >= 180s fails even on heartbeat (expired sessions cannot be resurrected)
    _set_admin_last_activity(seconds_ago=185)
    dead_hb = client.post(
        '/admin/session/heartbeat',
        json={'active': True},
        headers={'X-CSRF-Token': csrf, 'Accept': 'application/json'},
    )
    assert dead_hb.status_code == 401
    assert dead_hb.get_json()['reason'] == 'expired'


def test_student_user_sessions_remain_completely_unchanged(admin_sec_app):
    """Normal student sessions must NOT be affected by the 180s admin timeout."""
    student_client = admin_sec_app.test_client()
    raw_token = 'student-regression-token-123'
    conn = get_connection()
    cur = get_cursor(conn)
    stale_user_activity = datetime.now() - timedelta(minutes=5)
    cur.execute(
        """INSERT INTO user_sessions
           (user_id, session_token_hash, device_name, browser_name, operating_system,
            ip_address, created_at, last_activity_at, expires_at, status)
           VALUES (1, ?, 'Android Phone — Chrome', 'Chrome', 'Android', '10.0.0.5', ?, ?, ?, 'active')""",
        (
            hash_session_token(raw_token),
            stale_user_activity,
            stale_user_activity,
            datetime.now() + timedelta(hours=12),
        ),
    )
    conn.commit()
    close_cursor(cur)
    conn.close()

    with student_client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['user_name'] = 'Student One'
        sess['session_token'] = raw_token

    # After 5 minutes (300s > 180s admin timeout), student still stays logged in!
    profile = student_client.get('/profile')
    assert profile.status_code == 200
    profile_html = profile.get_data(as_text=True)
    assert 'sessionRevokedModal' in profile_html
    assert 'adminInactivityModal' not in profile_html

    status = student_client.get('/account/session-status')
    assert status.status_code == 200
    assert status.get_json()['valid'] is True


def test_second_device_admin_login_popup_cancel_and_replace_flow(admin_sec_app):
    device_a = admin_sec_app.test_client()
    device_b = admin_sec_app.test_client()

    headers_a = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0'}
    hints_a = {
        'model': 'ThinkPad X1 Carbon',
        'platform': 'Windows',
        'platformVersion': '15.0.0',
        'mobile': False,
        'fullVersionList': [{'brand': 'Google Chrome', 'version': '130.0.6723.91'}],
    }
    assert _admin_login(device_a, headers=headers_a, hints=hints_a).status_code == 302
    assert device_a.get('/admin/dashboard').status_code == 200

    # Device B submits credentials -> gets conflict modal, NOT logged in
    headers_b = {'User-Agent': 'Mozilla/5.0 (Linux; Android 10; K) Chrome/131.0.0.0 Mobile Safari/537.36'}
    hints_b = {
        'model': 'Samsung Galaxy M35',
        'platform': 'Android',
        'platformVersion': '14.0.0',
        'mobile': True,
        'fullVersionList': [{'brand': 'Google Chrome', 'version': '131.0.6778.100'}],
    }
    conflict_resp = _admin_login(device_b, headers=headers_b, hints=hints_b)
    assert conflict_resp.status_code == 200
    conflict_html = conflict_resp.get_data(as_text=True)
    assert 'Admin Already Logged In' in conflict_html
    assert (
        'Your admin account is currently active on another device. '
        'Do you want to end the previous session and continue logging in on this device?'
    ) in conflict_html
    assert 'Cancel' in conflict_html
    assert 'End Previous Session &amp; Login' in conflict_html
    assert device_b.get('/admin/dashboard', follow_redirects=False).status_code == 302

    # Clicking Cancel preserves Device A and adds no duplicate history records
    csrf_b = _csrf_from(conflict_html)
    cancel_resp = device_b.post(
        '/admin/login',
        data={'csrf_token': csrf_b, 'cancel_replace': '1'},
        headers=headers_b,
        follow_redirects=False,
    )
    assert cancel_resp.status_code == 302
    assert device_b.get('/admin/dashboard', follow_redirects=False).status_code == 302
    assert device_a.get('/admin/dashboard').status_code == 200
    assert AdminSession.count_active_for_admin(1) == 1
    hist_after_cancel, _ = AdminLoginHistory.get_for_admin(1)
    assert len(hist_after_cancel) == 1
    assert hist_after_cancel[0]['session_status'] == STATUS_LABEL_ACTIVE

    # Re-trigger conflict on Device B and confirm replacement
    conflict_resp_2 = _admin_login(device_b, headers=headers_b, hints=hints_b)
    assert conflict_resp_2.status_code == 200
    csrf_b2 = _csrf_from(conflict_resp_2.get_data(as_text=True))
    replace_resp = device_b.post(
        '/admin/login',
        data={'csrf_token': csrf_b2, 'confirm_replace': '1'},
        headers=headers_b,
        follow_redirects=False,
    )
    assert replace_resp.status_code == 302
    assert '/admin/dashboard' in replace_resp.headers['Location']
    assert device_b.get('/admin/dashboard').status_code == 200
    assert AdminSession.count_active_for_admin(1) == 1

    # Device A's next protected request is denied with exact message
    denied_a = device_a.get('/admin/users', follow_redirects=True)
    assert '/admin/login' in denied_a.request.path
    assert (
        'Your admin session was ended because your account was logged in on another device.'
    ) in denied_a.get_data(as_text=True)

    # Admin Login History reflects both devices truthfully
    history_page = device_b.get('/admin/login-history')
    assert history_page.status_code == 200
    hist_html = history_page.get_data(as_text=True)
    assert 'Samsung Galaxy M35' in hist_html
    assert 'ThinkPad X1 Carbon' in hist_html
    assert 'Currently Active' in hist_html
    assert 'Replaced by Another Device' in hist_html
    assert 'Current Device' in hist_html
    assert 'Laptop' in hist_html
    assert 'Mobile' in hist_html

    history_rows, total = AdminLoginHistory.get_for_admin(1)
    assert total == 2
    assert history_rows[0]['session_status'] == STATUS_LABEL_ACTIVE
    assert history_rows[0]['device_model'] == 'Samsung Galaxy M35'
    assert history_rows[1]['session_status'] == STATUS_LABEL_REPLACED
    assert history_rows[1]['device_model'] == 'ThinkPad X1 Carbon'
    assert history_rows[1]['logout_at'] is not None


def test_manual_admin_logout_updates_history_and_concurrent_logins_keep_one_active(admin_sec_app):
    client = admin_sec_app.test_client()
    assert _admin_login(client).status_code == 302

    dash_html = client.get('/admin/dashboard').get_data(as_text=True)
    csrf = _csrf_from(dash_html)
    logout_resp = client.post('/admin/logout', data={'csrf_token': csrf}, follow_redirects=False)
    assert logout_resp.status_code == 302
    assert client.get('/admin/dashboard', follow_redirects=False).status_code == 302

    rows, _ = AdminLoginHistory.get_for_admin(1)
    assert len(rows) == 1
    assert rows[0]['session_status'] == STATUS_LABEL_LOGGED_OUT
    assert rows[0]['logout_at'] is not None

    # Concurrent login attempts under threads must never produce > 1 active row
    results = []
    errors = []
    barrier = threading.Barrier(4)

    def worker(idx):
        try:
            barrier.wait(timeout=5)
            res = AdminSession.create_or_replace(
                1,
                {
                    'device_name': f'Worker-{idx}',
                    'device_type': 'Desktop',
                    'operating_system': 'Linux',
                    'browser_name': 'Chrome',
                },
                f'10.0.0.{idx + 10}',
                replace_existing=True,
            )
            results.append(res)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(results) == 4
    assert AdminSession.count_active_for_admin(1) == 1
