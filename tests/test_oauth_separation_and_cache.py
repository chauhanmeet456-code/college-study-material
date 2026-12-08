"""Tests for separated Google OAuth login/register flows and safe public caching."""

import sqlite3
import time
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.flask_client import OAuth
from flask import redirect

from config import Config
from models.material import Favorite, Material
from models.message import Announcement
from models.oauth_account import OAuthAccount
from models.subject import Category, Subject
from models.user import User
from utils.cache import (
    SafeTTLCache,
    cache_clear,
    cache_get,
    cache_set,
    get_cache_metrics,
)
from utils.database import get_connection, get_cursor, close_cursor


@pytest.fixture()
def oauth_cache_app(tmp_path, monkeypatch):
    """Isolated Flask app with SQLite schema supporting separated OAuth and cache tests."""
    from app import create_app

    db_path = str(tmp_path / 'oauth_cache.sqlite')
    original = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'IS_RENDER': Config.IS_RENDER,
        'FORCE_HTTPS': Config.FORCE_HTTPS,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
        'PUBLIC_BASE_URL': Config.PUBLIC_BASE_URL,
        'GOOGLE_CLIENT_ID': Config.GOOGLE_CLIENT_ID,
        'GOOGLE_CLIENT_SECRET': Config.GOOGLE_CLIENT_SECRET,
        'CACHE_ENABLED': Config.CACHE_ENABLED,
        'CACHE_REDIS_URL': Config.CACHE_REDIS_URL,
    }

    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'SQLITE_DB', db_path)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', True)
    monkeypatch.setattr(Config, 'SECRET_KEY', 'oauth-cache-test-secret')
    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'FORCE_HTTPS', False)
    monkeypatch.setattr(Config, 'SESSION_COOKIE_SECURE', False)
    monkeypatch.setattr(Config, 'PUBLIC_BASE_URL', 'https://studyhub.example')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'web-client-id')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'web-client-secret')
    monkeypatch.setattr(Config, 'CACHE_ENABLED', True)
    monkeypatch.setattr(Config, 'CACHE_REDIS_URL', '')

    conn = sqlite3.connect(db_path)
    conn.executescript("""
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
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_activity_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            expires_at DATETIME,
            revoked_at DATETIME DEFAULT NULL,
            logout_at DATETIME DEFAULT NULL,
            status TEXT DEFAULT 'active',
            termination_reason TEXT DEFAULT NULL,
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
            failure_reason TEXT DEFAULT NULL,
            related_session_id INTEGER DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE failed_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER DEFAULT NULL,
            email_masked TEXT,
            ip_address TEXT,
            device_description TEXT,
            failure_category TEXT,
            rate_limited INTEGER DEFAULT 0,
            attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP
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
            published_at DATETIME DEFAULT NULL,
            link TEXT DEFAULT NULL,
            audience TEXT DEFAULT 'active',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            material_id INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, material_id)
        );
        CREATE TABLE guest_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            material_id INTEGER NOT NULL,
            viewed_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE guest_downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            material_id INTEGER NOT NULL,
            downloaded_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO categories (id, name, description) VALUES
            (1, 'Notes', 'Class notes'),
            (2, 'Book', 'Books');
        INSERT INTO subjects (id, name, code, description, is_active) VALUES
            (1, 'Physics', 'PHY101', 'Physics notes', 1);
        INSERT INTO materials
            (id, title, description, subject_id, category_id, file_name, file_path, file_type, is_featured, is_active)
            VALUES (1, 'Optics Notes', 'Wave optics', 1, 1, 'optics.pdf', 'uploads/optics.pdf', 'pdf', 1, 1);
        INSERT INTO announcements (id, title, description, is_active) VALUES
            (1, 'Exam Notice', 'Midterm next week', 1);
        INSERT INTO users (id, name, email, password_hash, is_active) VALUES
            (1, 'Existing Google User', 'linked@example.test', 'x', 1),
            (2, 'Second User', 'second@example.test', 'x', 1);
    """)
    conn.commit()
    conn.close()

    app = create_app()
    app.config.update(TESTING=True, CACHE_IN_TESTING=True)

    # Link user 1 cleanly after ensure_schema_extensions() created user_oauth_accounts
    OAuthAccount.link_user(1, 'google', 'sub-linked-1')
    cache_clear()

    yield app

    cache_clear()
    for k, v in original.items():
        monkeypatch.setattr(Config, k, v)


