"""Comprehensive tests for StudyHub Web Push notifications and first-visit onboarding."""

from datetime import datetime, timedelta
import json
import re
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

from config import Config
from models.admin_session import AdminSession
from models.material import Material
from models.message import Announcement
from models.oauth_account import OAuthAccount
from models.push_subscription import (
    AdminNotification,
    PushOnboardingState,
    PushSubscription,
)
from models.subject import Subject
from utils.database import close_cursor, get_connection, get_cursor
import utils.web_push as web_push


def _csrf_from_html(html):
    match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    return match.group(1) if match else None


def _sample_sub(suffix='dev1'):
    return {
        'endpoint': f'https://push.example.test/v1/send/{suffix}',
        'keys': {
            'p256dh': 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8',
            'auth': 'tBHItJI5svbpez7KI4CCXg',
        },
    }


@pytest.fixture
def push_app(tmp_path, monkeypatch):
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
    }
    db_file = tmp_path / 'web_push.sqlite'
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(db_file)
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'web-push-test-secret'
    Config.SESSION_COOKIE_SECURE = False
    Config.VAPID_PUBLIC_KEY = 'BFakePublicVapidKeyForAutomatedTestingOnly_0123456789ABCDEF'
    Config.VAPID_PRIVATE_KEY = 'fake-test-private-key-never-real'
    Config.VAPID_CLAIM_EMAIL = 'mailto:alerts@studyhub.test'
    Config.PUSH_RATE_LIMIT_PER_HOUR = 30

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
            created_at DATETIME,
            last_activity_at DATETIME,
            expires_at DATETIME,
            status TEXT DEFAULT 'active',
            termination_reason TEXT,
            ended_by_admin INTEGER DEFAULT 0
        );
        CREATE TABLE login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event_type TEXT,
            device_description TEXT,
            ip_address TEXT,
            login_method TEXT,
            result TEXT,
            failure_reason TEXT,
            related_session_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            description TEXT
        );
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            code TEXT UNIQUE NOT NULL,
            description TEXT,
            icon TEXT DEFAULT 'fa-book',
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            subject_id INTEGER NOT NULL,
            category_id INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            file_type TEXT,
            file_size INTEGER DEFAULT 0,
            uploaded_by INTEGER DEFAULT NULL,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            download_count INTEGER DEFAULT 0,
            view_count INTEGER DEFAULT 0,
            is_featured INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1
        );
        CREATE TABLE announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            material_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE guest_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            material_id INTEGER,
            viewed_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE guest_downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            material_id INTEGER
        );
        CREATE TABLE user_oauth_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            provider_subject_hash TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            linked_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(provider, provider_subject_hash)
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
        "INSERT INTO admins (name, username, email, password_hash) VALUES (?, ?, ?, ?)",
        ('Root Admin', 'rootadmin', 'root@studyhub.test', generate_password_hash('AdminPass123!')),
    )
    conn.execute(
        "INSERT INTO admins (name, username, email, password_hash) VALUES (?, ?, ?, ?)",
        ('Second Admin', 'secondadmin', 'second@studyhub.test', generate_password_hash('AdminPass123!')),
    )
    conn.execute(
        "INSERT INTO users (name, email, password_hash, is_active) VALUES (?, ?, ?, 1)",
        ('Alice Student', 'alice@studyhub.test', generate_password_hash('UserPass123!')),
    )
    conn.execute(
        "INSERT INTO users (name, email, password_hash, is_active) VALUES (?, ?, ?, 1)",
        ('Bob Student', 'bob@studyhub.test', generate_password_hash('UserPass123!')),
    )
    conn.execute("INSERT INTO categories (id, name) VALUES (1, 'Notes')")
    conn.execute("INSERT INTO categories (id, name) VALUES (2, 'Book')")
    conn.execute("INSERT INTO categories (id, name) VALUES (3, 'Question Paper')")
    conn.execute("INSERT INTO subjects (id, name, code, is_active) VALUES (1, 'Operating Systems', 'CS301', 1)")
    conn.commit()
    conn.close()

    sent_calls = []

    def _fake_webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl=0):
        sent_calls.append({
            'endpoint': subscription_info['endpoint'],
            'keys': subscription_info['keys'],
            'data': json.loads(data),
            'vapid_private_key': vapid_private_key,
            'vapid_claims': vapid_claims,
            'ttl': ttl,
        })

    monkeypatch.setattr('pywebpush.webpush', _fake_webpush)
    web_push.reset_rate_limiter()

    app = create_app()
    app.config['TESTING'] = True
    app.config['__sent_calls'] = sent_calls
    try:
        yield app
    finally:
        web_push.reset_rate_limiter()
        for key, value in saved.items():
            setattr(Config, key, value)


