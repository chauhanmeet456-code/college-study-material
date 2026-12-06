import re
import sqlite3
import pytest
from werkzeug.security import generate_password_hash

from config import Config
from utils.otp import OTPManager, RESULT_SUCCESS


def _init_temp_sqlite_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            profile_image TEXT,
            is_active INTEGER DEFAULT 1,
            deleted_by_user INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME,
            deletion_processed DATETIME
        );
        CREATE TABLE admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            profile_image TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME,
            reset_token TEXT,
            reset_token_expires_at DATETIME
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
            status TEXT DEFAULT 'active',
            ended_by_admin INTEGER DEFAULT 0,
            termination_reason TEXT
        );
        CREATE TABLE login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            device_description TEXT,
            ip_address TEXT,
            login_method TEXT,
            result TEXT,
            failure_reason TEXT,
            related_session_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE failed_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT,
            ip_address TEXT,
            device_description TEXT,
            user_id INTEGER,
            failure_category TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL
        );
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            code TEXT,
            is_active INTEGER DEFAULT 1,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            subject_id INTEGER,
            category_id INTEGER,
            file_name TEXT,
            file_path TEXT,
            file_type TEXT,
            file_size INTEGER,
            uploaded_by INTEGER,
            is_featured INTEGER DEFAULT 0,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            is_active INTEGER DEFAULT 1,
            view_count INTEGER DEFAULT 0,
            download_count INTEGER DEFAULT 0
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
            key TEXT UNIQUE,
            value TEXT,
            updated_at DATETIME
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            material_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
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
        CREATE TABLE contact_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            email TEXT,
            subject TEXT,
            message TEXT,
            is_read INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.execute(
        "INSERT INTO users (id, name, email, password_hash, is_active, deleted_by_user) "
        "VALUES (1, 'Student One', 'student@example.test', ?, 1, 0)",
        (generate_password_hash('SecretPass123!'),),
    )
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) "
        "VALUES (1, 'StudyHub Admin', 'admin', 'studyhubsupport456@gmail.com', ?)",
        (generate_password_hash('AdminPass123!'),),
    )
    conn.execute("INSERT INTO categories (id, name) VALUES (1, 'Notes')")
    conn.execute("INSERT INTO subjects (id, name, code, is_active) VALUES (1, 'OS', 'DI03016061', 1)")
    conn.commit()
    conn.close()


@pytest.fixture
def isolated_https_env(tmp_path, monkeypatch):
    db_path = str(tmp_path / 'https_test.sqlite')
    _init_temp_sqlite_db(db_path)

    original = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'IS_RENDER': Config.IS_RENDER,
        'FORCE_HTTPS': Config.FORCE_HTTPS,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
        'TRUST_PROXY_HEADERS': Config.TRUST_PROXY_HEADERS,
        'PREFERRED_URL_SCHEME': Config.PREFERRED_URL_SCHEME,
        'PUBLIC_BASE_URL': Config.PUBLIC_BASE_URL,
        'GOOGLE_CLIENT_ID': Config.GOOGLE_CLIENT_ID,
        'GOOGLE_CLIENT_SECRET': Config.GOOGLE_CLIENT_SECRET,
    }

    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'SQLITE_DB', db_path)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', True)
    monkeypatch.setattr(Config, 'SECRET_KEY', 'https-test-secret-key')

    yield

    for k, v in original.items():
        monkeypatch.setattr(Config, k, v)


def _make_render_app(monkeypatch, public_base_url='https://college-study-material.onrender.com'):
    from app import create_app

    monkeypatch.setattr(Config, 'IS_RENDER', True)
    monkeypatch.setattr(Config, 'FORCE_HTTPS', True)
    monkeypatch.setattr(Config, 'SESSION_COOKIE_SECURE', True)
    monkeypatch.setattr(Config, 'TRUST_PROXY_HEADERS', True)
    monkeypatch.setattr(Config, 'PREFERRED_URL_SCHEME', 'https')
    monkeypatch.setattr(Config, 'PUBLIC_BASE_URL', public_base_url)
    app = create_app()
    app.config['TESTING'] = True
    return app


def _make_local_http_app(monkeypatch):
    from app import create_app

    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'FORCE_HTTPS', False)
    monkeypatch.setattr(Config, 'SESSION_COOKIE_SECURE', False)
    monkeypatch.setattr(Config, 'TRUST_PROXY_HEADERS', False)
    monkeypatch.setattr(Config, 'PREFERRED_URL_SCHEME', 'http')
    monkeypatch.setattr(Config, 'PUBLIC_BASE_URL', 'http://127.0.0.1:5000')
    app = create_app()
    app.config['TESTING'] = True
    return app


