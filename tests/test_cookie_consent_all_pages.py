"""Tests for global cookie consent interactivity, CSRF presence, and persistence."""

import re

import pytest
from pathlib import Path

from config import Config
from models.admin import Admin
from utils.cookie_consent import COOKIE_NAME, get_cookie_preferences
from utils.database import close_cursor, get_connection, get_cursor


def _csrf_meta(html):
    match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    return match.group(1) if match else None


@pytest.fixture
def cookie_app(tmp_path):
    from app import create_app

    saved = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
    }
    import sqlite3
    from werkzeug.security import generate_password_hash

    db_file = tmp_path / 'cookie_consent.sqlite'
    Config.USE_SQLITE = True
    Config.USE_POSTGRES = False
    Config.SQLITE_DB = str(db_file)
    Config.RUN_SCHEMA_EXTENSIONS = True
    Config.SECRET_KEY = 'cookie-test-secret'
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
            name TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, profile_image TEXT DEFAULT 'default.png',
            is_active INTEGER DEFAULT 1, is_verified INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME DEFAULT NULL, deleted_by_user INTEGER DEFAULT 0,
            deletion_processed DATETIME DEFAULT NULL
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE, description TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO categories (name, description) VALUES ('Notes', 'Class notes'), ('Book', 'Books');
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, code TEXT UNIQUE, description TEXT, icon TEXT,
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO subjects (name, code, description, icon, is_active) VALUES ('Algorithms', 'CS301', 'Algorithms', 'fa-book', 1);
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
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE, value TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) VALUES (1, 'Admin', 'admin', 'admin@studyhub.edu', ?)",
        (generate_password_hash('AdminPass#123'),),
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


def test_cookie_consent_z_index_and_modal_layering():
    css = (
        Path(__file__).resolve().parents[1] / 'static' / 'css' / 'cookie-consent.css'
    ).read_text(encoding='utf-8')
    assert 'z-index: 1040;' in css
    assert '#cookieSettingsModal {\n    z-index: 1065;\n}' in css or 'z-index: 1065;' in css


@pytest.mark.parametrize(
    'path',
    [
        '/',
        '/login',
        '/register',
        '/forgot-password',
        '/about',
        '/contact',
        '/subjects',
        '/syllabus',
        '/notes',
        '/books',
        '/search',
        '/privacy-policy',
    ],
)
def test_direct_page_loads_expose_cookie_consent_csrf_and_modal_controls(cookie_app, path):
    client = cookie_app.test_client()
    resp = client.get(path)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    token = _csrf_meta(html)
    assert token, f'Missing csrf-token meta tag on {path}'
    assert 'data-cookie-consent-url="/api/cookie-consent"' in html
    assert 'id="cookieConsentBanner"' in html
    assert 'id="cookieSettingsModal"' in html
    assert 'id="preferenceCookies"' in html
    assert 'id="saveCookieSettings"' in html
    assert 'data-cookie-choice="accept"' in html
    assert 'data-cookie-choice="reject"' in html
    assert 'data-cookie-settings' in html


def test_cookie_consent_saves_from_login_and_persists_across_pages(cookie_app):
    # 1. Accept All directly from /login
    client1 = cookie_app.test_client()
    login_html = client1.get('/login').get_data(as_text=True)
    csrf1 = _csrf_meta(login_html)
    assert csrf1

    accept_resp = client1.post(
        '/api/cookie-consent',
        json={'choice': 'accept', 'preferences': True},
        headers={'X-CSRF-Token': csrf1, 'Accept': 'application/json'},
    )
    assert accept_resp.status_code == 200
    assert accept_resp.get_json() == {
        'success': True,
        'preferences': {'necessary': True, 'preferences': True},
    }
    # Verify persisted across refresh and navigation
    for p in ('/login', '/', '/subjects', '/contact'):
        html = client1.get(p).get_data(as_text=True)
        assert 'id="cookieConsentBanner"' not in html
        assert 'data-preferences-enabled="true"' in html
        assert 'id="preferenceCookies"' in html

    # 2. Reject Optional from /login keeps optional cookies disabled
    client2 = cookie_app.test_client()
    csrf2 = _csrf_meta(client2.get('/login').get_data(as_text=True))
    reject_resp = client2.post(
        '/api/cookie-consent',
        json={'choice': 'reject', 'preferences': False},
        headers={'X-CSRF-Token': csrf2, 'Accept': 'application/json'},
    )
    assert reject_resp.status_code == 200
    assert reject_resp.get_json()['preferences'] == {'necessary': True, 'preferences': False}
    assert 'id="cookieConsentBanner"' not in client2.get('/login').get_data(as_text=True)
    assert 'data-preferences-enabled="false"' in client2.get('/').get_data(as_text=True)

    # 3. Granular settings toggle Save Preferences works from /login
    client3 = cookie_app.test_client()
    csrf3 = _csrf_meta(client3.get('/login').get_data(as_text=True))
    save_resp = client3.post(
        '/api/cookie-consent',
        json={'choice': 'settings', 'preferences': True},
        headers={'X-CSRF-Token': csrf3, 'Accept': 'application/json'},
    )
    assert save_resp.status_code == 200
    cookie = client3.get_cookie(COOKIE_NAME)
    assert cookie is not None
    with cookie_app.app_context():
        assert get_cookie_preferences(cookie.value) == {
            'necessary': True,
            'preferences': True,
        }


def test_admin_pages_include_working_cookie_consent(cookie_app):
    client = cookie_app.test_client()
    with client.session_transaction() as sess:
        sess['admin_id'] = 1
        sess['admin_name'] = 'Admin'
    resp = client.get('/admin/dashboard')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    token = _csrf_meta(html)
    assert token
    assert 'id="cookieConsentBanner"' in html
    save_resp = client.post(
        '/api/cookie-consent',
        json={'choice': 'settings', 'preferences': False},
        headers={'X-CSRF-Token': token, 'Accept': 'application/json'},
    )
    assert save_resp.status_code == 200
    assert 'id="cookieConsentBanner"' not in client.get('/admin/dashboard').get_data(as_text=True)


def test_templates_use_single_bootstrap_and_guarded_alert_lifecycle():
    root = Path(__file__).resolve().parents[1]
    studyhub_js = (root / 'static' / 'js' / 'studyhub.js').read_text(encoding='utf-8')
    assert 'function initFlashAlerts()' in studyhub_js
    assert 'studyhubAlertCloseStarted' in studyhub_js
    assert 'close.bs.alert' in studyhub_js
    assert 'closed.bs.alert' in studyhub_js
    assert 'bootstrap.Alert.getOrCreateInstance' in studyhub_js
    assert 'new bootstrap.Alert' not in studyhub_js

    templates_with_bootstrap = (
        'templates/base.html',
        'templates/admin/base.html',
        'templates/admin/login.html',
        'templates/auth/login.html',
        'templates/auth/register.html',
        'templates/auth/forgot_password.html',
        'templates/auth/reset_password.html',
    )
    for rel_path in templates_with_bootstrap:
        content = (root / rel_path).read_text(encoding='utf-8')
        assert content.count('bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js') == 1, rel_path
        assert 'new bootstrap.Alert' not in content, rel_path
        assert 'js/studyhub.js' in content, rel_path