def _login_user_session(client, user_id):
    home = client.get('/')
    csrf = _csrf_from_html(home.get_data(as_text=True))
    with client.session_transaction() as sess:
        sess['user_id'] = user_id
        sess['_csrf_token'] = csrf
    return csrf


def _login_admin_session(client, admin_id=1):
    username = 'rootadmin' if admin_id == 1 else 'secondadmin'
    login_page = client.get('/admin/login')
    login_csrf = _csrf_from_html(login_page.get_data(as_text=True))
    resp = client.post(
        '/admin/login',
        data={
            'username': username,
            'password': 'AdminPass123!',
            'csrf_token': login_csrf,
            'confirm_replace': '1',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    dash = client.get('/admin/dashboard')
    assert dash.status_code == 200
    csrf = _csrf_from_html(dash.get_data(as_text=True))
    with client.session_transaction() as sess:
        sess_id = sess.get('admin_session_id')
    return csrf, sess_id


def test_vapid_private_key_never_exposed_in_config_or_html(push_app):
    client = push_app.test_client()
    for path in ('/', '/subjects', '/login', '/api/push/config'):
        resp = client.get(path)
        body = resp.get_data(as_text=True)
        assert Config.VAPID_PRIVATE_KEY not in body

    cfg = client.get('/api/push/config').get_json()
    assert cfg['configured'] is True
    assert cfg['vapid_public_key'] == Config.VAPID_PUBLIC_KEY
    assert 'private' not in json.dumps(cfg).lower()


def test_onboarding_banner_rendered_and_excluded_from_auth_pages(push_app):
    client = push_app.test_client()
    home_html = client.get('/').get_data(as_text=True)
    assert 'id="pushOnboardingBanner"' in home_html
    assert 'New subjects' in home_html
    assert 'New study materials' in home_html
    assert 'New notes' in home_html
    assert 'New books' in home_html
    assert 'Important StudyHub updates' in home_html
    assert 'Enable Notifications' in home_html
    assert 'Maybe Later' in home_html
    assert 'data-push-eligible="true"' in home_html

    for auth_path in ('/login', '/register', '/forgot-password'):
        auth_html = client.get(auth_path).get_data(as_text=True)
        assert 'id="pushOnboardingBanner"' not in auth_html
        assert 'push-notifications.js' not in auth_html

    admin_login_html = client.get('/admin/login').get_data(as_text=True)
    assert 'id="pushOnboardingBanner"' not in admin_login_html
    assert 'data-push-config-url' not in admin_login_html


def test_user_subscription_validation_csrf_and_multi_device_ownership(push_app):
    alice = push_app.test_client()
    alice_csrf = _login_user_session(alice, 1)

    # Missing CSRF blocked
    resp = alice.post('/api/push/subscribe', json={'subscription': _sample_sub('a1')})
    assert resp.status_code == 400

    # Non-HTTPS rejected
    bad_resp = alice.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': alice_csrf},
        json={'subscription': {'endpoint': 'http://insecure.example/sub', 'keys': _sample_sub()['keys']}},
    )
    assert bad_resp.status_code == 400

    # Subscribe 2 devices for Alice
    r1 = alice.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': alice_csrf, 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0) Chrome/124.0'},
        json={'subscription': _sample_sub('alice-laptop')},
    )
    assert r1.status_code == 200
    sub1_id = r1.get_json()['subscription_id']

    r2 = alice.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': alice_csrf, 'User-Agent': 'Mozilla/5.0 (Android 14) Chrome/124.0'},
        json={
            'subscription': _sample_sub('alice-phone'),
            'device_hints': {'model': 'Pixel 8', 'platform': 'Android', 'mobile': True},
        },
    )
    assert r2.status_code == 200
    sub2_id = r2.get_json()['subscription_id']
    assert sub1_id != sub2_id

    cfg = alice.get('/api/push/config').get_json()
    assert len(cfg['devices']) == 2
    assert len(cfg['own_endpoint_hashes']) == 2
    assert cfg['principal_key'] == 'user:1'

    # Bob cannot remove Alice's device
    bob = push_app.test_client()
    bob_csrf = _login_user_session(bob, 2)
    hijack = bob.post(
        f'/api/push/devices/{sub1_id}/remove',
        headers={'X-CSRF-Token': bob_csrf},
        json={},
    )
    assert hijack.status_code == 404

    # Alice removes her first device cleanly
    remove_ok = alice.post(
        f'/api/push/devices/{sub1_id}/remove',
        headers={'X-CSRF-Token': alice_csrf},
        json={},
    )
    assert remove_ok.status_code == 200
    cfg_after = alice.get('/api/push/config').get_json()
    assert [d['id'] for d in cfg_after['devices']] == [sub2_id]