def test_render_proxyfix_recognizes_forwarded_https_and_ip(isolated_https_env, monkeypatch):
    from flask import request, url_for
    from routes.auth import _client_ip

    app = _make_render_app(monkeypatch)

    @app.route('/_test_proxy_diag')
    def _test_proxy_diag():
        return {
            'scheme': request.scheme,
            'is_secure': request.is_secure,
            'host': request.host,
            'remote_addr': request.remote_addr,
            'client_ip': _client_ip(),
            'external_login': url_for('auth.login', _external=True),
        }

    client = app.test_client()
    res = client.get(
        '/_test_proxy_diag',
        headers={
            'Host': 'internal-service:10000',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'college-study-material.onrender.com',
            'X-Forwarded-Port': '443',
            'X-Forwarded-For': '1.2.3.4, 198.51.100.42',
        },
    )
    assert res.status_code == 200
    data = res.get_json()
    assert data['scheme'] == 'https'
    assert data['is_secure'] is True
    assert data['host'] == 'college-study-material.onrender.com'
    # x_for=1 must select the rightmost trusted proxy hop, ignoring spoofed prefix 1.2.3.4
    assert data['remote_addr'] == '198.51.100.42'
    assert data['client_ip'] == '198.51.100.42'
    assert data['external_login'] == 'https://college-study-material.onrender.com/login'


def test_http_to_https_redirect_no_loop_and_preserves_post_and_routes(isolated_https_env, monkeypatch):
    app = _make_render_app(monkeypatch)
    client = app.test_client()

    # 1. External HTTP GET request -> 301 redirect to exact HTTPS URL + query string, no HSTS on plain HTTP
    res_get = client.get(
        '/subjects?page=2',
        base_url='http://college-study-material.onrender.com',
        headers={'X-Forwarded-Proto': 'http'},
    )
    assert res_get.status_code == 301
    assert res_get.headers['Location'] == 'https://college-study-material.onrender.com/subjects?page=2'
    assert 'Strict-Transport-Security' not in res_get.headers

    # 2. External HTTP POST request -> 308 Permanent Redirect preserving POST method & body
    res_post = client.post(
        '/login',
        data={'email': 'student@example.test'},
        base_url='http://college-study-material.onrender.com',
        headers={'X-Forwarded-Proto': 'http'},
    )
    assert res_post.status_code == 308
    assert res_post.headers['Location'] == 'https://college-study-material.onrender.com/login'
    assert 'Strict-Transport-Security' not in res_post.headers

    # 3. Forwarded HTTPS request -> 200 OK (NO redirect loop!) and includes HSTS + security headers
    res_https = client.get(
        '/subjects?page=2',
        base_url='http://college-study-material.onrender.com',
        headers={'X-Forwarded-Proto': 'https'},
    )
    assert res_https.status_code == 200
    assert res_https.headers.get('Strict-Transport-Security') == 'max-age=31536000; includeSubDomains'
    assert res_https.headers.get('X-Content-Type-Options') == 'nosniff'
    assert res_https.headers.get('X-Frame-Options') == 'SAMEORIGIN'
    assert res_https.headers.get('Referrer-Policy') == 'strict-origin-when-cross-origin'

    # 4. Render internal /healthz over plain HTTP -> 200 OK without redirect and without HSTS
    res_health = client.get(
        '/healthz',
        base_url='http://10.0.0.5:10000',
        headers={'X-Forwarded-Proto': 'http'},
    )
    assert res_health.status_code == 200
    assert 'Strict-Transport-Security' not in res_health.headers


def test_local_http_development_works_without_https_redirect_or_hsts(isolated_https_env, monkeypatch):
    app = _make_local_http_app(monkeypatch)
    assert app.config['SESSION_COOKIE_SECURE'] is False
    assert app.config['REMEMBER_COOKIE_SECURE'] is False
    assert app.config['SESSION_COOKIE_HTTPONLY'] is True
    assert app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'
    assert app.config['FORCE_HTTPS'] is False
    assert app.config['PREFERRED_URL_SCHEME'] == 'http'

    client = app.test_client()
    res = client.get('/', base_url='http://127.0.0.1:5000')
    assert res.status_code == 200
    assert 'Strict-Transport-Security' not in res.headers