def _install_fake_google(app, profile, fixed_state='oauth-state-1'):
    class _FakeGoogle:
        def authorize_redirect(self, redirect_uri):
            return redirect(
                f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state={fixed_state}'
            )

        def authorize_access_token(self):
            return {'userinfo': profile}

    app.extensions['google_oauth_client'] = _FakeGoogle()


# ---------------------------------------------------------------------------
# PART 1 TESTS: Google OAuth Flow Separation
# ---------------------------------------------------------------------------

def test_google_login_authenticates_existing_linked_account(oauth_cache_app):
    """1. Existing linked Google user logs in successfully from /login -> /google."""
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-linked-1',
        'email': 'linked@example.test',
        'email_verified': True,
        'name': 'Existing Google User',
    }, fixed_state='state-login-ok')

    client = oauth_cache_app.test_client()
    r1 = client.get('/google')
    assert r1.status_code == 302
    r2 = client.get('/google/callback?state=state-login-ok', follow_redirects=True)
    assert r2.status_code == 200
    assert 'Login successful!' in r2.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert sess.get('user_id') == 1
        assert sess.get('session_token')


def test_google_login_rejects_unregistered_account_and_never_auto_registers(oauth_cache_app):
    """2. Unknown Google email from /login is rejected without creating user or OAuth link."""
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-unknown-999',
        'email': 'stranger@example.test',
        'email_verified': True,
        'name': 'Stranger',
    }, fixed_state='state-login-unknown')

    client = oauth_cache_app.test_client()
    assert client.get('/google').status_code == 302
    res = client.get('/google/callback?state=state-login-unknown', follow_redirects=False)
    assert res.status_code == 302
    assert res.headers['Location'].endswith('/login')

    html = client.get('/login').get_data(as_text=True)
    assert 'Account not found. Please register first.' in html
    assert OAuthAccount.get_user_by_email('stranger@example.test') is None
    assert OAuthAccount.get_user('google', 'sub-unknown-999') is None
    with client.session_transaction() as sess:
        assert sess.get('user_id') is None


def test_google_register_creates_user_and_logs_in_automatically(oauth_cache_app):
    """3 & 4. /google/register creates new user + OAuth link and establishes authenticated session."""
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-new-user-77',
        'email': 'fresh.student@example.test',
        'email_verified': True,
        'name': 'Fresh Student',
    }, fixed_state='state-reg-new')

    client = oauth_cache_app.test_client()
    r_start = client.get('/google/register')
    assert r_start.status_code == 302

    r_cb = client.get('/google/callback?state=state-reg-new', follow_redirects=False)
    assert r_cb.status_code == 302
    assert r_cb.headers['Location'].endswith('/')

    with client.session_transaction() as sess:
        uid = sess.get('user_id')
        assert uid is not None
        assert sess.get('session_token')

    home_html = client.get('/').get_data(as_text=True)
    assert 'Account created successfully! Welcome to StudyHub.' in home_html

    user = OAuthAccount.get_user('google', 'sub-new-user-77')
    assert user is not None
    assert user['id'] == uid
    assert user['email'] == 'fresh.student@example.test'


def test_google_register_rejects_existing_account_without_logging_in(oauth_cache_app):
    """5. Duplicate registration from /register shows warning and does NOT log user in."""
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-second-999',
        'email': 'second@example.test',
        'email_verified': True,
        'name': 'Second User',
    }, fixed_state='state-reg-dup')

    client = oauth_cache_app.test_client()
    assert client.get('/google/register').status_code == 302
    r_cb = client.get('/google/callback?state=state-reg-dup', follow_redirects=False)
    assert r_cb.status_code == 302
    assert r_cb.headers['Location'].endswith('/login')

    login_html = client.get('/login').get_data(as_text=True)
    assert 'Account already exists. Please login instead.' in login_html
    with client.session_transaction() as sess:
        assert sess.get('user_id') is None
    assert OAuthAccount.get_user('google', 'sub-second-999') is None