def test_account_switching_and_maybe_later_are_account_aware(push_app):
    client = push_app.test_client()
    csrf1 = _login_user_session(client, 1)

    # Alice clicks Maybe Later -> snoozed for Alice (7 days)
    dismiss = client.post('/api/push/dismiss', headers={'X-CSRF-Token': csrf1}, json={})
    assert dismiss.status_code == 200
    alice_cfg = client.get('/api/push/config').get_json()
    assert alice_cfg['is_dismissed'] is True
    assert alice_cfg['dismissed_until']

    # Switch account to Bob on same client -> Bob is NOT snoozed and sees onboarding
    with client.session_transaction() as sess:
        sess['user_id'] = 2
    bob_cfg = client.get('/api/push/config').get_json()
    assert bob_cfg['principal_key'] == 'user:2'
    assert bob_cfg['is_dismissed'] is False
    assert bob_cfg['own_endpoint_hashes'] == []

    # Shared device re-subscribes under Bob -> transfers endpoint slot safely without error
    sub_resp = client.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': csrf1},
        json={'subscription': _sample_sub('shared-browser')},
    )
    assert sub_resp.status_code == 200
    assert PushSubscription.hash_value(_sample_sub('shared-browser')['endpoint']) in (
        client.get('/api/push/config').get_json()['own_endpoint_hashes']
    )

    # Logout clears user identity safely
    with client.session_transaction() as sess:
        sess.pop('user_id', None)
    guest_cfg = client.get('/api/push/config').get_json()
    assert guest_cfg['principal_type'] == 'guest'
    assert guest_cfg['authenticated'] is False
    assert guest_cfg['own_endpoint_hashes'] == []