def test_secure_cookies_login_otp_session_persistence_and_logout_over_https(isolated_https_env, monkeypatch):
    sent_otps = []
    monkeypatch.setattr(OTPManager, 'is_configured', staticmethod(lambda: True))

    def fake_send_otp(email, otp, purpose='login'):
        sent_otps.append((email, otp, purpose))
        return RESULT_SUCCESS

    monkeypatch.setattr(OTPManager, 'send_otp_email', staticmethod(fake_send_otp))

    app = _make_render_app(monkeypatch)
    assert app.config['SESSION_COOKIE_SECURE'] is True
    assert app.config['SESSION_COOKIE_HTTPONLY'] is True
    assert app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'
    assert app.config['REMEMBER_COOKIE_SECURE'] is True
    assert app.config['REMEMBER_COOKIE_HTTPONLY'] is True
    assert app.config['REMEMBER_COOKIE_SAMESITE'] == 'Lax'

    client = app.test_client()
    https_headers = {'X-Forwarded-Proto': 'https'}
    https_base = 'https://college-study-material.onrender.com'

    # Step 1: Load login page over HTTPS to get CSRF token & Secure session cookie
    login_get = client.get('/login', base_url=https_base, headers=https_headers)
    assert login_get.status_code == 200
    set_cookies_init = '\n'.join(login_get.headers.getlist('Set-Cookie'))
    assert 'Secure' in set_cookies_init
    assert 'HttpOnly' in set_cookies_init
    assert 'SameSite=Lax' in set_cookies_init

    # Over HTTPS, the Secure cookie is sent back and preserves the CSRF token
    with client.session_transaction(base_url=https_base) as sess:
        csrf = sess['_csrf_token']

    # Step 2: Submit password over HTTPS -> triggers OTP email
    cred_res = client.post(
        '/login',
        data={
            'csrf_token': csrf,
            'email': 'student@example.test',
            'password': 'SecretPass123!',
        },
        base_url=https_base,
        headers=https_headers,
    )
    assert cred_res.status_code == 200
    assert len(sent_otps) == 1
    otp_code = sent_otps[0][1]

    # Step 3: Verify OTP -> sets authenticated session cookie with Secure/HttpOnly/SameSite=Lax
    otp_res = client.post(
        '/login',
        data={'csrf_token': csrf, 'otp': otp_code},
        base_url=https_base,
        headers=https_headers,
    )
    assert otp_res.status_code == 302
    assert otp_res.headers['Location'] in ('/', 'https://college-study-material.onrender.com/')
    set_cookies_login = '\n'.join(otp_res.headers.getlist('Set-Cookie'))
    assert 'Secure' in set_cookies_login
    assert 'HttpOnly' in set_cookies_login
    assert 'SameSite=Lax' in set_cookies_login

    # Step 4: Authenticated session persists across protected HTTPS pages
    profile_res = client.get('/profile', base_url=https_base, headers=https_headers)
    assert profile_res.status_code == 200
    assert b'Student One' in profile_res.data

    # Step 5: Logout clears session cleanly
    logout_res = client.get('/logout', base_url=https_base, headers=https_headers)
    assert logout_res.status_code == 302
    profile_after = client.get('/profile', base_url=https_base, headers=https_headers)
    assert profile_after.status_code == 302
    assert '/login' in profile_after.headers['Location']


def test_google_oauth_callback_uses_https_and_completes_over_render(isolated_https_env, monkeypatch):
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'test-client-id')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'test-client-secret')
    # Even if PUBLIC_BASE_URL is left empty on Render, Render default HTTPS origin is used
    app = _make_render_app(monkeypatch, public_base_url='')

    class FakeGoogle:
        captured_redirect_uri = None
        profile = {
            'sub': 'google-https-sub-1',
            'email': 'student@example.test',
            'email_verified': True,
            'name': 'Student One',
        }

        def authorize_redirect(self, redirect_uri):
            self.captured_redirect_uri = redirect_uri
            from flask import redirect
            return redirect('https://accounts.google.com/o/oauth2/v2/auth?state=xyz')

        def authorize_access_token(self):
            return {'userinfo': self.profile}

    fake_google = FakeGoogle()
    app.extensions['google_oauth_client'] = fake_google

    client = app.test_client()
    https_headers = {'X-Forwarded-Proto': 'https'}
    base = 'https://college-study-material.onrender.com'

    start = client.get('/google', base_url=base, headers=https_headers)
    assert start.status_code == 302
    assert fake_google.captured_redirect_uri == 'https://college-study-material.onrender.com/google/callback'

    cb = client.get('/google/callback?state=xyz', base_url=base, headers=https_headers)
    assert cb.status_code == 302
    profile_res = client.get('/profile', base_url=base, headers=https_headers)
    assert profile_res.status_code == 200
    assert b'Student One' in profile_res.data


def test_canonical_urls_admin_reset_link_and_no_mixed_content_on_https(isolated_https_env, monkeypatch):
    app = _make_render_app(monkeypatch)
    client = app.test_client()
    https_headers = {'X-Forwarded-Proto': 'https'}
    base = 'http://college-study-material.onrender.com'

    for path in ('/', '/subjects', '/notes', '/login'):
        res = client.get(path, base_url=base, headers=https_headers)
        assert res.status_code == 200
        html = res.get_data(as_text=True)
        # Ensure canonical URL uses https://
        if '<link rel="canonical"' in html:
            assert 'href="https://college-study-material.onrender.com' in html
        # Ensure no mixed-content http:// resources (ignoring SVG XML namespace URIs)
        http_matches = [
            m for m in re.findall(r'(?:src|href|action)=["\']([^"\']+)["\']', html, flags=re.IGNORECASE)
            if m.lower().startswith('http://')
        ]
        assert http_matches == [], f'Mixed-content http:// attributes found on {path}: {http_matches}'

    # Admin forgot-password external reset link must use https:// behind Render proxy
    with app.test_request_context(
        '/admin/forgot-password',
        base_url='https://college-study-material.onrender.com',
    ):
        from flask import url_for
        reset_url = url_for('admin.admin_reset_password', token='abc123', _external=True)
        assert reset_url == 'https://college-study-material.onrender.com/admin/reset-password/abc123'
