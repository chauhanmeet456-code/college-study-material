"""End-to-end tests for the StudyHub Complete Premium Notification Platform."""

from datetime import datetime, timedelta
import json
import sqlite3
import threading

import pytest
from werkzeug.security import generate_password_hash

from config import Config
from models.material import Material
from models.message import Announcement
from models.notification import Notification
from models.push_subscription import (
    AdminPushPreference,
    PushNotificationEvent,
    PushSubscription,
    ensure_push_tables,
)
from models.subject import Subject
from utils.database import close_cursor, get_connection, get_cursor
import utils.web_push as web_push


def _csrf(html):
    import re
    m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    if m:
        return m.group(1)
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    return m.group(1) if m else None


def _sub(tag):
    return {
        'endpoint': f'https://push.example.test/v1/platform/{tag}',
        'keys': {
            'p256dh': 'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjBJuBkr3qBUYIHBQFLXYp5Nksh8',
            'auth': 'tBHItJI5svbpez7KI4CCXg',
        },
    }


@pytest.fixture
def platform_app(tmp_path, monkeypatch):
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
        'PUSH_EVENT_MAX_ATTEMPTS': Config.PUSH_EVENT_MAX_ATTEMPTS,
    }
    db_file = tmp_path / 'platform.sqlite'
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(db_file)
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'platform-test-secret'
    Config.SESSION_COOKIE_SECURE = False
    Config.VAPID_PUBLIC_KEY = 'BFakePublicVapidKeyForAutomatedTestingOnly_0123456789ABCDEF'
    Config.VAPID_PRIVATE_KEY = 'fake-platform-private-key'
    Config.VAPID_CLAIM_EMAIL = 'mailto:alerts@studyhub.test'
    Config.PUSH_RATE_LIMIT_PER_HOUR = 60
    Config.PUSH_EVENT_MAX_ATTEMPTS = 4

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
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL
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
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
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
            device_description TEXT, failure_category TEXT,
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
    conn.execute("INSERT INTO categories (id, name) VALUES (1, 'Notes'), (2, 'Book'), (3, 'Question Paper')")
    conn.execute("INSERT INTO subjects (id, name, code, is_active) VALUES (1, 'Operating Systems', 'CS301', 1)")
    conn.commit()
    conn.close()

    sent = []

    def _fake_push(subscription_info, data, vapid_private_key, vapid_claims, ttl=0):
        sent.append({'endpoint': subscription_info['endpoint'], 'data': json.loads(data)})

    monkeypatch.setattr('pywebpush.webpush', _fake_push)
    web_push.reset_rate_limiter()

    app = create_app()
    app.config['TESTING'] = True
    app.config['__sent'] = sent
    try:
        yield app
    finally:
        web_push.reset_rate_limiter()
        for k, v in saved.items():
            setattr(Config, k, v)


def _login_user(client, uid):
    csrf = _csrf(client.get('/').get_data(as_text=True))
    with client.session_transaction() as sess:
        sess['user_id'] = uid
        sess['_csrf_token'] = csrf
    return csrf