def test_content_publish_and_registration_push_targeting_and_410_pruning(push_app):
    user_client = push_app.test_client()
    user_csrf = _login_user_session(user_client, 1)
    user_client.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': user_csrf},
        json={'subscription': _sample_sub('active-student')},
    )

    # Expired student subscription (simulated 410 Gone)
    PushSubscription.upsert(
        PushSubscription.TYPE_USER,
        _sample_sub('expired-student')['endpoint'],
        _sample_sub('expired-student')['keys']['p256dh'],
        _sample_sub('expired-student')['keys']['auth'],
        user_id=2,
    )

    admin_client = push_app.test_client()
    admin_csrf, admin_sess_id = _login_admin_session(admin_client, 1)
    admin_client.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': admin_csrf},
        json={'subscription': _sample_sub('admin-dev')},
    )

    # Monkeypatch webpush to return 410 for 'expired-student' and record others
    from pywebpush import WebPushException

    class _FakeResp:
        def __init__(self, code):
            self.status_code = code

    calls = push_app.config['__sent_calls']
    original_call = web_push

    def _mock_410_aware(subscription_info, data, vapid_private_key, vapid_claims, ttl=0):
        if 'expired-student' in subscription_info['endpoint']:
            exc = WebPushException('Gone')
            exc.response = _FakeResp(410)
            raise exc
        calls.append({
            'endpoint': subscription_info['endpoint'],
            'data': json.loads(data),
        })

    import pywebpush
    old_fn = pywebpush.webpush
    pywebpush.webpush = _mock_410_aware
    try:
        # 1. Draft material -> ZERO push notifications
        draft_id = Material.create('Draft Notes', 'Hidden', 1, 1, 'd.pdf', 'materials/d.pdf', 'pdf', 100, is_active=0)
        assert len(calls) == 0

        # 2. Activate draft Notes -> notifies student + admin, and prunes 410 expired-student!
        Material.update(draft_id, is_active=1)
        user_pushes = [c for c in calls if 'active-student' in c['endpoint']]
        admin_pushes = [c for c in calls if 'admin-dev' in c['endpoint']]
        assert any(p['data']['title'] == 'New Notes Published' and p['data']['url'] == f'/material/{draft_id}' for p in user_pushes)
        assert any(p['data']['title'] == 'New Notes Published' and p['data']['url'] == f'/admin/materials' for p in admin_pushes)

        # Confirm 410 endpoint was automatically removed from DB
        remaining_bob = PushSubscription.list_for_owner(PushSubscription.TYPE_USER, user_id=2)
        assert remaining_bob == []

        # 3. Publish Book & Question Paper
        calls.clear()
        book_id = Material.create('Algorithms Book', 'CLRS', 1, 2, 'book.pdf', 'materials/book.pdf', 'pdf', 200, is_active=1)
        qp_id = Material.create('Winter Exam Paper', 'PYQ', 1, 3, 'qp.pdf', 'materials/qp.pdf', 'pdf', 150, is_active=1)
        assert any(c['data']['title'] == 'New Book Published' and c['data']['url'] == f'/material/{book_id}' for c in calls if 'active-student' in c['endpoint'])
        assert any(c['data']['title'] == 'New Study Material Published' and c['data']['url'] == f'/material/{qp_id}' for c in calls if 'active-student' in c['endpoint'])

        # 4. Publish new Subject
        calls.clear()
        subj_id = Subject.create('Compiler Design', 'CS305', 'Compilers')
        assert any(c['data']['title'] == 'New Subject Published' and c['data']['url'] == f'/subject/{subj_id}' for c in calls if 'active-student' in c['endpoint'])
        assert any(c['data']['title'] == 'Subject Published' for c in calls if 'admin-dev' in c['endpoint'])

        # 5. Publish Announcement
        calls.clear()
        Announcement.create('Server Maintenance Tonight', 'Window 11 PM', is_active=1, link='/')
        assert any(c['data']['title'] == 'StudyHub Announcement' for c in calls if 'active-student' in c['endpoint'])

        # 6. Register new user -> notifies ONLY admin, never students
        calls.clear()
        reg_page = push_app.test_client()
        reg_csrf = _csrf_from_html(reg_page.get('/register').get_data(as_text=True))
        reg_resp = reg_page.post(
            '/register',
            data={
                'csrf_token': reg_csrf,
                'name': 'Charlie Freshman',
                'email': 'charlie@studyhub.test',
                'password': 'Password123!',
                'confirm_password': 'Password123!',
            },
            follow_redirects=False,
        )
        assert reg_resp.status_code == 302
        assert [c for c in calls if 'active-student' in c['endpoint']] == []
        admin_reg = [c for c in calls if 'admin-dev' in c['endpoint']]
        assert len(admin_reg) == 1
        assert admin_reg[0]['data']['title'] == 'New Student Registered'
        assert 'Charlie Freshman' in admin_reg[0]['data']['body']
        assert admin_reg[0]['data']['url'] == '/admin/users'

        # Admin in-app notification history recorded
        admin_notes, unread = AdminNotification.get_for_admin(1)
        assert unread >= 1
        assert any(n['title'] == 'New Student Registered' for n in admin_notes)
    finally:
        pywebpush.webpush = old_fn