def test_google_register_handles_concurrent_duplicate_integrity_error(oauth_cache_app, monkeypatch):
    """5b. Concurrent duplicate registration hitting IntegrityError rolls back cleanly without session."""
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-race-1',
        'email': 'race@example.test',
        'email_verified': True,
        'name': 'Race User',
    }, fixed_state='state-reg-race')

    def _raise_integrity(*args, **kwargs):
        raise sqlite3.IntegrityError('UNIQUE constraint failed: users.email')

    monkeypatch.setattr(OAuthAccount, 'create_google_user', _raise_integrity)

    client = oauth_cache_app.test_client()
    client.get('/google/register')
    r_cb = client.get('/google/callback?state=state-reg-race', follow_redirects=True)
    assert r_cb.status_code == 200
    assert 'Account already exists. Please login instead.' in r_cb.get_data(as_text=True)
    with client.session_transaction() as sess:
        assert sess.get('user_id') is None


def test_oauth_state_nonce_and_flow_tampering_prevention(oauth_cache_app):
    """6 & 7. Real Authlib state/nonce validation and server-side flow binding reject tampering."""
    oauth = OAuth()
    oauth.init_app(oauth_cache_app)
    oauth.register(
        name='google',
        client_id='web-client-id',
        client_secret='web-client-secret',
        authorize_url='https://accounts.google.com/o/oauth2/v2/auth',
        access_token_url='https://oauth2.googleapis.com/token',
        client_kwargs={'scope': 'openid email profile'},
    )
    oauth_cache_app.extensions['google_oauth_client'] = oauth.create_client('google')

    client = oauth_cache_app.test_client()
    auth_resp = client.get('/google')
    qs = parse_qs(urlparse(auth_resp.headers['Location']).query)
    assert 'nonce' in qs and qs['nonce'][0]
    real_state = qs['state'][0]

    with client.session_transaction() as sess:
        assert sess.get(f'_state_google_{real_state}')
        assert sess['google_oauth_state_flows'][real_state]['flow'] == 'login'

    # Mismatched state is rejected
    bad_state_resp = client.get('/google/callback?code=c1&state=wrong-state')
    assert bad_state_resp.status_code == 302
    assert bad_state_resp.headers['Location'].endswith('/login')

    # Tampered query param (?flow=register) cannot switch a /google login flow into registration!
    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-attacker',
        'email': 'attacker@example.test',
        'email_verified': True,
        'name': 'Attacker',
    }, fixed_state='state-login-tamper')

    client2 = oauth_cache_app.test_client()
    client2.get('/google')
    tamper_resp = client2.get(
        '/google/callback?state=state-login-tamper&flow=register&mode=register',
        follow_redirects=True,
    )
    assert tamper_resp.status_code == 200
    assert 'Account not found. Please register first.' in tamper_resp.get_data(as_text=True)
    assert OAuthAccount.get_user_by_email('attacker@example.test') is None

    # Direct callback without initiating /google or /google/register is rejected cleanly
    client3 = oauth_cache_app.test_client()
    direct_resp = client3.get('/google/callback?state=state-login-tamper&flow=register', follow_redirects=True)
    assert 'Your sign-in session expired or did not match. Please try again.' in direct_resp.get_data(as_text=True)
    assert OAuthAccount.get_user_by_email('attacker@example.test') is None


