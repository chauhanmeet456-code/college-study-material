"""Tests for durable B2 deletion retry queue and Admin desktop push notifications."""

from datetime import datetime, timedelta
import json
import re
import sqlite3
import threading
import time

import pytest
from werkzeug.security import generate_password_hash

from config import Config
from models.material import Material
from models.push_subscription import (
    AdminNotification,
    AdminPushPreference,
    PushSubscription,
)
from models.storage_deletion import (
    StorageDeletionQueue,
    ensure_storage_deletion_table,
)
from models.subject import Subject
from utils.database import close_cursor, get_connection, get_cursor
from utils.storage import B2StorageError
import utils.web_push as web_push


def _csrf_from(html):
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if m:
        return m.group(1)
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    return m.group(1) if m else None


def _sub_payload(tag):
    return {
        'endpoint': f'https://push.example.test/v1/send/{tag}',
        'keys': {
            'p256dh': 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8',
            'auth': 'tBHItJI5svbpez7KI4CCXg',
        },
    }


@pytest.fixture
def retry_and_admin_app(tmp_path, monkeypatch):
    from app import create_app

    saved = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
        'VAPID_PUBLIC_KEY': Config.VAPID_PUBLIC_KEY,
        'VAPID_PRIVATE_KEY': Config.VAPID_PRIVATE_KEY,
        'VAPID_CLAIM_EMAIL': Config.VAPID_CLAIM_EMAIL,
        'PUSH_RATE_LIMIT_PER_HOUR': Config.PUSH_RATE_LIMIT_PER_HOUR,
        'ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS': Config.ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS,
        'STORAGE_DELETE_MAX_ATTEMPTS': Config.STORAGE_DELETE_MAX_ATTEMPTS,
        'STORAGE_DELETE_RETRY_BASE_SECONDS': Config.STORAGE_DELETE_RETRY_BASE_SECONDS,
        'STORAGE_DELETE_RETRY_MAX_SECONDS': Config.STORAGE_DELETE_RETRY_MAX_SECONDS,
        'GMAIL_CLIENT_ID': Config.GMAIL_CLIENT_ID,
        'GMAIL_CLIENT_SECRET': Config.GMAIL_CLIENT_SECRET,
        'GMAIL_REFRESH_TOKEN': Config.GMAIL_REFRESH_TOKEN,
        'GMAIL_SENDER_EMAIL': Config.GMAIL_SENDER_EMAIL,
    }
    db_file = tmp_path / 'b2_admin_push.sqlite'
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(db_file)
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'b2-admin-push-test-secret'
    Config.SESSION_COOKIE_SECURE = False
    Config.VAPID_PUBLIC_KEY = 'BFakePublicVapidKeyForTests_0123456789ABCDEF'
    Config.VAPID_PRIVATE_KEY = 'fake-test-private-key-never-real'
    Config.VAPID_CLAIM_EMAIL = 'mailto:alerts@studyhub.test'
    Config.PUSH_RATE_LIMIT_PER_HOUR = 100
    Config.ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS = 60
    Config.STORAGE_DELETE_MAX_ATTEMPTS = 3
    Config.STORAGE_DELETE_RETRY_BASE_SECONDS = 10
    Config.STORAGE_DELETE_RETRY_MAX_SECONDS = 30
    Config.GMAIL_CLIENT_ID = ''
    Config.GMAIL_CLIENT_SECRET = ''
    Config.GMAIL_REFRESH_TOKEN = ''
    Config.GMAIL_SENDER_EMAIL = ''

    conn = sqlite3.connect(str(db_file))
    conn.executescript("""
        CREATE TABLE admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, profile_image TEXT DEFAULT 'default.png',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP, last_login DATETIME DEFAULT NULL,
            reset_token TEXT DEFAULT NULL, reset_token_expires_at DATETIME DEFAULT NULL
        );
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, profile_image TEXT DEFAULT 'default.png', is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP, last_login DATETIME DEFAULT NULL,
            deleted_by_user INTEGER DEFAULT 0, deletion_requested_at DATETIME DEFAULT NULL,
            deletion_processed DATETIME DEFAULT NULL
        );
        CREATE TABLE user_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, session_token_hash TEXT NOT NULL,
            device_name TEXT, browser_name TEXT, operating_system TEXT, ip_address TEXT, created_at DATETIME,
            last_activity_at DATETIME, expires_at DATETIME, status TEXT DEFAULT 'active',
            termination_reason TEXT, ended_by_admin INTEGER DEFAULT 0
        );
        CREATE TABLE login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, event_type TEXT,
            device_description TEXT, ip_address TEXT, login_method TEXT, result TEXT,
            failure_reason TEXT, related_session_id INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, description TEXT);
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, code TEXT UNIQUE NOT NULL,
            description TEXT, icon TEXT DEFAULT 'fa-book', is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT,
            subject_id INTEGER NOT NULL, category_id INTEGER NOT NULL, file_name TEXT NOT NULL,
            file_path TEXT NOT NULL, file_type TEXT, file_size INTEGER DEFAULT 0, uploaded_by INTEGER DEFAULT NULL,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            download_count INTEGER DEFAULT 0, view_count INTEGER DEFAULT 0, is_featured INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, material_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE contact_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT NOT NULL,
            subject TEXT NOT NULL, message TEXT NOT NULL, is_read INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT,
            is_active INTEGER DEFAULT 1, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, value TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE guest_views (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, material_id INTEGER, viewed_at DATETIME DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE guest_downloads (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, material_id INTEGER);
        CREATE TABLE user_oauth_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, provider_subject_hash TEXT NOT NULL,
            user_id INTEGER NOT NULL, linked_at DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE(provider, provider_subject_hash)
        );
        CREATE TABLE admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id INTEGER, action TEXT,
            target_type TEXT, target_id INTEGER, details TEXT, ip_address TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE failed_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, email_masked TEXT,
            ip_address TEXT, device_description TEXT, failure_category TEXT,
            rate_limited INTEGER DEFAULT 0, attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) VALUES (1, 'Chief Admin', 'admin1', 'admin1@studyhub.test', ?)",
        (generate_password_hash('AdminPass123!'),),
    )
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) VALUES (2, 'Second Admin', 'admin2', 'admin2@studyhub.test', ?)",
        (generate_password_hash('AdminPass123!'),),
    )
    conn.execute(
        "INSERT INTO users (id, name, email, password_hash, is_active) VALUES (1, 'Priya Patel', 'priya@studyhub.test', ?, 1)",
        (generate_password_hash('StudentPass123!'),),
    )
    conn.execute(
        "INSERT INTO users (id, name, email, password_hash, is_active) VALUES (2, 'Rohan Shah', 'rohan@studyhub.test', ?, 1)",
        (generate_password_hash('StudentPass123!'),),
    )
    conn.execute("INSERT INTO categories (id, name) VALUES (1, 'Notes'), (2, 'Book')")
    conn.commit()
    conn.close()

    class FakeStorage:
        def __init__(self):
            self.is_configured = True
            self.objects = set()
            self.deleted_calls = []
            self.fail_keys = set()
            self.lock = threading.Lock()
            self.delay = 0.0

        def delete_object_versions(self, key):
            if self.delay:
                time.sleep(self.delay)
            with self.lock:
                self.deleted_calls.append(key)
                if key in self.fail_keys:
                    raise B2StorageError(f'Transient B2 error for {key}')
                self.objects.discard(key)

    fake_storage = FakeStorage()
    monkeypatch.setattr('models.storage_deletion.get_storage', lambda: fake_storage)
    monkeypatch.setattr('utils.notification_worker.get_storage', lambda: fake_storage)
    monkeypatch.setattr('routes.admin.get_storage', lambda: fake_storage)

    sent_pushes = []
    push_lock = threading.Lock()

    def _fake_webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl=0):
        with push_lock:
            sent_pushes.append({
                'endpoint': subscription_info['endpoint'],
                'data': json.loads(data),
            })

    monkeypatch.setattr('pywebpush.webpush', _fake_webpush)
    web_push.reset_rate_limiter()

    app = create_app()
    app.config['TESTING'] = True
    app.config['__fake_storage'] = fake_storage
    app.config['__sent_pushes'] = sent_pushes
    try:
        yield app
    finally:
        web_push.reset_rate_limiter()
        for k, v in saved.items():
            setattr(Config, k, v)


def _admin_login(client, username='admin1'):
    page = client.get('/admin/login')
    csrf = _csrf_from(page.get_data(as_text=True))
    res = client.post(
        '/admin/login',
        data={
            'username': username,
            'password': 'AdminPass123!',
            'csrf_token': csrf,
            'confirm_replace': '1',
        },
        follow_redirects=False,
    )
    assert res.status_code == 302
    dash = client.get('/admin/dashboard')
    assert dash.status_code == 200
    return _csrf_from(dash.get_data(as_text=True))


def _insert_material(subject_id, title, b2_object_key):
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute(
        "INSERT INTO materials (title, description, subject_id, category_id, file_name, file_path, file_type, file_size, is_active) "
        "VALUES (?, 'desc', ?, 1, 'doc.pdf', ?, 'pdf', 100, 1)",
        (title, subject_id, f'b2://{b2_object_key}'),
    )
    conn.commit()
    mid = cur.lastrowid
    close_cursor(cur)
    conn.close()
    return mid


def _queue_rows():
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute("SELECT * FROM pending_storage_deletions ORDER BY id ASC")
    rows = [dict(r) for r in cur.fetchall()]
    close_cursor(cur)
    conn.close()
    return rows


def test_subject_deletion_deletes_unshared_b2_files_and_protects_shared(retry_and_admin_app):
    storage = retry_and_admin_app.config['__fake_storage']
    storage.objects.update({
        'materials/u1/only_s1.pdf',
        'materials/u2/only_s1_b.pdf',
        'materials/shared/common.pdf',
    })

    s1 = Subject.create('Networks', 'NET101', 'Networks')
    s2 = Subject.create('Security', 'SEC102', 'Security')
    _insert_material(s1, 'S1 Exclusive A', 'materials/u1/only_s1.pdf')
    _insert_material(s1, 'S1 Exclusive B', 'materials/u2/only_s1_b.pdf')
    _insert_material(s1, 'Shared In S1', 'materials/shared/common.pdf')
    _insert_material(s2, 'Shared In S2', 'materials/shared/common.pdf')

    client = retry_and_admin_app.test_client()
    csrf = _admin_login(client)

    resp = client.post(
        f'/admin/subjects/delete/{s1}',
        data={'csrf_token': csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 302

    # Unshared files deleted from B2; shared file kept in B2 + DB; queue emptied
    assert 'materials/u1/only_s1.pdf' not in storage.objects
    assert 'materials/u2/only_s1_b.pdf' not in storage.objects
    assert 'materials/shared/common.pdf' in storage.objects
    assert _queue_rows() == []

    # Deleting second subject removes the formerly shared file cleanly
    resp2 = client.post(
        f'/admin/subjects/delete/{s2}',
        data={'csrf_token': csrf},
        follow_redirects=False,
    )
    assert resp2.status_code == 302
    assert 'materials/shared/common.pdf' not in storage.objects
    assert _queue_rows() == []


def test_b2_failure_backoff_retries_exhaustion_admin_alert_and_manual_recovery(retry_and_admin_app):
    from utils.notification_worker import run_worker

    storage = retry_and_admin_app.config['__fake_storage']
    pushes = retry_and_admin_app.config['__sent_pushes']
    storage.objects.add('materials/retry/doc.pdf')
    storage.fail_keys.add('materials/retry/doc.pdf')

    admin_client = retry_and_admin_app.test_client()
    csrf = _admin_login(admin_client, 'admin1')
    admin_client.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': csrf},
        json={'subscription': _sub_payload('admin-laptop')},
    )

    s_id = Subject.create('Cloud Systems', 'CLD301', 'Cloud')
    _insert_material(s_id, 'Cloud Doc', 'materials/retry/doc.pdf')

    # Delete subject during temporary B2 outage -> DB committed, queue entry retained
    resp = admin_client.post(
        f'/admin/subjects/delete/{s_id}',
        data={'csrf_token': csrf},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert 'Backblaze B2 Cleanup Queue' in resp.get_data(as_text=True)

    rows = _queue_rows()
    assert len(rows) == 1
    assert rows[0]['status'] == 'failed'
    assert rows[0]['attempt'] == 1
    assert rows[0]['retryable'] == 1
    assert rows[0]['next_attempt_at'] is not None

    # Attempting worker sweep before backoff elapsed must NOT call B2 yet
    calls_before = len(storage.deleted_calls)
    run_worker(once=True)
    assert len(storage.deleted_calls) == calls_before

    # Fast-forward backoff twice until max_attempts (3) is exhausted
    for expected_attempt in (2, 3):
        conn = get_connection()
        cur = get_cursor(conn)
        cur.execute(
            "UPDATE pending_storage_deletions SET next_attempt_at = ? WHERE id = ?",
            (datetime.now() - timedelta(seconds=5), rows[0]['id']),
        )
        conn.commit()
        close_cursor(cur)
        conn.close()
        run_worker(once=True)
        rows = _queue_rows()
        assert rows[0]['attempt'] == expected_attempt

    assert rows[0]['status'] == 'exhausted'
    assert rows[0]['retryable'] == 0

    # Admin failure alert sent once (at attempt 2), not spammed on exhaustion
    failure_pushes = [p for p in pushes if 'Failure' in p['data']['title']]
    assert len(failure_pushes) == 1

    # Now B2 recovers; manual admin Retry button completes cleanup & notifies Admin
    storage.fail_keys.clear()
    pushes.clear()
    retry_resp = admin_client.post(
        '/admin/storage-cleanup/retry',
        data={'csrf_token': csrf, 'next': '/admin/subjects'},
        follow_redirects=True,
    )
    assert retry_resp.status_code == 200
    assert _queue_rows() == []
    assert 'materials/retry/doc.pdf' not in storage.objects
    assert any('Cleanup Completed' in p['data']['title'] for p in pushes)


def test_duplicate_enqueue_and_concurrent_workers_process_once(retry_and_admin_app):
    storage = retry_and_admin_app.config['__fake_storage']
    storage.delay = 0.05
    items = [
        ('materials/conc/a.pdf', 'b2://materials/conc/a.pdf'),
        ('materials/conc/b.pdf', 'b2://materials/conc/b.pdf'),
    ]
    conn = get_connection()
    try:
        StorageDeletionQueue.enqueue_items(conn, items, source_type='subject', source_id=99)
        StorageDeletionQueue.enqueue_items(conn, items, source_type='subject', source_id=99)
        conn.commit()
    finally:
        conn.close()

    # UNIQUE(object_key) prevents duplicates
    assert len(_queue_rows()) == 2

    results = []
    barrier = threading.Barrier(2)

    def _worker():
        barrier.wait()
        results.append(StorageDeletionQueue.process_pending(limit=10))

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(storage.deleted_calls) == ['materials/conc/a.pdf', 'materials/conc/b.pdf']
    assert sum(r['deleted'] for r in results) == 2
    assert _queue_rows() == []


def test_storage_deletion_postgres_dialect_sql_generation(monkeypatch):
    executed = []

    class FakePgCursor:
        def execute(self, query, params=None):
            executed.append((query, params))

        def fetchone(self):
            return None

        def fetchall(self):
            return []

        def close(self):
            pass

    class FakePgConn:
        def execute(self, query, params=None):
            executed.append((query, params))
            return FakePgCursor()

        def cursor(self):
            return FakePgCursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    fake_conn = FakePgConn()
    monkeypatch.setattr('utils.database._has_table', lambda *_args: False)
    monkeypatch.setattr('utils.database._dialect', lambda *_args: 'postgres')

    changed = ensure_storage_deletion_table(fake_conn, 'postgres')
    assert changed is True
    assert any('id SERIAL PRIMARY KEY' in q for q, _ in executed)
    assert any('CREATE INDEX IF NOT EXISTS' in q for q, _ in executed)


def test_admin_push_events_preferences_multi_device_and_auth_protection(retry_and_admin_app):
    pushes = retry_and_admin_app.config['__sent_pushes']

    # Unsubscribed admin device excluded; Admin 1 subscribes 2 laptop/desktop devices; Admin 2 subscribes 1 device
    a1_laptop = retry_and_admin_app.test_client()
    csrf1 = _admin_login(a1_laptop, 'admin1')
    a1_laptop.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': csrf1},
        json={'subscription': _sub_payload('admin1-laptop')},
    )
    a1_laptop.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': csrf1},
        json={'subscription': _sub_payload('admin1-desktop')},
    )

    a2_client = retry_and_admin_app.test_client()
    csrf2 = _admin_login(a2_client, 'admin2')
    a2_client.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': csrf2},
        json={'subscription': _sub_payload('admin2-desktop')},
    )

    # Also subscribe a normal student — must NEVER receive admin event pushes
    student_client = retry_and_admin_app.test_client()
    s_home = student_client.get('/')
    s_csrf = _csrf_from(s_home.get_data(as_text=True))
    student_client.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': s_csrf},
        json={'subscription': _sub_payload('student-phone')},
    )

    # 1. Failed student login must NOT notify Admin
    pushes.clear()
    login_page = student_client.get('/login')
    l_csrf = _csrf_from(login_page.get_data(as_text=True))
    student_client.post(
        '/login',
        data={'csrf_token': l_csrf, 'email': 'priya@studyhub.test', 'password': 'WrongPassword!'},
    )
    assert pushes == []

    # 2. Successful student login notifies all 3 Admin devices with privacy-safe payload
    with student_client.session_transaction() as sess:
        sess['pending_login_email'] = 'priya@studyhub.test'
        sess['login_verified_user_id'] = 1
        sess['verified_login_method'] = 'password_otp'
    # Call auth._complete_login in request context
    with retry_and_admin_app.test_request_context('/verify-otp', method='POST'):
        from routes.auth import _complete_login
        _complete_login({'id': 1, 'name': 'Priya Patel', 'email': 'priya@studyhub.test'})

    assert len(pushes) == 3
    for p in pushes:
        assert p['endpoint'].startswith('https://push.example.test/v1/send/admin')
        assert p['data']['title'] == 'Student Signed In'
        assert p['data']['url'] == '/admin/user-security'
        assert 'priya@studyhub.test' not in p['data']['body']

    # Immediate repeat login for same user is cooled down
    pushes.clear()
    with retry_and_admin_app.test_request_context('/verify-otp', method='POST'):
        from routes.auth import _complete_login
        _complete_login({'id': 1, 'name': 'Priya Patel', 'email': 'priya@studyhub.test'})
    assert pushes == []

    # 3. Admin 1 disables user_login preference; Admin 2 still receives for Rohan
    pref_res = a1_laptop.post(
        '/admin/api/push/preferences',
        headers={'X-CSRF-Token': csrf1},
        json={'preferences': {'notify_user_logins': False}},
    )
    assert pref_res.status_code == 200
    assert pref_res.get_json()['preferences']['notify_user_logins'] is False

    pushes.clear()
    with retry_and_admin_app.test_request_context('/verify-otp', method='POST'):
        from routes.auth import _complete_login
        _complete_login({'id': 2, 'name': 'Rohan Shah', 'email': 'rohan@studyhub.test'})
    assert [p['endpoint'] for p in pushes] == ['https://push.example.test/v1/send/admin2-desktop']

    # 4. New Contact Message notifies Admin without leaking email or message body
    pushes.clear()
    c_page = student_client.get('/contact')
    c_csrf = _csrf_from(c_page.get_data(as_text=True))
    student_client.post(
        '/contact',
        data={
            'csrf_token': c_csrf,
            'name': 'Visitor Test',
            'email': 'secret.visitor@example.com',
            'subject': 'Syllabus Clarification',
            'message': 'PRIVATE_BODY_SHOULD_NOT_BE_IN_PUSH',
        },
    )
    assert len(pushes) == 3
    for p in pushes:
        assert p['data']['title'] == 'New Contact Message'
        assert p['data']['url'].startswith('/admin/messages/')
        assert 'secret.visitor@example.com' not in json.dumps(p['data'])
        assert 'PRIVATE_BODY_SHOULD_NOT_BE_IN_PUSH' not in json.dumps(p['data'])

    # 5. Admin logout preserves auth wall on notification target URLs
    target_url = pushes[0]['data']['url']
    a1_laptop.post('/admin/logout', data={'csrf_token': csrf1}, follow_redirects=False)
    for protected in (target_url, '/admin/users', '/admin/user-security', '/admin/subjects'):
        denied = a1_laptop.get(protected, follow_redirects=False)
        assert denied.status_code == 302
        assert '/admin/login' in denied.headers['Location']
    api_denied = a1_laptop.get('/admin/api/push/config')
    assert api_denied.status_code == 401

    # 6. Admin in-app history contains events
    notes, unread = AdminNotification.get_for_admin(2, limit=20)
    assert unread >= 2
    assert any(n['title'] == 'New Contact Message' for n in notes)


def test_admin_background_polling_does_not_extend_three_minute_timeout(retry_and_admin_app):
    client = retry_and_admin_app.test_client()
    _admin_login(client, 'admin1')
    with client.session_transaction() as sess:
        sess_id = sess['admin_session_id']

    near_expiry = datetime.now() - timedelta(seconds=175)
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute(
        "UPDATE admin_sessions SET last_activity_at = ? WHERE id = ?",
        (near_expiry, sess_id),
    )
    conn.commit()
    close_cursor(cur)
    conn.close()

    # Background push config + notifications polls do NOT extend last_activity_at
    assert client.get('/admin/api/push/config', headers={'X-Admin-Background': '1'}).status_code == 200
    assert client.get('/admin/api/notifications', headers={'X-Admin-Background': '1'}).status_code == 200

    # Once 181s elapse, Admin session is rejected automatically
    expired_ts = datetime.now() - timedelta(seconds=181)
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute(
        "UPDATE admin_sessions SET last_activity_at = ? WHERE id = ?",
        (expired_ts, sess_id),
    )
    conn.commit()
    close_cursor(cur)
    conn.close()

    expired = client.get('/admin/dashboard', follow_redirects=False)
    assert expired.status_code == 302
    assert '/admin/login' in expired.headers['Location']