def test_admin_background_push_checks_preserve_three_minute_inactivity(push_app):
    admin_client = push_app.test_client()
    _, sess_id = _login_admin_session(admin_client, 1)

    stale_ts = datetime.now() - timedelta(seconds=120)
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "UPDATE admin_sessions SET last_activity_at = ? WHERE id = ?",
        (stale_ts, sess_id),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    # Background push config + notifications status checks MUST NOT refresh last_activity_at
    cfg_resp = admin_client.get('/admin/api/push/config')
    notif_resp = admin_client.get('/admin/api/notifications')
    assert cfg_resp.status_code == 200
    assert notif_resp.status_code == 200

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("SELECT last_activity_at FROM admin_sessions WHERE id = ?", (sess_id,))
    row = cursor.fetchone()
    close_cursor(cursor)
    conn.close()
    assert str(row['last_activity_at']).startswith(stale_ts.strftime('%Y-%m-%d %H:%M:%S'))


def test_rate_limit_and_payload_url_sanitization(push_app):
    client = push_app.test_client()
    csrf = _login_user_session(client, 1)
    client.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': csrf},
        json={'subscription': _sample_sub('rate-user')},
    )
    Config.PUSH_RATE_LIMIT_PER_HOUR = 2
    web_push.reset_rate_limiter()

    r1 = web_push.send_push_to_subscribers([PushSubscription.TYPE_USER], 'Title 1', 'Body 1', url='//evil.example', scope_key='user')
    r2 = web_push.send_push_to_subscribers([PushSubscription.TYPE_USER], 'Title 2', 'Body 2', url='/subjects', scope_key='user')
    r3 = web_push.send_push_to_subscribers([PushSubscription.TYPE_USER], 'Title 3', 'Body 3', url='/notes', scope_key='user')

    assert r1['sent'] == 1
    assert r2['sent'] == 1
    assert r3['sent'] == 0
    assert r3['skipped'] == 'rate_limited'
    assert push_app.config['__sent_calls'][0]['data']['url'] == '/'


def test_google_oauth_registration_notifies_admin_push(push_app):
    admin_client = push_app.test_client()
    admin_csrf, _ = _login_admin_session(admin_client, 1)
    admin_client.post(
        '/admin/api/push/subscribe',
        headers={'X-CSRF-Token': admin_csrf},
        json={'subscription': _sample_sub('oauth-admin')},
    )

    user = OAuthAccount.create_google_user('OAuth Student', 'oauth.student@studyhub.test', 'google-sub-999')
    res = web_push.notify_admin_user_registered(user['id'], user['name'])
    assert res['sent'] == 1
    assert push_app.config['__sent_calls'][-1]['data']['title'] == 'New Student Registered'