def test_google_oauth_cancelled_expired_invalid_client_and_multitab_flows(oauth_cache_app):
    """Verify cancelled OAuth, expired/invalid OAuth responses, and multi-tab state isolation."""
    from authlib.integrations.base_client.errors import MismatchingStateError, OAuthError

    # 1. Cancelled Google OAuth on /register returns to /register with clear message
    class _CancelledGoogle:
        def authorize_redirect(self, redirect_uri):
            return redirect(
                f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state=state-cancel-reg'
            )

        def authorize_access_token(self):
            raise OAuthError(error='access_denied', description='User denied access')

    oauth_cache_app.extensions['google_oauth_client'] = _CancelledGoogle()
    client = oauth_cache_app.test_client()
    assert client.get('/google/register').status_code == 302
    r_cancel = client.get('/google/callback?error=access_denied&state=state-cancel-reg', follow_redirects=False)
    assert r_cancel.status_code == 302
    assert r_cancel.headers['Location'].endswith('/register')
    assert 'Google sign-in was cancelled.' in client.get('/register').get_data(as_text=True)

    # 2. Expired / mismatched state shows session expired message
    class _MismatchGoogle:
        def authorize_redirect(self, redirect_uri):
            return redirect(f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state=s-m')

        def authorize_access_token(self):
            raise MismatchingStateError()

    oauth_cache_app.extensions['google_oauth_client'] = _MismatchGoogle()
    client.get('/google')
    r_mm = client.get('/google/callback?state=s-m', follow_redirects=True)
    assert 'Your sign-in session expired or did not match. Please try again.' in r_mm.get_data(as_text=True)

    # 3. Expired auth code (invalid_grant)
    class _ExpiredCodeGoogle:
        def authorize_redirect(self, redirect_uri):
            return redirect(f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state=s-ig')

        def authorize_access_token(self):
            raise OAuthError(error='invalid_grant', description='Malformed or expired code')

    oauth_cache_app.extensions['google_oauth_client'] = _ExpiredCodeGoogle()
    client.get('/google')
    r_ig = client.get('/google/callback?code=bad&state=s-ig', follow_redirects=True)
    assert 'Google authorization expired or was already used. Please try again.' in r_ig.get_data(as_text=True)

    # 4. Misconfigured client secret (invalid_client) shows safe config notice without leaking secret
    class _InvalidClientGoogle:
        def authorize_redirect(self, redirect_uri):
            return redirect(f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state=s-ic')

        def authorize_access_token(self):
            raise OAuthError(error='invalid_client', description='secret=never-expose-me')

    oauth_cache_app.extensions['google_oauth_client'] = _InvalidClientGoogle()
    client.get('/google')
    r_ic = client.get('/google/callback?code=c&state=s-ic', follow_redirects=True)
    ic_html = r_ic.get_data(as_text=True)
    assert 'Google sign-in is temporarily unavailable due to OAuth configuration.' in ic_html
    assert 'never-expose-me' not in ic_html

    # 5. Multi-tab: starting /google (state-tab1) then /google/register (state-tab2) still allows state-tab1 login
    class _MultiTabGoogle:
        counter = 0

        def authorize_redirect(self, redirect_uri):
            _MultiTabGoogle.counter += 1
            return redirect(
                f'https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={redirect_uri}&state=tab-state-{_MultiTabGoogle.counter}'
            )

        def authorize_access_token(self):
            return {
                'userinfo': {
                    'sub': 'sub-linked-1',
                    'email': 'linked@example.test',
                    'email_verified': True,
                    'name': 'Existing Google User',
                }
            }

    oauth_cache_app.extensions['google_oauth_client'] = _MultiTabGoogle()
    mt_client = oauth_cache_app.test_client()
    mt_client.get('/google')           # tab-state-1 -> login
    mt_client.get('/google/register')  # tab-state-2 -> register (overwrites single key, keeps state_flows)
    r_mt = mt_client.get('/google/callback?state=tab-state-1', follow_redirects=False)
    assert r_mt.status_code == 302
    assert r_mt.headers['Location'].endswith('/')
    with mt_client.session_transaction() as sess:
        assert sess.get('user_id') == 1


def test_google_oauth_session_persistence_and_local_vs_render_urls(oauth_cache_app, monkeypatch):
    """Verify authenticated session persists on /profile and callback URLs for localhost & Render."""
    from utils.google_oauth import google_callback_uri, google_oauth_enabled

    _install_fake_google(oauth_cache_app, {
        'sub': 'sub-linked-1',
        'email': 'linked@example.test',
        'email_verified': True,
        'name': 'Existing Google User',
    }, fixed_state='state-persist')

    client = oauth_cache_app.test_client()
    client.get('/google')
    cb = client.get('/google/callback?state=state-persist', follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers['Location'].endswith('/')

    # Session persists across subsequent authenticated requests
    prof = client.get('/profile')
    assert prof.status_code == 200
    assert 'Existing Google User' in prof.get_data(as_text=True)

    # Localhost development URL check
    monkeypatch.setitem(oauth_cache_app.config, 'PUBLIC_BASE_URL', 'http://127.0.0.1:5000')
    monkeypatch.setitem(oauth_cache_app.config, 'IS_RENDER', False)
    with oauth_cache_app.test_request_context():
        assert google_oauth_enabled() is True
        assert google_callback_uri() == 'http://127.0.0.1:5000/google/callback'

    # Render production URL check (both explicit and fallback)
    monkeypatch.setitem(oauth_cache_app.config, 'IS_RENDER', True)
    monkeypatch.setitem(oauth_cache_app.config, 'PUBLIC_BASE_URL', '')
    with oauth_cache_app.test_request_context():
        assert google_oauth_enabled() is True
        assert google_callback_uri() == 'https://college-study-material.onrender.com/google/callback'


# ---------------------------------------------------------------------------
# PART 2 & 3 TESTS: Safe Cache Implementation
# ---------------------------------------------------------------------------

def test_cache_hit_miss_and_zero_db_homepage_hit(oauth_cache_app, monkeypatch):
    """8. First request misses DB and populates cache; subsequent reads hit cache without DB."""
    import routes.main as main_routes

    cache_clear()
    before = get_cache_metrics()

    client = oauth_cache_app.test_client()
    r1 = client.get('/')
    assert r1.status_code == 200
    assert 'Exam Notice' in r1.get_data(as_text=True)
    assert 'Optics Notes' in r1.get_data(as_text=True)
    after_miss = get_cache_metrics()
    assert after_miss['misses'] > before['misses']
    assert after_miss['sets'] > before['sets']

    # Spy on sqlite3.connect so main_routes.get_connection stays unpatched and verify 0 DB opens!
    db_connects = []
    real_connect = sqlite3.connect

    def _counting_connect(*args, **kwargs):
        db_connects.append(args[0] if args else '')
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, 'connect', _counting_connect)
    r2 = client.get('/')
    assert r2.status_code == 200
    assert 'Exam Notice' in r2.get_data(as_text=True)
    assert db_connects == []
    after_hit = get_cache_metrics()
    assert after_hit['hits'] > after_miss['hits']

    # Model-level read caching: Announcement / Subject / Category / Material
    assert len(Announcement.get_all_active(limit=1)) == 1
    assert len(Subject.get_all()) == 1
    assert len(Category.get_all()) == 2
    assert Material.get_by_id(1)['title'] == 'Optics Notes'


def test_cache_invalidation_after_create_update_delete(oauth_cache_app):
    """9. Creating, updating, or deleting announcements/subjects/materials/categories invalidates cache."""
    cache_clear()
    client = oauth_cache_app.test_client()

    # Warm caches
    assert 'Exam Notice' in client.get('/').get_data(as_text=True)
    assert Announcement.get_all_active(limit=5)[0]['title'] == 'Exam Notice'
    assert Material.get_by_id(1)['title'] == 'Optics Notes'

    # Update announcement -> homepage and announcement cache must reflect new title immediately
    Announcement.update(1, title='Updated Exam Schedule', description='Room 204', is_active=1)
    assert Announcement.get_all_active(limit=5)[0]['title'] == 'Updated Exam Schedule'
    assert 'Updated Exam Schedule' in client.get('/').get_data(as_text=True)

    # Create material -> latest materials and subject counts invalidate immediately
    new_mat_id = Material.create(
        'Quantum Notes', 'QM intro', 1, 1, 'qm.pdf', 'uploads/qm.pdf', 'pdf', 100, is_featured=1, is_active=1
    )
    home_html = client.get('/').get_data(as_text=True)
    assert 'Quantum Notes' in home_html

    # Delete material -> invalidated immediately
    Material.delete(new_mat_id)
    assert Material.get_by_id(new_mat_id) is None
    assert 'Quantum Notes' not in client.get('/').get_data(as_text=True)

    # Subject + Category invalidation
    subj_id = Subject.create('Chemistry', 'CHEM101', 'Organic', 'fa-flask')
    assert any(s['code'] == 'CHEM101' for s in Subject.get_all())
    Subject.update(subj_id, name='Chemistry Updated')
    assert Subject.get_by_id(subj_id)['name'] == 'Chemistry Updated'
    Subject.delete(subj_id)
    assert Subject.get_by_id(subj_id) is None

    cat_id = Category.create('Lab Manual', 'Manuals')
    assert any(c['name'] == 'Lab Manual' for c in Category.get_all())
    Category.delete(cat_id)
    assert all(c['id'] != cat_id for c in Category.get_all())


def test_cache_unavailable_and_redis_error_graceful_fallback(oauth_cache_app, monkeypatch):
    """10. Unavailable Redis or disabled cache falls back smoothly to memory/DB without errors."""
    class _BrokenRedis:
        def get(self, *args, **kwargs):
            raise ConnectionError('Redis unreachable')

        def setex(self, *args, **kwargs):
            raise ConnectionError('Redis unreachable')

        def delete(self, *args, **kwargs):
            raise ConnectionError('Redis unreachable')

        def incr(self, *args, **kwargs):
            raise ConnectionError('Redis unreachable')

    cache = SafeTTLCache(max_items=8, default_ttl=10)
    monkeypatch.setattr(cache, '_get_redis', lambda: _BrokenRedis())

    assert cache.get('announcements:test') is None
    assert cache.set('announcements:test', {'title': 'Hello'}, ttl=10) is True
    assert cache.get('announcements:test') == {'title': 'Hello'}
    cache.invalidate_prefixes('announcements:')
    assert cache.get('announcements:test') is None
    assert cache.metrics()['redis_errors'] >= 3

    # App requests work seamlessly even when CACHE_ENABLED=False
    monkeypatch.setattr(Config, 'CACHE_ENABLED', False)
    res = oauth_cache_app.test_client().get('/')
    assert res.status_code == 200
    assert 'Exam Notice' in res.get_data(as_text=True)


def test_cache_prevents_cross_user_private_data_leakage(oauth_cache_app):
    """11. User-specific favorites and current_user state never leak across users on cache hits."""
    Favorite.add(1, 1)

    client1 = oauth_cache_app.test_client()
    with client1.session_transaction() as sess:
        sess['user_id'] = 1
        sess['user_name'] = 'Existing Google User'

    client2 = oauth_cache_app.test_client()
    with client2.session_transaction() as sess:
        sess['user_id'] = 2
        sess['user_name'] = 'Second User'

    # Both users fetch homepage (cached bundle) and /material/1 (cached Material.get_by_id)
    h1 = client1.get('/').get_data(as_text=True)
    h2 = client2.get('/').get_data(as_text=True)
    assert 'Existing Google User' in h1
    assert 'Existing Google User' not in h2
    assert 'Second User' in h2

    m1 = client1.get('/material/1').get_data(as_text=True)
    m2 = client2.get('/material/1').get_data(as_text=True)
    assert '>Favorited<' in m1
    assert '>Save to Favorites<' in m1 or '>Favorited<' in m1
    assert '>Save to Favorites<' in m2
    assert '>Favorited<' not in m2


def test_otp_oauth_tokens_and_db_objects_are_never_cached(oauth_cache_app):
    """12. Security guardrails forbid caching OTPs, OAuth state/tokens, passwords, sessions, or DB handles."""
    cache_clear()
    forbidden_keys = [
        'otp:login:student@example.test',
        'oauth:state:abc123',
        'google_token:user1',
        'gmail_refresh_token',
        'user_session:tok1',
        'password_reset:user1',
        'user_private_profile:1',
    ]
    for key in forbidden_keys:
        assert cache_set(key, {'secret': 'never-store'}) is False
        assert cache_get(key) is None

    # DB connections and callables are also refused
    conn = get_connection()
    try:
        assert cache_set('announcements:bad_conn', conn) is False
    finally:
        conn.close()

    assert get_cache_metrics()['rejected_keys'] >= len(forbidden_keys) + 1
