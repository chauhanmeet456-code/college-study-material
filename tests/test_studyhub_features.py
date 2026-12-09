import sqlite3
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from types import SimpleNamespace
from html.parser import HTMLParser

import pytest

from config import Config
from models.notification import Notification
from models.oauth_account import OAuthAccount
from models.subject import Subject
from models.session import hash_session_token
from utils.database import get_connection, get_cursor, close_cursor
from utils.realtime import socketio


@pytest.fixture(scope='module')
def feature_app(tmp_path_factory):
    from app import create_app

    original = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
    }
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(tmp_path_factory.mktemp('studyhub') / 'features.sqlite')
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'test-secret-key'
    Config.SESSION_COOKIE_SECURE = False

    conn = sqlite3.connect(Config.SQLITE_DB)
    conn.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, password_hash TEXT,
            profile_image TEXT, is_active INTEGER DEFAULT 1,
            deleted_by_user INTEGER DEFAULT 0, created_at DATETIME,
            last_login DATETIME, deletion_processed DATETIME
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            material_id INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE user_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            session_token_hash TEXT, device_name TEXT, browser_name TEXT,
            operating_system TEXT, ip_address TEXT, created_at DATETIME,
            last_activity_at DATETIME, expires_at DATETIME, status TEXT,
            ended_by_admin INTEGER DEFAULT 0
        );
        CREATE TABLE login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            event_type TEXT, device_description TEXT, ip_address TEXT,
            login_method TEXT, result TEXT, failure_reason TEXT,
            related_session_id INTEGER, created_at DATETIME
        );
        CREATE TABLE guest_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, material_id INTEGER,
            viewed_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE guest_downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, material_id INTEGER
        );
        CREATE TABLE announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            description TEXT, is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL
        );
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, code TEXT,
            is_active INTEGER DEFAULT 1,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            description TEXT, subject_id INTEGER, category_id INTEGER,
            file_name TEXT, file_path TEXT, file_type TEXT, file_size INTEGER,
            uploaded_by INTEGER, is_featured INTEGER DEFAULT 0,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            is_active INTEGER DEFAULT 1,
            view_count INTEGER DEFAULT 0,
            download_count INTEGER DEFAULT 0
        );
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY, key TEXT UNIQUE, value TEXT,
            updated_at DATETIME
        );
        INSERT INTO users (id, name, email, password_hash, is_active, deleted_by_user)
            VALUES (1, 'One', 'one@example.test', 'x', 1, 0),
                   (2, 'Two', 'two@example.test', 'x', 1, 0),
                   (3, 'Disabled', 'disabled@example.test', 'x', 0, 0);
        INSERT INTO categories (id, name) VALUES
            (1, 'Notes'), (2, 'Assignment'), (3, 'Book'), (4, 'Practical');
        INSERT INTO subjects (id, name, code, is_active, updated_at)
            VALUES (1, 'Mathematics', 'MATH', 1, '2025-01-02 03:04:05');
        INSERT INTO materials
            (id, title, description, subject_id, category_id, file_name,
             is_active, updated_at)
            VALUES (1, '100% Algebra Notes', 'Review', 1, 1, 'algebra.pdf',
                    1, '2025-01-03 04:05:06');
    """)
    conn.commit()
    conn.close()

    app = create_app()
    app.config.update(TESTING=True)
    app.add_url_rule(
        '/_performance-log-test',
        endpoint='_performance_log_test',
        view_func=_slow_template_response,
    )
    yield app

    for key, value in original.items():
        setattr(Config, key, value)


def _session(client, user_id=1, csrf='feature-csrf'):
    with client.session_transaction() as current:
        current['user_id'] = user_id
        current['_csrf_token'] = csrf


def test_suggestions_return_typed_links_and_reject_invalid_queries(feature_app):
    client = feature_app.test_client()
    response = client.get('/api/search/suggestions?q=100%25')
    assert response.status_code == 200
    suggestions = response.get_json()['suggestions']
    assert any(
        item['title'] == '100% Algebra Notes'
        and item['type'] == 'Notes'
        and item['url'] == '/material/1'
        for item in suggestions
    )
    assert {'title': 'Mathematics', 'type': 'Subject', 'url': '/subject/1'} not in suggestions
    assert client.get('/api/search/suggestions?q=%00').status_code == 400
    assert client.get('/api/search/suggestions?q=' + ('a' * 101)).status_code == 400


def test_search_api_exposes_only_public_card_fields(feature_app):
    response = feature_app.test_client().get('/api/search?q=algebra')

    assert response.status_code == 200
    result = response.get_json()['materials'][0]
    assert result['title'] == '100% Algebra Notes'
    assert 'file_path' not in result
    assert 'file_name' not in result
    assert 'uploaded_by' not in result


def test_notification_persistence_deduplication_and_private_reads(feature_app):
    client = feature_app.test_client()
    _session(client)
    created = Notification.create_for_users(
        'New note', 'Algebra notes are available.', '/material/1',
        dedupe_key='material:1', audience='active',
    )
    assert created == 2
    assert Notification.create_for_users(
        'New note', 'Algebra notes are available.', '/material/1',
        dedupe_key='material:1', audience='active',
    ) == 0

    response = client.get('/api/notifications')
    assert response.status_code == 200
    assert response.get_json()['unread_count'] == 1
    notification_id = response.get_json()['notifications'][0]['id']
    marked = client.post(
        '/api/notifications/{}/read'.format(notification_id),
        json={}, headers={'X-CSRF-Token': 'feature-csrf'},
    )
    assert marked.status_code == 200
    assert marked.get_json()['unread_count'] == 0

    _session(client, user_id=2)
    denied = client.post(
        '/api/notifications/{}/read'.format(notification_id),
        json={}, headers={'X-CSRF-Token': 'feature-csrf'},
    )
    assert denied.status_code == 404


def test_admin_announcement_publish_and_republish_are_idempotent(feature_app):
    client = feature_app.test_client()
    with client.session_transaction() as current:
        current['admin_id'] = 1
        current['_csrf_token'] = 'admin-csrf'
    response = client.post(
        '/admin/announcements/add',
        data={
            'csrf_token': 'admin-csrf',
            'title': 'Exam timetable',
            'description': 'The timetable is ready.',
            'link': '/subjects',
            'audience': 'active',
            'is_active': '1',
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("SELECT id, published_at FROM announcements WHERE title = ?", ('Exam timetable',))
    announcement = cursor.fetchone()
    close_cursor(cursor)
    conn.close()
    assert announcement['published_at']

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "SELECT COUNT(*) AS total FROM user_notifications WHERE dedupe_key = ?",
        ('announcement:{}'.format(announcement['id']),),
    )
    assert cursor.fetchone()['total'] == 2
    close_cursor(cursor)
    conn.close()

    client.post(
        '/admin/announcements/edit/{}'.format(announcement['id']),
        data={
            'csrf_token': 'admin-csrf',
            'title': 'Exam timetable updated',
            'description': 'The timetable is ready.',
            'link': '/subjects',
            'audience': 'active',
            'is_active': '1',
        },
    )
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "SELECT COUNT(*) AS total FROM user_notifications WHERE dedupe_key = ?",
        ('announcement:{}'.format(announcement['id']),),
    )
    assert cursor.fetchone()['total'] == 2
    close_cursor(cursor)
    conn.close()


def test_material_publication_notifies_once_when_first_published(feature_app):
    from models.material import Material

    def count_for_material(material_id):
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute(
            "SELECT COUNT(*) AS total FROM user_notifications WHERE dedupe_key = ?",
            ('material:{}'.format(material_id),),
        )
        total = cursor.fetchone()['total']
        close_cursor(cursor)
        conn.close()
        return total

    draft_id = Material.create(
        'Draft practical', 'Draft', 1, 4, 'draft.pdf', 'static/uploads',
        'pdf', 10, is_active=0,
    )
    assert count_for_material(draft_id) == 0
    Material.update(draft_id, is_active=1)
    assert count_for_material(draft_id) == 2
    Material.update(draft_id, is_active=1, title='Updated practical')
    assert count_for_material(draft_id) == 2


def test_cookie_consent_is_signed_http_only_and_persisted(feature_app, monkeypatch):
    client = feature_app.test_client()
    monkeypatch.setitem(feature_app.config, 'SESSION_COOKIE_SECURE', True)
    page = client.get('/cookie-policy', base_url='https://localhost')
    assert page.status_code == 200
    assert b'Necessary cookies' in page.data
    assert b'cookieConsentBanner' in page.data
    assert b'data-preferences-enabled="false"' in page.data
    with client.session_transaction() as current:
        csrf = current['_csrf_token']

    response = client.post(
        '/api/cookie-consent',
        json={'choice': 'settings', 'preferences': True},
        headers={'X-CSRF-Token': csrf},
        base_url='https://localhost',
    )
    assert response.status_code == 200
    cookie_header = '\n'.join(response.headers.getlist('Set-Cookie'))
    assert 'studyhub_cookie_consent=' in cookie_header
    assert 'HttpOnly' in cookie_header
    assert 'SameSite=Lax' in cookie_header
    assert 'Secure' in cookie_header
    page = client.get('/cookie-policy', base_url='https://localhost')
    assert b'cookieConsentBanner' not in page.data
    assert b'Optional preferences' in page.data
    assert b'data-preferences-enabled="true"' in page.data

    revoked = client.post(
        '/api/cookie-consent',
        json={'choice': 'settings', 'preferences': False},
        headers={'X-CSRF-Token': csrf},
        base_url='https://localhost',
    )
    assert revoked.status_code == 200
    assert b'data-preferences-enabled="false"' in client.get(
        '/cookie-policy', base_url='https://localhost',
    ).data

    invalid = client.post(
        '/api/cookie-consent',
        json={'choice': 'settings', 'preferences': 'enabled'},
        headers={'X-CSRF-Token': csrf},
        base_url='https://localhost',
    )
    assert invalid.status_code == 400


def test_socket_connections_require_live_user_session(feature_app):
    from utils.realtime import socketio

    client = feature_app.test_client()
    _session(client)
    unauthenticated = socketio.test_client(feature_app, flask_test_client=client)
    assert not unauthenticated.is_connected()

    token = 'live-session-token'
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO user_sessions "
        "(id, user_id, session_token_hash, status, last_activity_at, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            1, 1, hash_session_token(token), 'active', datetime.now(),
            datetime.now() + timedelta(hours=1),
        ),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()
    with client.session_transaction() as current:
        current['session_token'] = token

    connected = socketio.test_client(feature_app, flask_test_client=client)
    assert connected.is_connected()
    Notification.create_for_users(
        'Realtime', 'Socket delivery works.', '/material/1',
        dedupe_key='realtime:test', audience='active',
    )
    events = connected.get_received()
    assert any(event['name'] == 'notification:new' for event in events)
    connected.disconnect()


def test_admin_favicon_map_uses_distinct_static_assets(feature_app):
    from flask import render_template, request

    categories = [
        {'id': 1, 'name': 'Notes'},
        {'id': 2, 'name': 'Assignment'},
        {'id': 3, 'name': 'Book'},
        {'id': 4, 'name': 'Practical'},
    ]
    cases = [
        ('/admin/dashboard', 'admin.dashboard', None, 'favicon-admin-dashboard.svg'),
        ('/admin/users', 'admin.users_list', None, 'favicon-admin-users.svg'),
        ('/admin/subjects', 'admin.subjects_list', None, 'favicon-admin-subjects.svg'),
        ('/admin/materials?category_id=1', 'admin.materials_list', 1, 'favicon-admin-notes.svg'),
        ('/admin/materials?category_id=2', 'admin.materials_list', 2, 'favicon-admin-assignments.svg'),
        ('/admin/materials?category_id=3', 'admin.materials_list', 3, 'favicon-admin-books.svg'),
        ('/admin/materials?category_id=4', 'admin.materials_list', 4, 'favicon-admin-practicals.svg'),
    ]
    for path, endpoint, category_id, filename in cases:
        with feature_app.test_request_context(path):
            request.url_rule = SimpleNamespace(endpoint=endpoint)
            html = render_template(
                'admin/base.html',
                admin={'name': 'Admin'},
                all_categories=categories,
                category_id=category_id,
            )
        assert filename in html


def test_notification_poll_fallback_is_bounded(feature_app):
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / 'static' / 'js' / 'studyhub.js'
    source = script.read_text(encoding='utf-8')
    assert 'setInterval(refreshNotifications, 60000)' in source
    assert "socket.on('disconnect', startPolling)" in source
    assert 'function stopPolling()' in source


class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = []

    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            self.meta.append(dict(attrs))


def _metadata(response):
    parser = _MetaParser()
    parser.feed(response.get_data(as_text=True))
    return parser.meta


def test_homepage_autocomplete_is_only_on_hero_and_uses_active_suggestions(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    client = feature_app.test_client()
    page = client.get('/')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert '100% Algebra Notes' in html
    assert 'id="heroSearchInput"' in html
    assert 'id="heroSearchSuggestions"' in html
    assert 'id="navbarSearchInput"' not in html
    assert 'id="darkModeToggle"' in html
    assert '>Contact</a>' in html
    assert 'data-bs-target="#navbarNav"' in html
    assert 'aria-controls="heroSearchSuggestions"' in html
    assert 'aria-controls="globalSearchSuggestions"' not in html

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO materials (title, description, subject_id, category_id, is_active) "
        "VALUES (?, ?, ?, ?, ?)",
        ('Inactive algebra notes', 'Hidden', 1, 1, 0),
    )
    close_cursor(cursor)
    conn.close()
    suggestions = client.get('/api/search/suggestions?q=algebra').get_json()['suggestions']
    assert any(item['title'] == '100% Algebra Notes' for item in suggestions)
    assert all(item['title'] != 'Inactive algebra notes' for item in suggestions)
    assert next(item for item in suggestions if item['title'] == '100% Algebra Notes')[
        'subtitle'
    ] == 'Mathematics'


def test_homepage_renders_six_subjects_from_database(feature_app):
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.executemany(
        "INSERT INTO subjects (name, code, is_active, updated_at) "
        "VALUES (?, ?, 1, ?)",
        [
            (
                'Homepage Alpha {:02d}'.format(index),
                'HP-TEST-{:02d}'.format(index),
                '2025-01-03',
            )
            for index in range(1, 8)
        ] + [('Homepage Zulu', 'HP-TEST-ZULU', '2025-01-03')],
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    try:
        response = feature_app.test_client().get('/')
    finally:
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute("DELETE FROM subjects WHERE code LIKE 'HP-TEST-%'")
        conn.commit()
        close_cursor(cursor)
        conn.close()

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    subjects_section = html.split(
        '<h2 class="section-title">Popular Subjects</h2>', 1
    )[1].split(
        '<h2 class="section-title">Latest Materials</h2>', 1
    )[0]
    assert len(
        re.findall(r'<a href="/subject/\d+" class="category-card">', subjects_section)
    ) == 6
    for index in range(1, 7):
        assert 'Homepage Alpha {:02d}'.format(index) in subjects_section
        assert 'HP-TEST-{:02d}'.format(index) in subjects_section
    assert 'Homepage Alpha 07' not in subjects_section
    assert 'Mathematics' not in subjects_section
    assert 'Homepage Zulu' not in subjects_section


def test_homepage_shared_connection_preserves_data_and_counts(
    feature_app, monkeypatch,
):
    from models.material import Material
    from models.message import Announcement
    from models.settings import Settings
    import routes.main as main_routes

    expected_announcements = Announcement.get_all_active(limit=1)
    expected_subjects = Subject.get_homepage_list(limit=6)
    expected_latest = Material.get_latest(limit=6)
    expected_featured = Material.get_featured(limit=6)

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("""
        SELECT
            (SELECT COUNT(*) FROM materials WHERE is_active = 1)
                AS total_materials,
            (SELECT COUNT(*) FROM materials m
                JOIN categories c ON m.category_id = c.id
                WHERE c.name = 'Notes' AND m.is_active = 1)
                AS total_notes,
            (SELECT COUNT(*) FROM users WHERE is_active = 1)
                AS total_students
    """)
    expected_counts = dict(cursor.fetchone())
    close_cursor(cursor)
    conn.close()

    conn = get_connection()
    try:
        actual_shared = {
            'announcements': Announcement.get_all_active(limit=1, conn=conn),
            'subjects': Subject.get_homepage_list(limit=6, conn=conn),
            'latest': Material.get_latest(limit=6, conn=conn),
            'featured': Material.get_featured(limit=6, conn=conn),
            'counts': Material.get_homepage_counts(conn=conn),
        }
    finally:
        conn.close()

    assert [dict(row) for row in actual_shared['announcements']] == [
        dict(row) for row in expected_announcements
    ]
    assert [dict(row) for row in actual_shared['subjects']] == [
        dict(row) for row in expected_subjects
    ]
    assert [dict(row) for row in actual_shared['latest']] == [
        dict(row) for row in expected_latest
    ]
    assert [dict(row) for row in actual_shared['featured']] == [
        dict(row) for row in expected_featured
    ]
    assert dict(actual_shared['counts']) == expected_counts

    acquisitions = []
    real_get_connection = main_routes.get_connection
    monkeypatch.setattr(
        main_routes,
        'get_connection',
        lambda: (acquisitions.append(True), real_get_connection())[1],
    )
    monkeypatch.setattr(Settings, 'get_all', lambda: {})

    response = feature_app.test_client().get('/')

    assert response.status_code == 200
    assert acquisitions == [True]
    html = response.get_data(as_text=True)
    for row in expected_announcements:
        assert row['title'] in html
    for row in expected_subjects:
        assert row['name'] in html
    for row in expected_latest + expected_featured:
        assert row['title'] in html
    homepage_counts = re.findall(
        r'<div class="stat-number tabular-nums">(.*?)</div>',
        html,
    )
    assert homepage_counts == [
        str(expected_subjects[0]['total_subjects'] if expected_subjects else 0),
        str(expected_counts['total_materials']),
        str(expected_counts['total_notes']),
        str(expected_counts['total_students']),
    ]


def test_homepage_resets_shared_connection_after_optional_query_error(
    feature_app, monkeypatch,
):
    import routes.main as main_routes
    from models.message import Announcement
    from models.settings import Settings

    class TrackingConnection:
        def __init__(self, connection):
            self.connection = connection
            self.rollback_count = 0

        def cursor(self):
            return self.connection.cursor()

        def rollback(self):
            self.rollback_count += 1
            self.connection.rollback()

        def close(self):
            self.connection.close()

    def missing_announcements(**_kwargs):
        raise sqlite3.OperationalError('no such table: announcements')

    connection = TrackingConnection(get_connection())
    monkeypatch.setattr(main_routes, 'get_connection', lambda: connection)
    monkeypatch.setattr(Announcement, 'get_all_active', missing_announcements)
    monkeypatch.setattr(Settings, 'get_all', lambda: {})

    response = feature_app.test_client().get('/')

    assert response.status_code == 200
    assert 'Mathematics' in response.get_data(as_text=True)
    assert connection.rollback_count == 1


def test_admin_dashboard_aggregates_preserve_material_metrics(
    feature_app, monkeypatch,
):
    from models.settings import Settings
    import routes.admin as admin_routes

    marker = 'Dashboard metric parity'
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.executemany(
        "INSERT INTO materials "
        "(title, subject_id, category_id, is_active, download_count, view_count) "
        "VALUES (?, 1, ?, ?, ?, ?)",
        [
            (marker + ' note', 1, 1, 5, 7),
            (marker + ' assignment', 2, 1, 3, 11),
            (marker + ' book', 3, 1, 13, 17),
            (marker + ' practical', 4, 1, 19, 23),
            (marker + ' inactive note', 1, 0, 101, 103),
        ],
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    try:
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute("""
            SELECT
                (SELECT COUNT(*) FROM users WHERE is_active = 1)
                    AS total_students,
                (SELECT COUNT(*) FROM subjects WHERE is_active = 1)
                    AS total_subjects,
                (SELECT COUNT(*) FROM materials WHERE is_active = 1)
                    AS total_materials,
                (SELECT COALESCE(SUM(download_count), 0) FROM materials)
                    AS total_downloads,
                (SELECT COALESCE(SUM(view_count), 0) FROM materials)
                    AS total_views,
                (SELECT COUNT(*) FROM materials m JOIN categories c
                    ON c.id = m.category_id
                    WHERE c.name = 'Notes' AND m.is_active = 1)
                    AS total_notes,
                (SELECT COUNT(*) FROM materials m JOIN categories c
                    ON c.id = m.category_id
                    WHERE c.name = 'Assignment' AND m.is_active = 1)
                    AS total_assignments,
                (SELECT COUNT(*) FROM materials m JOIN categories c
                    ON c.id = m.category_id
                    WHERE c.name = 'Book' AND m.is_active = 1)
                    AS total_books,
                (SELECT COUNT(*) FROM materials m JOIN categories c
                    ON c.id = m.category_id
                    WHERE c.name = 'Practical' AND m.is_active = 1)
                    AS total_practicals
        """)
        expected = dict(cursor.fetchone())
        close_cursor(cursor)
        conn.close()

        monkeypatch.setattr(
            admin_routes, 'get_current_admin', lambda: {'name': 'Test Admin'}
        )
        monkeypatch.setattr(Settings, 'get_all', lambda: {})
        client = feature_app.test_client()
        with client.session_transaction() as current:
            current['admin_id'] = 1
        response = client.get('/admin/dashboard')
    finally:
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute("DELETE FROM materials WHERE title LIKE ?", (marker + '%',))
        conn.commit()
        close_cursor(cursor)
        conn.close()

    assert response.status_code == 200
    dashboard_counts = re.findall(
        r'<div class="stat-number">\s*(.*?)\s*</div>',
        response.get_data(as_text=True),
        re.DOTALL,
    )
    assert dashboard_counts == [
        str(expected['total_students']),
        str(expected['total_subjects']),
        str(expected['total_materials']),
        str(expected['total_notes']),
        str(expected['total_assignments']),
        str(expected['total_books']),
        str(expected['total_practicals']),
        str(expected['total_downloads']),
        str(expected['total_views']),
    ]


def test_head_homepage_skips_database_and_matches_get_headers(
    feature_app, monkeypatch,
):
    def unexpected_database_access(*_args, **_kwargs):
        raise AssertionError('HEAD / must not access the database')

    monkeypatch.setattr('routes.main.get_connection', unexpected_database_access)
    monkeypatch.setattr('routes.main.get_current_user', unexpected_database_access)
    response = feature_app.test_client().head(
        '/',
        headers={'X-Request-ID': 'head-check-123'},
    )

    assert response.status_code == 200
    assert response.mimetype == 'text/html'
    assert response.data == b''
    assert response.headers['Cache-Control'] == 'private, no-store'
    assert response.headers['X-Request-ID'] == 'head-check-123'


def test_health_endpoint_is_lightweight_and_crawlers_get_same_metadata(
    feature_app, monkeypatch,
):
    feature_app.config['PUBLIC_BASE_URL'] = (
        'https://college-study-material.onrender.com'
    )

    def unexpected_database_access(*_args, **_kwargs):
        raise AssertionError('The health endpoint must not access the database')

    monkeypatch.setattr('routes.main.get_connection', unexpected_database_access)
    client = feature_app.test_client()
    health = client.get('/healthz')
    assert health.status_code == 200
    assert health.get_json() == {'status': 'ok'}

    monkeypatch.undo()
    responses = [
        client.get('/', headers={'User-Agent': user_agent})
        for user_agent in (
            'WhatsApp',
            'facebookexternalhit/1.1',
            'OpenGraphBot',
        )
    ]
    assert all(response.status_code == 200 for response in responses)
    metadata = [
        {
            item.get('property') or item.get('name'): item.get('content')
            for item in _metadata(response)
            if item.get('property', '').startswith('og:')
            or item.get('name') == 'twitter:card'
        }
        for response in responses
    ]
    assert metadata[0] == metadata[1] == metadata[2]


def test_ajax_search_skeleton_is_responsive_and_respects_reduced_motion(
    feature_app,
):
    from pathlib import Path

    response = feature_app.test_client().get('/search?q=algebra')
    assert response.status_code == 200
    assert b'data-studyhub-ajax-search' in response.data
    assert b'searchResultGrid' in response.data
    assert b'studyhub-skeleton-card' not in response.data

    stylesheet = (
        Path(__file__).resolve().parents[1]
        / 'static'
        / 'css'
        / 'skeleton.css'
    ).read_text(encoding='utf-8')
    assert 'prefers-reduced-motion: reduce' in stylesheet
    assert 'studyhub-shimmer' in stylesheet
    assert '@media' in stylesheet

    procfile = (
        Path(__file__).resolve().parents[1] / 'Procfile'
    ).read_text(encoding='utf-8')
    assert '--bind 0.0.0.0:${PORT' in procfile


def test_subject_and_category_pages_render_with_combined_queries(feature_app):
    client = feature_app.test_client()

    subjects_response = client.get('/subjects')
    assert subjects_response.status_code == 200
    assert b'Mathematics' in subjects_response.data
    subject = next(
        row for row in Subject.get_all_with_material_counts()
        if row['name'] == 'Mathematics'
    )
    assert subject['material_count'] >= 1
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("PRAGMA index_list('materials')")
    indexes = {row['name'] for row in cursor.fetchall()}
    close_cursor(cursor)
    conn.close()
    assert 'idx_materials_category_active_uploaded' in indexes

    notes_response = client.get('/notes')
    assert notes_response.status_code == 200
    assert b'100% Algebra Notes' in notes_response.data

    missing_category_response = client.get('/question-papers')
    assert missing_category_response.status_code == 200


def test_public_pages_have_absolute_page_specific_social_metadata(feature_app):
    production_origin = 'https://college-study-material.onrender.com'
    feature_app.config['PUBLIC_BASE_URL'] = production_origin
    client = feature_app.test_client()
    homepage_response = client.get('/')
    homepage_html = homepage_response.get_data(as_text=True)
    homepage_meta = _metadata(homepage_response)
    structured_data = re.search(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        homepage_html,
        re.DOTALL,
    )
    assert structured_data
    website_schema = json.loads(structured_data.group(1))
    assert website_schema['@type'] == 'WebSite'
    assert website_schema['url'] == production_origin + '/'
    homepage_title = next(
        line.split('<title>', 1)[1].split('</title>', 1)[0]
        for line in homepage_html.splitlines()
        if '<title>' in line
    )
    assert homepage_title == (
        'StudyHub - College Study Materials, Notes &amp; Resources'
    )
    assert 50 <= len(homepage_title.replace('&amp;', '&')) <= 60
    assert next(
        item['content'] for item in homepage_meta
        if item.get('name') == 'description'
    ) == (
        'Access college study materials, notes, assignments, books, practicals '
        'and question papers in one place with StudyHub.'
    )
    expected_image_url = production_origin + '/static/images/og-studyhub.png'
    assert f'<link rel="canonical" href="{production_origin}/">' in homepage_html
    assert (
        f'<meta property="og:url" content="{production_origin}/">'
        in homepage_html
    )
    assert (
        f'<meta property="og:image" content="{expected_image_url}">'
        in homepage_html
    )
    assert (
        '<meta name="twitter:card" content="summary_large_image">'
        in homepage_html
    )
    assert (
        f'<meta name="twitter:image" content="{expected_image_url}">'
        in homepage_html
    )
    assert homepage_html.count('property="og:image"') == 1
    assert homepage_html.count('name="twitter:image"') == 1
    assert expected_image_url.startswith('https://')
    assert expected_image_url in homepage_html
    og_meta = [
        item for item in homepage_meta
        if item.get('property', '').startswith('og:')
    ]
    assert len([item for item in og_meta if item.get('property') == 'og:title']) == 1
    assert next(item['content'] for item in og_meta if item.get('property') == 'og:title') == (
        'StudyHub - College Study Materials, Notes & Resources'
    )
    assert next(item['content'] for item in og_meta if item.get('property') == 'og:url') == (
        production_origin + '/'
    )
    assert next(item['content'] for item in og_meta if item.get('property') == 'og:image') == (
        expected_image_url
    )
    assert sum(item.get('property') == 'og:description' for item in og_meta) == 1
    assert sum(item.get('property') == 'og:type' for item in og_meta) == 1
    assert sum(item.get('property') == 'og:site_name' for item in og_meta) == 1
    assert sum(item.get('property') == 'og:image:width' for item in og_meta) == 1
    assert sum(item.get('property') == 'og:image:height' for item in og_meta) == 1
    assert sum(item.get('property') == 'og:image:alt' for item in og_meta) == 1
    for twitter_name in (
        'twitter:card', 'twitter:title', 'twitter:description', 'twitter:image',
        'twitter:image:alt',
    ):
        assert sum(item.get('name') == twitter_name for item in homepage_meta) == 1
    assert next(
        item['content'] for item in homepage_meta
        if item.get('name') == 'twitter:card'
    ) == 'summary_large_image'
    image = client.get('/static/images/og-studyhub.png')
    assert image.status_code == 200
    assert image.mimetype == 'image/png'
    assert len(image.data) < 5 * 1024 * 1024
    assert image.data[:8] == b'\x89PNG\r\n\x1a\n'
    assert int.from_bytes(image.data[16:20], 'big') == 1200
    assert int.from_bytes(image.data[20:24], 'big') == 630

    material_meta = _metadata(client.get('/material/1'))
    assert next(
        item['content'] for item in material_meta
        if item.get('property') == 'og:title'
    ) == '100% Algebra Notes - StudyHub'
    assert next(
        item['content'] for item in material_meta
        if item.get('property') == 'og:url'
    ) == production_origin + '/material/1'

    subject_meta = _metadata(client.get('/subject/1'))
    assert next(
        item['content'] for item in subject_meta
        if item.get('property') == 'og:title'
    ) == 'Mathematics - StudyHub'
    notes_meta = _metadata(client.get('/notes'))
    assert next(
        item['content'] for item in notes_meta
        if item.get('property') == 'og:url'
    ) == production_origin + '/notes'


def test_robots_and_sitemap_only_publish_public_catalog_pages(feature_app):
    production_origin = 'https://college-study-material.onrender.com'
    feature_app.config['PUBLIC_BASE_URL'] = production_origin
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO subjects (id, name, code, is_active) VALUES (?, ?, ?, ?)",
        (2, 'Hidden Subject', 'HIDDEN', 0),
    )
    cursor.execute(
        "INSERT INTO materials (id, title, subject_id, category_id, is_active) "
        "VALUES (?, ?, ?, ?, ?)",
        (900, 'Inactive Material', 2, 1, 0),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    client = feature_app.test_client()
    robots = client.get('/robots.txt')
    assert robots.status_code == 200
    assert robots.mimetype == 'text/plain'
    assert 'Disallow: /admin' in robots.get_data(as_text=True)
    assert 'Disallow: /static/uploads/' in robots.get_data(as_text=True)
    assert 'Sitemap: {}/sitemap.xml'.format(production_origin) in (
        robots.get_data(as_text=True)
    )

    response = client.get('/sitemap.xml')
    assert response.status_code == 200
    assert response.mimetype == 'application/xml'
    namespace = {'sm': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
    root = ET.fromstring(response.data)
    locations = {
        entry.find('sm:loc', namespace).text
        for entry in root.findall('sm:url', namespace)
    }
    assert production_origin + '/' in locations
    assert production_origin + '/explore' in locations
    assert production_origin + '/subject/1' in locations
    assert production_origin + '/material/1' in locations
    assert not any(
        '/admin' in location
        or '/login' in location
        or '/material/900' in location
        or location.endswith('/file')
        or '/uploads/' in location
        for location in locations
    )
    material_entry = next(
        entry for entry in root.findall('sm:url', namespace)
        if entry.find('sm:loc', namespace).text.endswith('/material/1')
    )
    subject_entry = next(
        entry for entry in root.findall('sm:url', namespace)
        if entry.find('sm:loc', namespace).text.endswith('/subject/1')
    )
    assert subject_entry.find('sm:lastmod', namespace).text == '2025-01-02'
    assert material_entry.find('sm:lastmod', namespace).text == '2025-01-03'


def test_service_worker_manifest_and_safe_cache_headers(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = (
        'https://college-study-material.onrender.com'
    )
    client = feature_app.test_client()
    homepage = client.get('/')
    assert homepage.headers['Cache-Control'] == 'private, no-store'
    html = homepage.get_data(as_text=True)

    asset_match = re.search(
        r'<script src="([^"]*static/js/studyhub\.js\?v=[^"]+)" defer></script>',
        html,
    )
    assert asset_match
    asset = client.get(asset_match.group(1))
    assert asset.status_code == 200
    assert 'immutable' in asset.headers['Cache-Control']

    manifest_match = re.search(
        r'<link rel="manifest" href="([^"]+)"', html
    )
    assert manifest_match
    manifest = client.get(manifest_match.group(1))
    assert manifest.status_code == 200
    assert manifest.mimetype == 'application/manifest+json'

    worker = client.get('/service-worker.js')
    assert worker.status_code == 200
    assert worker.headers['Service-Worker-Allowed'] == '/'
    assert worker.headers['Cache-Control'] == 'no-cache'
    worker_source = worker.get_data(as_text=True)
    assert "studyhub-static-v4" in worker_source
    assert "'/explore'" in worker_source
    assert "url.searchParams.get('v')" in worker_source
    assert "'/static/offline.html'" in worker_source
    assert "url.pathname.includes('/uploads/')" in worker_source
    assert client.get('/static/offline.html').status_code == 200
    uploaded_file = client.get('/static/uploads/private-test.pdf')
    assert uploaded_file.status_code == 404
    assert uploaded_file.headers['Cache-Control'] == 'private, no-store'
    assert uploaded_file.headers['X-Robots-Tag'] == 'noindex, nofollow'


def test_search_results_are_noindex_and_deployed_origin_has_safe_fallback(
    feature_app, monkeypatch,
):
    client = feature_app.test_client()
    search_response = client.get('/search?q=algebra')
    robots = [
        item for item in _metadata(search_response)
        if item.get('name') == 'robots'
    ]
    assert robots[0]['content'] == 'noindex, follow'

    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', '')
    monkeypatch.setitem(feature_app.config, 'IS_RENDER', True)
    homepage = client.get('/')
    html = homepage.get_data(as_text=True)
    assert (
        '<link rel="canonical" '
        'href="https://college-study-material.onrender.com/">'
    ) in html
    assert (
        '<meta property="og:image" '
        'content="https://college-study-material.onrender.com/static/images/og-studyhub.png">'
    ) in html


def test_legal_pages_are_public_linked_and_have_complete_unique_metadata(feature_app):
    production_origin = 'https://college-study-material.onrender.com'
    feature_app.config['PUBLIC_BASE_URL'] = production_origin
    client = feature_app.test_client()
    pages = (
        (
            '/privacy-policy',
            'Privacy Policy',
            'Privacy Policy - StudyHub',
            production_origin + '/privacy-policy',
            '/terms-of-service',
        ),
        (
            '/terms-of-service',
            'Terms of Service',
            'Terms of Service - StudyHub',
            production_origin + '/terms-of-service',
            '/privacy-policy',
        ),
    )
    expected_image = production_origin + '/static/images/og-studyhub.png'

    for path, heading, title, canonical, other_page in pages:
        response = client.get(path)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        metadata = _metadata(response)
        assert f'<h1 class="h2 fw-bold mb-2" id="' in html
        assert heading in html
        assert 'Last updated:</strong> 6 November 2026' in html
        assert f'href="{other_page}"' in html
        assert 'href="/"' in html
        assert 'href="/contact"' in html
        assert 'href="/privacy-policy"' in html
        assert 'href="/terms-of-service"' in html

        assert len([
            tag for tag in metadata if tag.get('property') == 'og:title'
        ]) == 1
        assert len([
            tag for tag in metadata if tag.get('property') == 'og:description'
        ]) == 1
        assert len([
            tag for tag in metadata if tag.get('property') == 'og:url'
        ]) == 1
        assert len([
            tag for tag in metadata if tag.get('property') == 'og:image'
        ]) == 1
        assert len([
            tag for tag in metadata if tag.get('name') == 'twitter:card'
        ]) == 1
        assert len([
            line for line in html.splitlines()
            if '<link rel="canonical"' in line
        ]) == 1
        assert (
            f'<link rel="canonical" href="{canonical}">' in html
        )
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:title'
        ) == title
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:url'
        ) == canonical
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image'
        ) == expected_image
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image:secure_url'
        ) == expected_image
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image:type'
        ) == 'image/png'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image:width'
        ) == '1200'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image:height'
        ) == '630'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:image:alt'
        ) == 'StudyHub - college study materials and course resources'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('property') == 'og:locale'
        ) == 'en_IN'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('name') == 'twitter:card'
        ) == 'summary_large_image'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('name') == 'twitter:image'
        ) == expected_image
        assert next(
            tag['content'] for tag in metadata
            if tag.get('name') == 'twitter:image:alt'
        ) == 'StudyHub - college study materials and course resources'
        assert next(
            tag['content'] for tag in metadata
            if tag.get('name') == 'robots'
        ) == 'index, follow'

        image = client.get('/static/images/og-studyhub.png')
        assert image.status_code == 200
        assert image.mimetype == 'image/png'

        for internal_path in (
            '/',
            '/contact',
            '/cookie-policy',
            '/privacy-policy',
            '/terms-of-service',
        ):
            assert client.get(internal_path).status_code == 200

    privacy_html = client.get('/privacy-policy').get_data(as_text=True)
    terms_html = client.get('/terms-of-service').get_data(as_text=True)
    assert privacy_html != terms_html
    assert 'one-time verification code' in privacy_html
    assert 'password hashes' in privacy_html
    assert 'third parties' in terms_html


def test_social_metadata_never_uses_local_or_private_urls(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = 'https://localhost:5000'
    response = feature_app.test_client().get('/')
    html = response.get_data(as_text=True)
    assert 'localhost' not in html
    assert 'og:url' not in html
    assert 'og:image' not in html


def test_local_loopback_origin_renders_metadata_only_for_local_requests(
    feature_app, monkeypatch,
):
    feature_app.config['PUBLIC_BASE_URL'] = 'http://127.0.0.1:5000'
    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    client = feature_app.test_client()

    production_html = client.get('/').get_data(as_text=True)
    assert '<link rel="canonical"' not in production_html
    assert 'property="og:image"' not in production_html
    assert 'name="twitter:image"' not in production_html

    monkeypatch.setitem(feature_app.config, 'DEBUG', True)
    local_html = client.get('/').get_data(as_text=True)
    assert '<link rel="canonical" href="http://127.0.0.1:5000/">' in local_html
    assert (
        '<meta property="og:image" '
        'content="http://127.0.0.1:5000/static/images/og-studyhub.png">'
        in local_html
    )
    assert (
        '<meta name="twitter:card" content="summary_large_image">'
        in local_html
    )

    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    external_html = client.get(
        '/',
        environ_base={'REMOTE_ADDR': '203.0.113.10'},
        headers={'Host': 'studyhub.example'},
    ).get_data(as_text=True)
    assert '<link rel="canonical"' not in external_html
    assert 'property="og:image"' not in external_html
    assert 'name="twitter:image"' not in external_html


def test_social_metadata_is_rendered_once_on_public_and_auth_pages(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    client = feature_app.test_client()
    routes = (
        ('/', '/'),
        ('/subjects', '/subjects'),
        ('/subject/1', '/subject/1'),
        ('/material/1', '/material/1'),
        ('/notes', '/notes'),
        ('/assignments', '/assignments'),
        ('/books', '/books'),
        ('/practicals', '/practicals'),
        ('/question-papers', '/question-papers'),
        ('/important-questions', '/important-questions'),
        ('/syllabus', '/syllabus'),
        ('/search?q=algebra', '/search'),
        ('/about', '/about'),
        ('/cookie-policy', '/cookie-policy'),
        ('/contact', '/contact'),
        ('/privacy-policy', '/privacy-policy'),
        ('/terms-of-service', '/terms-of-service'),
    )
    required_properties = (
        'og:title',
        'og:description',
        'og:image',
        'og:url',
        'og:type',
        'og:site_name',
    )

    for path, canonical_path in routes:
        response = client.get(path)
        assert response.status_code == 200, path
        html = response.get_data(as_text=True)
        metadata = _metadata(response)
        for property_name in required_properties:
            tags = [
                item for item in metadata
                if item.get('property') == property_name
            ]
            assert len(tags) == 1, (path, property_name)
        assert sum(item.get('name') == 'description' for item in metadata) == 1
        assert sum(
            '<link rel="canonical"' in line for line in html.splitlines()
        ) == 1
        for name in (
            'twitter:card',
            'twitter:title',
            'twitter:description',
            'twitter:image',
        ):
            tags = [item for item in metadata if item.get('name') == name]
            assert len(tags) == 1, (path, name)
        assert (
            f'<link rel="canonical" href="https://studyhub.example{canonical_path}">'
            in html
        )
        assert sum(item.get('name') == 'robots' for item in metadata) == 1
        assert next(
            item['content'] for item in metadata if item.get('name') == 'robots'
        ) == (
            'noindex, follow' if path.startswith('/search') else 'index, follow'
        )
        assert (
            '<meta property="og:image" '
            'content="https://studyhub.example/static/images/og-studyhub.png">'
            in html
        )
        assert (
            '<meta name="twitter:card" content="summary_large_image">'
            in html
        )
        assert (
            '<meta name="twitter:image" '
            'content="https://studyhub.example/static/images/og-studyhub.png">'
            in html
        )

    image = client.get('/static/images/og-studyhub.png')
    assert image.status_code == 200
    assert image.mimetype == 'image/png'
    assert len(image.data) < 5 * 1024 * 1024
    assert image.data[:8] == b'\x89PNG\r\n\x1a\n'
    assert int.from_bytes(image.data[16:20], 'big') == 1200
    assert int.from_bytes(image.data[20:24], 'big') == 630


def test_private_pages_are_noindex_and_have_no_public_canonical_or_image(feature_app):
    from flask import render_template

    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    client = feature_app.test_client()

    private_paths = ('/login', '/register', '/forgot-password', '/admin/login')
    for path in private_paths:
        response = client.get(path)
        assert response.status_code == 200, path
        html = response.get_data(as_text=True)
        metadata = _metadata(response)
        robots = [item for item in metadata if item.get('name') == 'robots']
        assert len(robots) == 1, path
        assert robots[0]['content'] == 'noindex, nofollow', path
        assert not any(
            'canonical' in line or 'property="og:image"' in line
            for line in html.splitlines()
        ), path

    with client.session_transaction() as current:
        current['forgot_email'] = 'one@example.test'
    reset_response = client.get('/reset-password')
    assert reset_response.status_code == 200
    assert next(
        item['content'] for item in _metadata(reset_response)
        if item.get('name') == 'robots'
    ) == 'noindex, nofollow'

    with feature_app.test_request_context('/admin/dashboard'):
        admin_html = render_template('admin/base.html', admin={'name': 'Admin'})
    admin_metadata = _MetaParser()
    admin_metadata.feed(admin_html)
    assert sum(
        item.get('name') == 'robots' for item in admin_metadata.meta
    ) == 1
    assert next(
        item['content'] for item in admin_metadata.meta
        if item.get('name') == 'robots'
    ) == 'noindex, nofollow'

    _session(client)
    for path in ('/notifications', '/account/login-history'):
        response = client.get(path)
        assert response.status_code == 200, path
        metadata = _metadata(response)
        assert sum(item.get('name') == 'robots' for item in metadata) == 1, path
        assert next(
            item['content'] for item in metadata if item.get('name') == 'robots'
        ) == 'noindex, nofollow', path


def test_social_metadata_renders_with_missing_seo_context(feature_app):
    from flask import render_template_string

    for seo_value in (None, []):
        with feature_app.test_request_context('/'):
            html = render_template_string(
                '{% include "partials/social_metadata.html" %}',
                seo=seo_value,
            )

        metadata = _MetaParser()
        metadata.feed(html)
        assert sum(item.get('name') == 'description' for item in metadata.meta) == 1
        assert sum(item.get('name') == 'robots' for item in metadata.meta) == 1
        assert next(
            item['content'] for item in metadata.meta if item.get('name') == 'robots'
        ) == 'noindex, nofollow'
        assert 'StudyHub' in html
        assert 'canonical' not in html
        assert 'og:image' not in html


def test_social_metadata_escapes_content_and_hides_authenticated_page_data(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "UPDATE materials SET title = ?, description = ? WHERE id = ?",
        ('<script>alert(1)</script>', '<img src=x onerror=alert(1)>Safe description', 1),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    client = feature_app.test_client()
    material_response = client.get('/material/1')
    material_html = material_response.get_data(as_text=True)
    assert '<script>alert(1)</script>' not in material_html
    assert '&lt;script&gt;alert(1)&lt;/script&gt; - StudyHub' in material_html
    material_meta = _metadata(material_response)
    description = next(
        item['content'] for item in material_meta
        if item.get('property') == 'og:description'
    )
    assert 'onerror' not in description
    assert 'Safe description' in description

    _session(client, user_id=1)
    private_html = client.get('/notifications').get_data(as_text=True)
    assert 'noindex, nofollow' in private_html
    assert 'one@example.test' not in private_html
    assert '<meta property="og:title" content="StudyHub">' in private_html


def test_google_oauth_buttons_are_available_on_login_and_register(
    feature_app, monkeypatch,
):
    feature_app.config.update(
        GOOGLE_CLIENT_ID='test-client-id',
        GOOGLE_CLIENT_SECRET='test-client-secret',
        PUBLIC_BASE_URL='http://127.0.0.1:5000',
    )
    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    from utils.google_oauth import init_google_oauth
    init_google_oauth(feature_app)

    client = feature_app.test_client()
    login_html = client.get('/login').get_data(as_text=True)
    assert 'Continue with Google' in login_html
    assert '<span>OR</span>' in login_html
    assert 'href="/google"' in login_html
    assert 'google-signin-logo' in login_html

    register_html = client.get('/register').get_data(as_text=True)
    assert 'Continue with Google' in register_html
    assert '<span>OR</span>' in register_html
    assert 'href="/google/register"' in register_html
    assert 'google-signin-logo' in register_html
    with feature_app.test_request_context():
        from utils.google_oauth import google_callback_uri
        assert google_callback_uri() == 'http://127.0.0.1:5000/google/callback'


def test_google_oauth_buttons_are_hidden_without_configured_client(feature_app):
    feature_app.config.update(
        GOOGLE_CLIENT_ID='',
        GOOGLE_CLIENT_SECRET='',
    )
    from utils.google_oauth import init_google_oauth
    init_google_oauth(feature_app)

    client = feature_app.test_client()
    for path in ('/login', '/register'):
        html = client.get(path).get_data(as_text=True)
        assert 'Continue with Google' not in html
        assert 'google-signin-logo' not in html


def test_google_oauth_button_requires_https_for_non_loopback_origins(
    feature_app, monkeypatch,
):
    feature_app.config.update(
        GOOGLE_CLIENT_ID='test-client-id',
        GOOGLE_CLIENT_SECRET='test-client-secret',
        PUBLIC_BASE_URL='http://studyhub.example',
    )
    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    from utils.google_oauth import init_google_oauth
    init_google_oauth(feature_app)

    client = feature_app.test_client()
    for path in ('/login', '/register'):
        html = client.get(path).get_data(as_text=True)
        assert 'Continue with Google' not in html
        assert 'google-signin-logo' not in html


def test_google_callback_requires_verified_email_and_registers_user(feature_app, monkeypatch):
    from flask import redirect

    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', 'https://studyhub.example')

    class FakeGoogle:
        profile = {
            'sub': 'google-sub-200',
            'email': 'new.google@example.test',
            'email_verified': True,
            'name': 'New Google User',
        }

        def authorize_redirect(self, redirect_uri):
            return redirect('https://accounts.google.com/auth?state=reg-state-200')

        def authorize_access_token(self):
            return {'userinfo': self.profile}

    feature_app.extensions['google_oauth_client'] = FakeGoogle()
    client = feature_app.test_client()
    start = client.get('/google/register')
    assert start.status_code == 302
    response = client.get('/google/callback?state=reg-state-200')
    assert response.status_code == 302
    with client.session_transaction() as current:
        created_user_id = current['user_id']
        assert current.get('session_token')

    user = OAuthAccount.get_user('google', 'google-sub-200')
    assert user['id'] == created_user_id
    assert user['email'] == 'new.google@example.test'

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "SELECT login_method FROM login_history WHERE user_id = ? "
        "AND event_type = 'login_success'",
        (created_user_id,),
    )
    assert cursor.fetchone()['login_method'] == 'google'
    close_cursor(cursor)
    conn.close()


def test_google_oauth_links_existing_accounts_only_with_verified_email(feature_app, monkeypatch):
    from flask import redirect

    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', 'https://studyhub.example')

    class FakeGoogle:
        profile = {
            'sub': 'google-sub-existing',
            'email': 'one@example.test',
            'email_verified': False,
            'name': 'One',
        }

        def authorize_redirect(self, redirect_uri):
            return redirect('https://accounts.google.com/auth?state=login-state-1')

        def authorize_access_token(self):
            return {'userinfo': self.profile}

    feature_app.extensions['google_oauth_client'] = FakeGoogle()
    client = feature_app.test_client()
    client.get('/google')
    response = client.get('/google/callback?state=login-state-1')
    assert response.status_code == 302
    assert OAuthAccount.get_user('google', 'google-sub-existing') is None

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("DELETE FROM user_sessions WHERE user_id = ?", (1,))
    conn.commit()
    close_cursor(cursor)
    conn.close()
    FakeGoogle.profile['email_verified'] = True
    client.get('/google')
    response = client.get('/google/callback?state=login-state-1')
    assert response.status_code == 302
    # Login-only flow logs in existing verified-email account WITHOUT creating/linking an OAuth row
    assert OAuthAccount.get_user('google', 'google-sub-existing') is None
    with client.session_transaction() as sess:
        assert sess.get('user_id') == 1


def test_google_oauth_uses_configured_https_callback_origin(feature_app):
    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'

    class FakeGoogle:
        callback_uri = None

        def authorize_redirect(self, redirect_uri):
            self.callback_uri = redirect_uri
            from flask import redirect
            return redirect('https://accounts.google.com/auth?state=oauth-state')

    google = FakeGoogle()
    feature_app.extensions['google_oauth_client'] = google
    response = feature_app.test_client().get('/google')
    assert response.status_code == 302
    assert google.callback_uri == 'https://studyhub.example/google/callback'
    assert 'state=oauth-state' in response.headers['Location']


def test_google_oauth_requires_public_origin_outside_local_development(
    feature_app, monkeypatch,
):
    class FakeGoogle:
        def authorize_redirect(self, redirect_uri):
            raise AssertionError('OAuth must not start with an untrusted callback URL')

    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', '')
    feature_app.extensions['google_oauth_client'] = FakeGoogle()
    response = feature_app.test_client().get('/google')
    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login')


def test_authlib_rejects_mismatched_google_oauth_state(feature_app):
    from authlib.integrations.flask_client import OAuth
    from urllib.parse import parse_qs, urlparse

    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    oauth = OAuth()
    oauth.init_app(feature_app)
    oauth.register(
        name='google',
        client_id='state-test-client',
        client_secret='state-test-secret',
        authorize_url='https://accounts.google.com/o/oauth2/v2/auth',
        access_token_url='https://oauth2.googleapis.com/token',
        client_kwargs={'scope': 'openid email profile'},
    )
    feature_app.extensions['google_oauth_client'] = oauth.create_client('google')

    client = feature_app.test_client()
    authorization = client.get('/google')
    params = parse_qs(urlparse(authorization.headers['Location']).query)
    state = params['state'][0]
    with client.session_transaction() as current:
        assert current.get('_state_google_' + state)

    callback = client.get('/google/callback?code=not-used&state=incorrect-state')
    assert callback.status_code == 302
    assert OAuthAccount.get_user_by_email('state-test@example.test') is None


def test_google_login_prunes_stale_oauth_states_preventing_cookie_bloat(feature_app):
    from authlib.integrations.flask_client import OAuth
    from urllib.parse import parse_qs, urlparse

    feature_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    oauth = OAuth()
    oauth.init_app(feature_app)
    oauth.register(
        name='google',
        client_id='state-test-client',
        client_secret='state-test-secret',
        authorize_url='https://accounts.google.com/o/oauth2/v2/auth',
        access_token_url='https://oauth2.googleapis.com/token',
        client_kwargs={'scope': 'openid email profile'},
    )
    feature_app.extensions['google_oauth_client'] = oauth.create_client('google')

    client = feature_app.test_client()
    with client.session_transaction() as sess:
        sess['_state_google_expired_one'] = {'data': {'nonce': 'n0'}, 'exp': 1.0}

    latest_state = None
    for _ in range(8):
        res = client.get('/google')
        assert res.status_code == 302
        latest_state = parse_qs(urlparse(res.headers['Location']).query)['state'][0]

    with client.session_transaction() as sess:
        assert '_state_google_expired_one' not in sess
        oauth_keys = [k for k in sess.keys() if k.startswith('_state_google_')]
        assert len(oauth_keys) <= 3
        assert f'_state_google_{latest_state}' in oauth_keys


def test_google_callback_diagnostic_logging_and_redaction(feature_app, caplog):
    import logging
    from authlib.integrations.base_client.errors import OAuthError

    class TokenErrorGoogle:
        def authorize_access_token(self):
            raise OAuthError(
                error='invalid_client',
                description='Sensitive client_secret=secret-abc code=authcode-999',
            )

    feature_app.extensions['google_oauth_client'] = TokenErrorGoogle()
    client = feature_app.test_client()
    with caplog.at_level(logging.WARNING, logger='studyhub.auth'):
        res = client.get('/google/callback?code=authcode-999&state=state-xyz-777')
    assert res.status_code == 302
    assert 'stage=authorize_access_token' in caplog.text
    assert 'oauth_error=invalid_client' in caplog.text
    assert 'secret-abc' not in caplog.text
    assert 'authcode-999' not in caplog.text
    assert 'state-xyz-777' not in caplog.text

    caplog.clear()

    class UserinfoErrorGoogle:
        def authorize_redirect(self, redirect_uri):
            from flask import redirect
            return redirect('https://accounts.google.com/auth?state=s1')

        def authorize_access_token(self):
            return {'access_token': 'tok-123'}

        def userinfo(self):
            raise OAuthError(error='invalid_token', description='bad access_token=tok-123')

    feature_app.extensions['google_oauth_client'] = UserinfoErrorGoogle()
    client.get('/google')
    with caplog.at_level(logging.WARNING, logger='studyhub.auth'):
        res2 = client.get('/google/callback?code=c1&state=s1')
    assert res2.status_code == 302
    assert 'stage=userinfo' in caplog.text
    assert 'oauth_error=invalid_token' in caplog.text
    assert 'tok-123' not in caplog.text


def test_profile_uses_count_only_favorite_query(feature_app, monkeypatch):
    from models.material import Favorite
    import routes.user as user_routes

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO favorites (user_id, material_id) VALUES (?, ?)",
        (1, 1),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    def unexpected_favorite_list(*_args, **_kwargs):
        pytest.fail('The profile must not load a favorite material card.')

    monkeypatch.setattr(Favorite, 'get_by_user', unexpected_favorite_list)
    monkeypatch.setattr(
        user_routes,
        'render_template',
        lambda template, **context: context,
    )
    client = feature_app.test_client()
    _session(client)

    response = client.get('/profile')

    assert response.status_code == 200
    assert response.get_json()['user']['favorites_count'] == 1


def test_deletion_request_badge_uses_count_only_query(feature_app):
    from models.user import User

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "UPDATE users SET deleted_by_user = 1, deletion_processed = NULL "
        "WHERE id = ?",
        (2,),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    assert User.get_deletion_requests_count() == 1


def test_material_pages_reuse_guest_view_count(feature_app, monkeypatch):
    import routes.main as main_routes

    original_get_view_count = main_routes.GuestActivity.get_view_count
    calls = []

    def counted_view_count():
        calls.append(True)
        return original_get_view_count()

    def unexpected_limit_query():
        pytest.fail('The route should use the count it already fetched.')

    monkeypatch.setattr(
        main_routes.GuestActivity,
        'get_view_count',
        staticmethod(counted_view_count),
    )
    monkeypatch.setattr(
        main_routes.GuestActivity,
        'can_view_material',
        staticmethod(unexpected_limit_query),
    )
    monkeypatch.setattr(
        main_routes,
        'render_template',
        lambda template, **context: context,
    )

    detail = feature_app.test_client().get('/material/1')
    assert detail.status_code == 200
    assert detail.get_json()['remaining_views'] == Config.GUEST_VIEW_LIMIT
    assert len(calls) == 1

    calls.clear()
    viewer = feature_app.test_client().get('/material/1/view')
    assert viewer.status_code == 200
    assert viewer.get_json()['remaining_views'] == Config.GUEST_VIEW_LIMIT - 1
    assert len(calls) == 1


def test_slow_request_log_includes_render_database_and_response_metrics(
    feature_app, caplog,
):
    caplog.set_level(logging.WARNING, logger='studyhub.app')

    response = feature_app.test_client().get('/_performance-log-test')

    assert response.status_code == 200
    slow_logs = [
        record.getMessage()
        for record in caplog.records
        if 'slow_request' in record.getMessage()
        and 'endpoint=_performance_log_test' in record.getMessage()
    ]
    assert len(slow_logs) == 1
    log = slow_logs[0]
    assert 'db_execute_ms=' in log
    assert 'db_fetches=' in log
    assert 'db_fetch_ms=' in log
    assert 'db_pool_metrics=' in log
    assert 'template_timings=' in log
    assert 'storage_timings=' in log
    assert 'response_bytes=2' in log


def _slow_template_response():
    from flask import render_template_string

    time.sleep(1.01)
    return render_template_string('ok')


def test_explore_page_uses_existing_public_catalog_and_routes(feature_app):
    client = feature_app.test_client()
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO materials "
        "(title, description, subject_id, category_id, is_active, view_count) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ('Explore fixture material', 'Material for Explore tests.', 1, 1, 1, 3),
    )
    material_id = cursor.lastrowid
    conn.commit()
    close_cursor(cursor)
    conn.close()

    response = client.get('/explore')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<h1 class="h2 fw-bold mb-2">Explore</h1>' in html
    assert 'Search all study materials' in html
    assert 'Recently Added Materials' in html
    assert 'Popular Study Materials' in html
    assert 'Recently Viewed' in html
    assert 'Explore fixture material' in html
    assert 'Materials you preview in this browser will appear here.' in html
    for path in (
        '/notes', '/assignments', '/books', '/practicals',
        '/question-papers', '/important-questions', '/syllabus', '/subjects',
    ):
        assert 'href="{}"'.format(path) in html
    assert 'file_path' not in html

    with client.session_transaction() as current:
        current['guest_session_id'] = 'explore-session'
    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "INSERT INTO guest_views (session_id, material_id, viewed_at) "
        "VALUES (?, ?, ?)",
        ('explore-session', material_id, '2025-01-05 12:00:00'),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    recently_viewed = client.get('/explore')
    recently_viewed_html = recently_viewed.get_data(as_text=True)
    section = re.search(
        r'<section[^>]*aria-labelledby="recently-viewed-title".*?</section>',
        recently_viewed_html,
        re.DOTALL,
    )
    assert recently_viewed.status_code == 200
    assert section
    assert 'Explore fixture material' in section.group(0)
    assert 'href="/material/{}"'.format(material_id) in section.group(0)


def test_mobile_bottom_navigation_has_five_items_and_profile_auth_actions(
    feature_app,
):
    client = feature_app.test_client()
    guest_html = client.get('/').get_data(as_text=True)
    guest_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        guest_html,
        re.DOTALL,
    )

    assert guest_nav
    nav_html = guest_nav.group(0)
    assert len(re.findall(r'studyhub-bottom-nav__item(?=[ "\'])', nav_html)) == 5
    for label in ('Home', 'Search', 'Explore', 'Notices', 'Profile'):
        assert '>{}</span>'.format(label) in nav_html
    assert 'far fa-compass' in nav_html
    profile_menu = nav_html.split('data-studyhub-profile-menu', 1)[1]
    assert 'href="/login"' in profile_menu
    assert 'href="/register"' in profile_menu

    with client.session_transaction() as current:
        current['user_id'] = 1
    signed_in_html = client.get('/').get_data(as_text=True)
    signed_in_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        signed_in_html,
        re.DOTALL,
    ).group(0)
    signed_in_menu = signed_in_nav.split('data-studyhub-profile-menu', 1)[1]
    for path in ('/profile', '/favorites', '/account/login-history', '/logout'):
        assert 'href="{}"'.format(path) in signed_in_menu


def test_bottom_navigation_profile_avatar_uses_current_user_image(feature_app):
    client = feature_app.test_client()

    guest_html = client.get('/').get_data(as_text=True)
    guest_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        guest_html,
        re.DOTALL,
    ).group(0)
    assert 'studyhub-bottom-nav__profile-avatar' in guest_nav
    assert 'far fa-user' in guest_nav
    assert 'studyhub-bottom-nav__profile-avatar is-active' not in guest_nav

    with client.session_transaction() as current:
        current['user_id'] = 1
    signed_in_html = client.get('/').get_data(as_text=True)
    signed_in_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        signed_in_html,
        re.DOTALL,
    ).group(0)
    assert 'far fa-user' in signed_in_nav

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute(
        "UPDATE users SET profile_image = ? WHERE id = ?",
        ('profiles/studyhub-avatar.png', 1),
    )
    conn.commit()
    close_cursor(cursor)
    conn.close()

    photo_html = client.get('/').get_data(as_text=True)
    photo_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        photo_html,
        re.DOTALL,
    ).group(0)
    assert re.search(
        r'<img src="/static/uploads/profiles/studyhub-avatar\.png"\s+'
        r'alt="" aria-hidden="true">',
        photo_nav,
    )
    assert 'studyhub-bottom-nav__profile-avatar is-active' not in photo_nav

    profile_html = client.get('/profile').get_data(as_text=True)
    profile_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        profile_html,
        re.DOTALL,
    ).group(0)
    assert 'studyhub-bottom-nav__profile-avatar is-active' in profile_nav
    assert 'src="/static/uploads/profiles/studyhub-avatar.png"' in profile_nav

    conn = get_connection()
    cursor = get_cursor(conn)
    cursor.execute("UPDATE users SET profile_image = NULL WHERE id = ?", (1,))
    conn.commit()
    close_cursor(cursor)
    conn.close()

    removed_photo_html = client.get('/profile').get_data(as_text=True)
    removed_photo_nav = re.search(
        r'<nav class="studyhub-bottom-nav".*?</nav>',
        removed_photo_html,
        re.DOTALL,
    ).group(0)
    assert 'far fa-user' in removed_photo_nav
    assert 'studyhub-avatar.png' not in removed_photo_nav
    assert 'studyhub-bottom-nav__profile-avatar is-active' in removed_photo_nav


def test_mobile_header_account_controls_remain_desktop_only(feature_app):
    client = feature_app.test_client()
    with client.session_transaction() as current:
        current['user_id'] = 1
    html = client.get('/').get_data(as_text=True)

    assert 'class="dropdown studyhub-header-account" id="notificationWidget"' in html
    assert 'class="dropdown studyhub-header-account"' in html
    stylesheet = open(
        'static/css/studyhub-shell.css',
        encoding='utf-8',
    ).read()
    mobile_rules = stylesheet.split('@media (max-width: 991.98px)', 1)[1]
    assert '.navbar .studyhub-header-account' in mobile_rules
    assert 'display: none !important;' in mobile_rules
    assert '.studyhub-bottom-nav__profile-avatar > img' in mobile_rules
    assert 'object-fit: cover;' in mobile_rules


def test_footer_social_icons_hover_accessibility_and_non_clickable(feature_app):
    client = feature_app.test_client()
    expected_labels = (
        'WhatsApp',
        'Instagram',
        'Telegram',
        'LinkedIn',
        'Facebook',
        'Twitter / X',
    )

    for path in ('/', '/about', '/subjects', '/contact', '/syllabus'):
        response = client.get(path)
        assert response.status_code == 200
        html = response.get_data(as_text=True)

        assert 'footer .social-links .social-icon {' in html
        assert 'transition: color 0.22s ease, transform 0.22s ease;' in html
        assert 'footer .social-links .social-icon:hover,' in html
        assert 'footer .social-links .social-icon:focus-visible {' in html
        assert 'transform: scale(1.16);' in html
        assert 'footer .social-links .social-icon--whatsapp:hover' in html
        assert 'color: #25D366;' in html
        assert 'footer .social-links .social-icon--instagram i {' in html
        assert 'linear-gradient(45deg, #f09433 0%, #e6683c 25%, #dc2743 50%, #cc2366 75%, #833ab4 100%)' in html
        assert '-webkit-text-fill-color: transparent;' in html
        assert 'footer .social-links .social-icon--telegram:hover' in html
        assert 'color: #229ED9;' in html
        assert 'footer .social-links .social-icon--linkedin:hover' in html
        assert 'color: #0A66C2;' in html
        assert 'footer .social-links .social-icon--facebook:hover' in html
        assert 'color: #0866FF;' in html
        assert 'footer .social-links .social-icon--x:hover' in html
        assert 'color: #000000;' in html
        assert 'color: #FFFFFF;' in html
        assert '@media (prefers-reduced-motion: reduce)' in html

        block_match = re.search(
            r'<div class="social-links\b.*?</div>',
            html,
            re.DOTALL,
        )
        assert block_match is not None
        block = block_match.group(0)
        assert '<a ' not in block.lower()
        assert 'href=' not in block.lower()
        assert 'onclick=' not in block.lower()

        for label in expected_labels:
            assert f'aria-label="{label}"' in block
            assert f'title="{label}"' in block
        assert block.count('role="img"') == len(expected_labels)
        assert block.count('tabindex="0"') == len(expected_labels)


def test_public_pages_seo_metadata_complete_on_home_syllabus_contact(
    feature_app, monkeypatch, caplog,
):
    import logging
    import utils.seo as seo_module

    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://college-study-material.onrender.com')
    monkeypatch.setitem(
        feature_app.config,
        'PUBLIC_BASE_URL',
        'https://college-study-material.onrender.com',
    )
    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    seo_module._logged_seo_states.clear()

    client = feature_app.test_client()
    titles = {}
    descriptions = {}

    with caplog.at_level(logging.INFO, logger='studyhub.seo'):
        for path in ('/', '/syllabus', '/contact'):
            response = client.get(path)
            assert response.status_code == 200
            html = response.get_data(as_text=True)
            metadata = _metadata(response)
            expected_url = f'https://college-study-material.onrender.com{path}'
            expected_image = (
                'https://college-study-material.onrender.com/static/images/og-studyhub.png'
            )

            assert sum(item.get('property') == 'og:url' for item in metadata) == 1
            assert sum(item.get('property') == 'og:image' for item in metadata) == 1
            assert sum(item.get('name') == 'twitter:card' for item in metadata) == 1
            assert sum(item.get('name') == 'twitter:image' for item in metadata) == 1
            assert html.count('rel="canonical"') == 1
            assert f'<link rel="canonical" href="{expected_url}">' in html

            assert any(
                item.get('property') == 'og:url'
                and item.get('content') == expected_url
                for item in metadata
            )
            assert any(
                item.get('property') == 'og:image'
                and item.get('content') == expected_image
                for item in metadata
            )
            assert any(
                item.get('property') == 'og:image:secure_url'
                and item.get('content') == expected_image
                for item in metadata
            )
            assert any(
                item.get('name') == 'twitter:card'
                and item.get('content') == 'summary_large_image'
                for item in metadata
            )
            assert any(
                item.get('name') == 'twitter:image'
                and item.get('content') == expected_image
                for item in metadata
            )

            titles[path] = next(
                item['content'] for item in metadata if item.get('property') == 'og:title'
            )
            descriptions[path] = next(
                item['content']
                for item in metadata
                if item.get('property') == 'og:description'
            )

    assert len(set(titles.values())) == 3
    assert len(set(descriptions.values())) == 3
    assert not any(
        'SEO metadata incomplete' in record.getMessage()
        for record in caplog.records
    )


def test_seo_public_origin_safe_fallbacks_and_no_local_leak(
    feature_app, monkeypatch, caplog,
):
    import logging
    import utils.seo as seo_module

    monkeypatch.setitem(feature_app.config, 'TESTING', False)
    monkeypatch.setitem(feature_app.config, 'DEBUG', False)
    monkeypatch.delenv('PUBLIC_BASE_URL', raising=False)
    monkeypatch.delenv('RENDER_EXTERNAL_URL', raising=False)
    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', '')
    monkeypatch.setitem(feature_app.config, 'RENDER_EXTERNAL_URL', '')
    monkeypatch.setitem(feature_app.config, 'IS_RENDER', False)
    monkeypatch.setitem(feature_app.config, 'SERVER_NAME', None)
    monkeypatch.setitem(feature_app.config, 'PREFERRED_URL_SCHEME', 'https')

    client = feature_app.test_client()

    # 1. RENDER_EXTERNAL_URL fallback when PUBLIC_BASE_URL is empty
    seo_module._logged_seo_states.clear()
    monkeypatch.setitem(
        feature_app.config,
        'RENDER_EXTERNAL_URL',
        'https://studyhub-staging.onrender.com/',
    )
    meta = _metadata(client.get('/syllabus'))
    assert any(
        item.get('property') == 'og:url'
        and item.get('content') == 'https://studyhub-staging.onrender.com/syllabus'
        for item in meta
    )
    assert any(
        item.get('property') == 'og:image'
        and item.get('content')
        == 'https://studyhub-staging.onrender.com/static/images/og-studyhub.png'
        for item in meta
    )

    # 2. IS_RENDER canonical Render fallback when both URL vars are empty
    seo_module._logged_seo_states.clear()
    monkeypatch.setitem(feature_app.config, 'RENDER_EXTERNAL_URL', '')
    monkeypatch.setitem(feature_app.config, 'IS_RENDER', True)
    meta = _metadata(client.get('/contact'))
    assert any(
        item.get('property') == 'og:image'
        and item.get('content')
        == 'https://college-study-material.onrender.com/static/images/og-studyhub.png'
        for item in meta
    )

    # 3. Flask HTTPS request fallback (no localhost / insecure hosts)
    seo_module._logged_seo_states.clear()
    monkeypatch.setitem(feature_app.config, 'IS_RENDER', False)
    meta = _metadata(
        client.get(
            '/',
            headers={'Host': 'portal.studyhub.org', 'X-Forwarded-Proto': 'https'},
        ),
    )
    assert any(
        item.get('property') == 'og:url'
        and item.get('content') == 'https://portal.studyhub.org/'
        for item in meta
    )

    # 4. Local loopback suppression in non-debug mode never emits localhost and does not warn
    seo_module._logged_seo_states.clear()
    monkeypatch.setitem(feature_app.config, 'PUBLIC_BASE_URL', 'http://127.0.0.1:5000')
    with caplog.at_level(logging.INFO, logger='studyhub.seo'):
        html = client.get('/', headers={'Host': '127.0.0.1:5000'}).get_data(as_text=True)
    assert 'http://127.0.0.1:5000' not in html
    assert not any(
        record.levelno >= logging.WARNING
        and 'SEO metadata incomplete' in record.getMessage()
        for record in caplog.records
    )