def test_vapid_private_key_single_line_pem_newline_conversion(push_app, tmp_path):
    from py_vapid import Vapid
    from config import _load_project_env, normalize_vapid_private_key

    ephemeral = Vapid()
    ephemeral.generate_keys()
    expected_pem = ephemeral.private_pem().decode('utf-8').strip()
    single_line_pem = expected_pem.replace('\n', r'\n')
    assert r'\n' in single_line_pem
    assert '\n' not in single_line_pem

    # Verify .env loading + normalize_vapid_private_key converts literal \n cleanly
    env_file = tmp_path / '.env'
    env_file.write_text(f'VAPID_PRIVATE_KEY={single_line_pem}\n', encoding='utf-8')
    test_env = {}
    _load_project_env(env_file=env_file, environ=test_env)
    converted = normalize_vapid_private_key(test_env['VAPID_PRIVATE_KEY'])
    assert r'\n' not in converted
    assert '\n' in converted
    assert converted == expected_pem

    # Verify raw single-line base64url VAPID private keys stay untouched
    raw_b64_key = 'dGhpcy1pcy1hLXJhdy1iYXNlNjR1cmwtdmFwaWQta2V5'
    assert normalize_vapid_private_key(raw_b64_key) == raw_b64_key

    # Verify runtime Config -> utils.web_push passes parsed Vapid key loaded from converted PEM
    client = push_app.test_client()
    csrf = _login_user_session(client, 1)
    client.post(
        '/api/push/subscribe',
        headers={'X-CSRF-Token': csrf},
        json={'subscription': _sample_sub('pem-conv-user')},
    )
    Config.VAPID_PRIVATE_KEY = single_line_pem
    runtime_key = web_push._get_vapid_private_key()
    assert runtime_key == expected_pem

    result = web_push.send_push_to_subscribers(
        [PushSubscription.TYPE_USER],
        'PEM Conversion Check',
        'Testing single-line PEM conversion',
        url='/subjects',
        scope_key='user',
    )
    assert result['sent'] == 1
    passed_key = push_app.config['__sent_calls'][-1]['vapid_private_key']
    assert isinstance(passed_key, Vapid)
    assert passed_key.private_pem().decode('utf-8').strip() == expected_pem


def test_push_notifications_js_and_service_worker_lifecycle():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    js_path = (root / 'static' / 'js' / 'push-notifications.js').as_posix()
    sw_path = (root / 'static' / 'service-worker.js').as_posix()

    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const crypto = require('crypto');

const pushJsCode = fs.readFileSync(process.argv[1], 'utf8');
const swCode = fs.readFileSync(process.argv[2], 'utf8');