def _login_admin(client, username='admin1'):
    csrf = _csrf(client.get('/admin/login').get_data(as_text=True))
    resp = client.post(
        '/admin/login',
        data={'username': username, 'password': 'AdminPass123!', 'csrf_token': csrf, 'confirm_replace': '1'},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    dash = client.get('/admin/dashboard')
    return _csrf(dash.get_data(as_text=True))


def test_user_inbox_acceptance_criteria_detail_auto_read_filters_delete_and_isolation(platform_app, monkeypatch):
    # Track Socket.IO emit calls cleanly without requiring an external broker
    sync_events = []
    monkeypatch.setattr(
        'routes.user.emit_notification_sync',
        lambda uid, **kw: sync_events.append((uid, kw)),
    )

    # Publish all-category material (Question Paper -> now also creates Inbox row!) + Subject + Announcement
    Subject.create('Distributed Systems', 'CS405', 'Consensus & Replication')
    qp_id = Material.create('Winter 2025 PYQ', 'Question Paper', 1, 3, 'pyq.pdf', 'materials/pyq.pdf', 'pdf', 200, is_active=1)
    Announcement.create('Midterm Timetable Released', 'Check CS department schedule', is_active=1, link='/notifications')

    client_a = platform_app.test_client()
    csrf_a = _login_user(client_a, 1)

    # Q.4 #1 & #2: Eligible notifications appear in Inbox and unread count matches
    api_resp = client_a.get('/api/notifications?status=all').get_json()
    assert api_resp['unread_count'] == 3
    assert len(api_resp['notifications']) == 3
    first_id = api_resp['notifications'][0]['id']

    # Q.4 #3, #4, #5: Opening detail page marks ONLY that notification read automatically & decreases unread_count
    detail = client_a.get(f'/notifications/{first_id}')
    assert detail.status_code == 200
    assert api_resp['notifications'][0]['title'] in detail.get_data(as_text=True)

    after_open = client_a.get('/api/notifications?status=all').get_json()
    assert after_open['unread_count'] == 2
    assert any(n['action'] == 'read' and n['unread_count'] == 2 for _, n in sync_events)

    # Q.4 #6, #7, #8: Persistence across refresh, logout/login, reopen website, AND idempotent repeated open
    reopen_client = platform_app.test_client()
    csrf_a2 = _login_user(reopen_client, 1)
    assert reopen_client.get(f'/notifications/{first_id}').status_code == 200
    recheck = reopen_client.get('/api/notifications?status=read').get_json()
    assert len(recheck['notifications']) == 1
    assert recheck['unread_count'] == 2

    # Search, Category Filter & Pagination work on /notifications & /api/notifications
    search_res = reopen_client.get('/api/notifications?status=all&q=Timetable').get_json()
    assert len(search_res['notifications']) == 1
    cat_res = reopen_client.get('/api/notifications?status=all&category=material').get_json()
    assert len(cat_res['notifications']) == 1
    assert cat_res['notifications'][0]['link'] == f'/material/{qp_id}'

    # Resource deactivated -> Detail page displays graceful unavailable notice
    Material.update(qp_id, is_active=0)
    qp_notif_id = cat_res['notifications'][0]['id']
    deactivated_detail = reopen_client.get(f'/notifications/{qp_notif_id}')
    assert deactivated_detail.status_code == 200
    assert 'no longer available' in deactivated_detail.get_data(as_text=True)

    # Q.4 #9: Mark as Unread works
    unread_resp = reopen_client.post(f'/api/notifications/{first_id}/unread', headers={'X-CSRF-Token': csrf_a2})
    assert unread_resp.status_code == 200
    assert unread_resp.get_json()['unread_count'] == 2  # first_id was read, qp_notif_id became read when opened -> 1 remaining unread + 1 unreaded = 2!

    # Q.4 #12: User 2 CANNOT open, mark read, unread, or delete User 1's notification
    client_b = platform_app.test_client()
    csrf_b = _login_user(client_b, 2)
    assert client_b.get(f'/notifications/{first_id}').status_code == 404
    assert client_b.post(f'/api/notifications/{first_id}/read', headers={'X-CSRF-Token': csrf_b}).status_code == 404
    assert client_b.post(f'/api/notifications/{first_id}/unread', headers={'X-CSRF-Token': csrf_b}).status_code == 404
    assert client_b.post(f'/api/notifications/{first_id}/delete', headers={'X-CSRF-Token': csrf_b}).status_code == 404

    # Q.4 #11: Deleting a notification removes it from Inbox & updates unread count cleanly while preserving DB row
    del_resp = reopen_client.post(f'/api/notifications/{first_id}/delete', headers={'X-CSRF-Token': csrf_a2})
    assert del_resp.status_code == 200
    assert del_resp.get_json()['unread_count'] == 1
    assert reopen_client.get(f'/notifications/{first_id}').status_code == 404
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute("SELECT is_deleted, deleted_at FROM user_notifications WHERE id = ?", (first_id,))
    soft_row = cur.fetchone()
    close_cursor(cur)
    conn.close()
    assert soft_row['is_deleted'] == 1 and soft_row['deleted_at'] is not None

    # Q.4 #10: Mark All as Read works
    all_read = reopen_client.post('/api/notifications/read-all', headers={'X-CSRF-Token': csrf_a2})
    assert all_read.status_code == 200
    assert all_read.get_json()['unread_count'] == 0


def test_admin_monitoring_safe_retry_preferences_quiet_hours_bilingual_and_scheduling(platform_app, monkeypatch):
    from pywebpush import WebPushException
    import pywebpush

    admin_client = platform_app.test_client()
    admin_csrf = _login_admin(admin_client, 'admin1')
    admin_client.post('/admin/api/push/subscribe', headers={'X-CSRF-Token': admin_csrf}, json={'subscription': _sub('admin-1')})

    student_client = platform_app.test_client()
    student_csrf = _login_user(student_client, 1)
    student_client.post('/api/push/subscribe', headers={'X-CSRF-Token': student_csrf}, json={'subscription': _sub('user-1')})

    # 1. Fail transiently on first delivery -> verify durable failed status, attempt history, then safe manual retry + 409 dup prevention
    class _Err500:
        status_code = 500

    fail_mode = {'on': True}
    accepted_log = []

    def _flaky_webpush(subscription_info, data, vapid_private_key, vapid_claims, ttl=0):
        if fail_mode['on']:
            exc = WebPushException('Temp 500')
            exc.response = _Err500()
            raise exc
        accepted_log.append({'endpoint': subscription_info['endpoint'], 'data': json.loads(data)})

    monkeypatch.setattr(pywebpush, 'webpush', _flaky_webpush)
    res_fail = web_push.notify_admin_new_message(10, 'Priya', 'Lab Manual Query')
    assert res_fail['failed'] == 1
    ev_id = res_fail['event_id']

    ev, attempts = PushNotificationEvent.get_by_id(ev_id)
    assert ev['status'] == PushNotificationEvent.STATUS_FAILED
    assert ev['next_attempt_at'] is not None
    assert len(attempts) == 1 and attempts[0]['status'] == 'failed' and attempts[0]['http_status'] == 500

    # Admin Notification Center & Event Detail render monitoring data cleanly without exposing endpoints/keys
    center_html = admin_client.get('/admin/notifications?status=failed').get_data(as_text=True)
    assert 'Provider Accepted' in center_html
    assert 'Lab Manual Query' in center_html
    assert 'https://push.example.test' not in center_html

    detail_html = admin_client.get(f'/admin/notifications/{ev_id}').get_data(as_text=True)
    assert 'HTTP 500' in detail_html

    # Recover and run safe manual retry -> succeeds; second retry returns 409 Conflict (duplicate prevention)
    fail_mode['on'] = False
    retry1 = admin_client.post(f'/admin/api/notifications/events/{ev_id}/retry', headers={'X-CSRF-Token': admin_csrf})
    assert retry1.status_code == 200
    ev_after, attempts_after = PushNotificationEvent.get_by_id(ev_id)
    assert ev_after['status'] == PushNotificationEvent.STATUS_PROVIDER_ACCEPTED
    assert len(attempts_after) == 2

    retry_dup = admin_client.post(f'/admin/api/notifications/events/{ev_id}/retry', headers={'X-CSRF-Token': admin_csrf})
    assert retry_dup.status_code == 409

    # 2. Granular 7 Admin Preferences: disable Subject + B2 Success while keeping Material + B2 Failure ON
    pref_save = admin_client.post(
        '/admin/api/push/preferences',
        headers={'X-CSRF-Token': admin_csrf},
        json={'preferences': {'notify_subject_published': False, 'notify_material_published': True, 'notify_b2_cleanup_failure': True, 'notify_b2_cleanup_success': False}},
    )
    assert pref_save.status_code == 200
    accepted_log.clear()
    web_push.notify_subject_published(99, 'Compiler Theory', 'CS500')
    # Only student receives Subject push; Admin suppressed!
    assert [a['endpoint'] for a in accepted_log] == ['https://push.example.test/v1/platform/user-1']

    accepted_log.clear()
    web_push.notify_admin_b2_cleanup_success(2)
    assert accepted_log == []
    web_push.notify_admin_b2_cleanup_failure(5, 'materials/x.pdf', attempt=2, retryable=True)
    assert len(accepted_log) == 1 and accepted_log[0]['data']['title'] == 'B2 Cleanup Failure'

    # 3. Quiet Hours across midnight & Security bypass deterministic test
    deferred, next_end = web_push.evaluate_quiet_hours(
        True, '22:00', '07:00', 'Asia/Kolkata',
        priority='normal', event_type='subject',
        now_dt=datetime(2026, 12, 11, 23, 30, 0),
    )
    assert deferred is True and next_end is not None
    # Essential B2 failure / high-priority security alerts bypass quiet hours
    bypassed, _ = web_push.evaluate_quiet_hours(
        True, '22:00', '07:00', 'Asia/Kolkata',
        priority='high', event_type='b2_failure',
        now_dt=datetime(2026, 12, 11, 23, 30, 0),
    )
    assert bypassed is False

    # Enable quiet hours 00:00..23:59 on admin1 -> normal registration notification defers cleanly!
    admin_client.post(
        '/admin/api/push/preferences',
        headers={'X-CSRF-Token': admin_csrf},
        json={'preferences': {'quiet_hours_enabled': True, 'quiet_start': '00:00', 'quiet_end': '23:59', 'timezone': 'UTC'}},
    )
    accepted_log.clear()
    q_res = web_push.notify_admin_user_registered(501, 'Quiet Test Student')
    assert q_res['deferred'] is True and accepted_log == []
    q_ev, _ = PushNotificationEvent.get_by_id(q_res['event_id'])
    assert q_ev['status'] == PushNotificationEvent.STATUS_DEFERRED_QUIET
    # Turn quiet hours back off
    admin_client.post('/admin/api/push/preferences', headers={'X-CSRF-Token': admin_csrf}, json={'preferences': {'quiet_hours_enabled': False}})

    # 4. Scheduled notifications: validation, cancel, due processing + duplicate prevention
    bad_sched = admin_client.post(
        '/admin/api/notifications/schedule',
        headers={'X-CSRF-Token': admin_csrf},
        json={'title': 'Bad', 'body': 'Bad', 'url': 'https://evil.example/phish', 'scheduled_for': (datetime.now() + timedelta(hours=1)).isoformat(), 'timezone': 'Asia/Kolkata'},
    )
    assert bad_sched.status_code == 400
    bad_tz = admin_client.post(
        '/admin/api/notifications/schedule',
        headers={'X-CSRF-Token': admin_csrf},
        json={'title': 'Bad TZ', 'body': 'Bad TZ', 'url': '/subjects', 'scheduled_for': (datetime.now() + timedelta(hours=1)).isoformat(), 'timezone': 'Invalid/Zone'},
    )
    assert bad_tz.status_code == 400

    future_iso = (datetime.now() + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M')
    ok_sched = admin_client.post(
        '/admin/api/notifications/schedule',
        headers={'X-CSRF-Token': admin_csrf},
        json={'title': 'Scheduled Seminar', 'body': 'Join at 4 PM.', 'audience_type': 'user', 'priority': 'normal', 'language': 'en', 'url': '/subjects', 'scheduled_for': future_iso, 'timezone': 'UTC'},
    )
    assert ok_sched.status_code == 200
    sched_id = ok_sched.get_json()['event_id']

    # Cancel test
    ok_cancel = admin_client.post(f'/admin/api/notifications/scheduled/{sched_id}/cancel', headers={'X-CSRF-Token': admin_csrf})
    assert ok_cancel.status_code == 200
    ev_c, _ = PushNotificationEvent.get_by_id(sched_id)
    assert ev_c['status'] == PushNotificationEvent.STATUS_CANCELLED

    # Schedule second event, fast-forward due time, verify worker + fallback sweep sends once (no duplicates)
    ok_sched2 = admin_client.post(
        '/admin/api/notifications/schedule',
        headers={'X-CSRF-Token': admin_csrf},
        json={'title': 'Exam Reminder', 'body': 'Hall ticket live.', 'audience_type': 'user', 'priority': 'high', 'language': 'en', 'url': '/notifications', 'scheduled_for': future_iso, 'timezone': 'UTC'},
    )
    sched2_id = ok_sched2.get_json()['event_id']
    conn = get_connection()
    cur = get_cursor(conn)
    cur.execute("UPDATE push_notification_events SET scheduled_for = ?, next_attempt_at = ? WHERE id = ?", (datetime.now() - timedelta(seconds=10), datetime.now() - timedelta(seconds=10), sched2_id))
    conn.commit()
    close_cursor(cur)
    conn.close()

    accepted_log.clear()
    sweep1 = admin_client.post('/admin/api/notifications/process-due', headers={'X-CSRF-Token': admin_csrf}).get_json()
    assert sweep1['push']['dispatched'] >= 1
    assert any(a['data']['title'] == 'Exam Reminder' for a in accepted_log)
    # Inbox item also created for User 1!
    inbox_items = student_client.get('/api/notifications?q=Exam%20Reminder').get_json()['notifications']
    assert len(inbox_items) == 1

    # Re-running due sweep does NOT send duplicates
    accepted_log.clear()
    sweep2 = PushNotificationEvent.process_due(limit=20)
    assert not any(a['data']['title'] == 'Exam Reminder' for a in accepted_log)

    # 5. Gujarati (gu) localization support for both Admin and User
    admin_client.post('/admin/api/push/preferences', headers={'X-CSRF-Token': admin_csrf}, json={'preferences': {'language': 'gu'}})
    student_client.post('/api/user/language', headers={'X-CSRF-Token': student_csrf}, json={'language': 'gu'})
    accepted_log.clear()
    web_push.notify_admin_user_registered(777, 'Kavya Desai')
    assert accepted_log[0]['data']['title'] == 'નવો વિદ્યાર્થી નોંધાયો'
    assert accepted_log[0]['data']['actions'][0]['title'] == 'વિદ્યાર્થી જુઓ'
    assert student_client.get('/notifications').status_code == 200

    # 6. Admin 2 cannot remove Admin 1's device (strict owner authorization)
    admin2_client = platform_app.test_client()
    admin2_csrf = _login_admin(admin2_client, 'admin2')
    dev1 = PushSubscription.list_for_owner(PushSubscription.TYPE_ADMIN, admin_id=1)[0]
    forbidden_rem = admin2_client.post(f"/admin/api/push/devices/{dev1['id']}/remove", headers={'X-CSRF-Token': admin2_csrf})
    assert forbidden_rem.status_code == 404


def test_concurrent_push_event_claim_prevents_worker_duplicates(platform_app):
    eid, created = PushNotificationEvent.create_or_get(
        event_key='conc-test-1',
        audience_type='user',
        title='Concurrency Test',
        body='Must claim once',
        url='/',
    )
    assert created is True

    results = []
    barrier = threading.Barrier(2)

    def _claim():
        barrier.wait()
        results.append(PushNotificationEvent.claim_event_by_id(eid))

    t1 = threading.Thread(target=_claim)
    t2 = threading.Thread(target=_claim)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert len([r for r in results if r is not None]) == 1


def test_postgres_schema_ddl_compatibility(monkeypatch):
    executed = []

    class FakePgCur:
        def execute(self, q, p=None):
            executed.append(q)
        def fetchone(self):
            return None
        def fetchall(self):
            return []
        def close(self):
            pass

    class FakePgConn:
        def execute(self, q, p=None):
            executed.append(q)
            return FakePgCur()
        def cursor(self):
            return FakePgCur()
        def commit(self):
            pass

    fake_conn = FakePgConn()
    monkeypatch.setattr('models.push_subscription._has_table', lambda _c, t: t in ('users', 'admins', 'user_notifications', 'admin_notifications', 'admin_push_preferences'))
    monkeypatch.setattr('models.push_subscription._has_column', lambda *_a: False)

    changed = ensure_push_tables(fake_conn, 'postgres')
    assert changed is True
    joined = '\n'.join(executed)
    assert 'CREATE TABLE push_notification_events' in joined
    assert 'CREATE TABLE push_delivery_attempts' in joined
    assert 'ADD COLUMN preferred_language' in joined
    assert 'ADD COLUMN read_at' in joined
    assert 'ADD COLUMN notify_subject_published' in joined