function runOnboardingScenario(opts) {
    let permissionCalls = 0;
    let dismissedCalls = 0;
    let subscribePosts = [];
    let currentSub = opts.initialSub || null;
    const sessionStore = Object.assign({}, opts.initialSession || {});

    const bannerEl = {
        hidden: true,
        classList: { add() {}, remove() {} },
        attrs: {},
        listeners: {},
        setAttribute(k, v) { this.attrs[k] = v; },
        addEventListener(evt, fn) { this.listeners[evt] = fn; },
        offsetParent: {},
    };
    const enableBtn = { listeners: {}, addEventListener(e, f) { this.listeners[e] = f; } };
    const laterBtn = { listeners: {}, addEventListener(e, f) { this.listeners[e] = f; } };
    const closeBtn = { listeners: {}, addEventListener(e, f) { this.listeners[e] = f; } };
    const statusEl = { textContent: '', className: '' };
    const docListeners = {};

    const bodyEl = {
        dataset: {
            pushMode: opts.mode || 'user',
            pushEligible: 'true',
            pushConfigUrl: '/api/push/config',
            pushSubscribeUrl: '/api/push/subscribe',
            pushUnsubscribeUrl: '/api/push/unsubscribe',
            pushDismissUrl: '/api/push/dismiss',
            pushRemoveDeviceUrl: '/api/push/devices/0/remove',
            adminNotificationsUrl: opts.mode === 'admin' ? '/admin/api/notifications' : '',
        }
    };

    const windowObj = {
        Notification: opts.noNotification ? undefined : {
            permission: opts.initialPermission || 'default',
            requestPermission: async () => {
                permissionCalls += 1;
                windowObj.Notification.permission = opts.promptResult || 'granted';
                return windowObj.Notification.permission;
            }
        },
        sessionStorage: {
            getItem: (k) => Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null,
            setItem: (k, v) => { sessionStore[k] = String(v); },
            removeItem: (k) => { delete sessionStore[k]; },
        },
        setTimeout: (fn) => { return 1; },
        atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
        PushManager: opts.noPushManager ? undefined : function() {},
    };
    if (opts.noPushManager) {
        delete windowObj.PushManager;
    }

    const pushManager = {
        getSubscription: async () => currentSub,
        subscribe: async (params) => {
            currentSub = {
                endpoint: 'https://push.example.test/v1/browser-sub',
                toJSON: () => ({
                    endpoint: 'https://push.example.test/v1/browser-sub',
                    keys: { p256dh: 'abc', auth: 'def' },
                }),
            };
            return currentSub;
        },
    };

    const navObj = {
        userAgent: opts.userAgent || 'Mozilla/5.0 Chrome/125.0',
        serviceWorker: {
            register: async () => ({ pushManager }),
            getRegistration: async () => ({ pushManager }),
            ready: Promise.resolve({ pushManager }),
        },
    };

    const fetchCalls = [];
    const sandbox = {
        window: windowObj,
        document: {
            body: bodyEl,
            addEventListener(e, fn) { docListeners[e] = fn; },
            getElementById(id) {
                return {
                    pushOnboardingBanner: bannerEl,
                    pushOnboardingEnableBtn: enableBtn,
                    pushOnboardingLaterBtn: laterBtn,
                    pushOnboardingCloseBtn: closeBtn,
                    pushOnboardingStatus: statusEl,
                }[id] || null;
            },
            querySelector(sel) {
                if (sel === 'meta[name="csrf-token"]') return { content: 'test-csrf' };
                return null;
            },
            querySelectorAll() { return []; },
        },
        navigator: navObj,
        TextEncoder,
        Uint8Array,
        Promise,
        Notification: windowObj.Notification,
        fetch: async (url, init) => {
            fetchCalls.push({ url, init });
            if (url === '/api/push/config') {
                return { ok: true, json: async () => opts.configResponse };
            }
            if (url === '/api/push/subscribe') {
                subscribePosts.push(JSON.parse(init.body));
                return { ok: true, json: async () => ({ success: true, message: 'Notifications enabled for this device!' }) };
            }
            if (url === '/api/push/dismiss') {
                dismissedCalls += 1;
                return { ok: true, json: async () => ({ success: true }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
        console,
    };

    vm.runInNewContext(pushJsCode, sandbox);
    return docListeners.DOMContentLoaded && {
        async init() {
            docListeners.DOMContentLoaded();
            await new Promise((r) => setTimeout(r, 30));
        },
        async clickEnable() {
            await enableBtn.listeners.click();
            await new Promise((r) => setTimeout(r, 30));
        },
        async clickLater() {
            await laterBtn.listeners.click();
            await new Promise((r) => setTimeout(r, 20));
        },
        get state() {
            return {
                bannerHidden: bannerEl.hidden,
                permissionCalls,
                dismissedCalls,
                subscribePosts,
                statusText: statusEl.textContent,
                sessionStore,
                fetchCalls,
            };
        }
    };
}

(async () => {
    // 1. First visit: popup opens automatically, requestPermission NEVER called on load
    const s1 = runOnboardingScenario({
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'user:1',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
        promptResult: 'granted',
    });
    await s1.init();
    assert.strictEqual(s1.state.bannerHidden, false);
    assert.strictEqual(s1.state.permissionCalls, 0);

    // Clicking Enable calls requestPermission + saves subscription
    await s1.clickEnable();
    assert.strictEqual(s1.state.permissionCalls, 1);
    assert.strictEqual(s1.state.subscribePosts.length, 1);
    assert(s1.state.statusText.includes('enabled'));

    // 2. Subsequent page load in same session without dismissing does NOT show again
    const s2 = runOnboardingScenario({
        initialSession: s1.state.sessionStore,
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'user:1',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
    });
    await s2.init();
    assert.strictEqual(s2.state.bannerHidden, true);

    // 3. Switching account to user:2 clears session gate and shows onboarding to user:2
    const s3 = runOnboardingScenario({
        initialSession: s1.state.sessionStore,
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'user:2',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
    });
    await s3.init();
    assert.strictEqual(s3.state.bannerHidden, false);
    await s3.clickLater();
    assert.strictEqual(s3.state.bannerHidden, true);
    assert.strictEqual(s3.state.dismissedCalls, 1);

    // 4. Denied permission guide & unsupported browser guard
    const s4 = runOnboardingScenario({
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'guest:1',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
        promptResult: 'denied',
    });
    await s4.init();
    await s4.clickEnable();
    assert(s4.state.statusText.toLowerCase().includes('blocked in your browser'));

    const s5 = runOnboardingScenario({
        noPushManager: true,
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'guest:2',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
    });
    await s5.init();
    await s5.clickEnable();
    assert.strictEqual(s5.state.permissionCalls, 0);
    assert(s5.state.statusText.toLowerCase().includes('does not support web push'));

    // 5. Already subscribed on this device -> stays hidden
    const subUrl = 'https://push.example.test/v1/browser-sub';
    const subHash = crypto.createHash('sha256').update(subUrl).digest('hex');
    const s6 = runOnboardingScenario({
        initialSub: { endpoint: subUrl },
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'user:1',
            own_endpoint_hashes: [subHash],
            is_dismissed: false,
        },
    });
    await s6.init();
    assert.strictEqual(s6.state.bannerHidden, true);

    // 6. Admin mode sends X-Admin-Background: 1 on background config fetch
    const sAdmin = runOnboardingScenario({
        mode: 'admin',
        configResponse: {
            success: true,
            configured: true,
            vapid_public_key: 'BFakeKey',
            principal_key: 'admin:1',
            own_endpoint_hashes: [],
            is_dismissed: false,
        },
    });
    await sAdmin.init();
    assert.strictEqual(sAdmin.state.fetchCalls[0].init.headers['X-Admin-Background'], '1');

    // 7. Service worker push + notificationclick handlers
    const swListeners = {};
    const shownNotifications = [];
    const openedUrls = [];
    const swSandbox = {
        URL,
        caches: {},
        self: {
            location: { origin: 'https://studyhub.test' },
            addEventListener(name, fn) { swListeners[name] = fn; },
            registration: {
                showNotification: async (title, opts) => {
                    shownNotifications.push({ title, opts });
                }
            },
            clients: {
                matchAll: async () => [],
                openWindow: async (url) => { openedUrls.push(url); return {}; },
            },
        },
    };
    vm.runInNewContext(swCode, swSandbox);
    let pushWait;
    swListeners.push({
        data: {
            json: () => ({ title: 'New Book Published', body: 'Algorithms', data: { url: '/material/42' } })
        },
        waitUntil(p) { pushWait = p; },
    });
    await pushWait;
    assert.strictEqual(shownNotifications[0].title, 'New Book Published');
    assert.strictEqual(shownNotifications[0].opts.data.url, 'https://studyhub.test/material/42');

    let closed = false;
    let clickWait;
    swListeners.notificationclick({
        notification: { data: { url: '/material/42' }, close() { closed = true; } },
        waitUntil(p) { clickWait = p; },
    });
    await clickWait;
    assert.strictEqual(closed, true);
    assert.strictEqual(openedUrls[0], 'https://studyhub.test/material/42');

    console.log('NODE_PUSH_BEHAVIOR_OK');
})();
"""
    completed = subprocess.run(
        ['node', '-e', node_script, js_path, sw_path],
        capture_output=True,
        text=True,
        check=True,
    )
    assert 'NODE_PUSH_BEHAVIOR_OK' in completed.stdout

