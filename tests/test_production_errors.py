"""Regression tests for production Socket.IO, session-status, and studyhub.js fixes."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
from unittest.mock import patch

import psycopg
import pytest
from werkzeug.security import generate_password_hash
from werkzeug.test import Client
from werkzeug.wrappers import Response

from config import Config
from models.session import UserSession, generate_session_token, hash_session_token
from utils.database import immediate_transaction
from utils.realtime import emit_notification, socketio


def _init_prod_fix_db(db_path):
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
            deletion_requested_at DATETIME,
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
            revoked_at DATETIME,
            logout_at DATETIME,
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
    conn.execute("INSERT INTO categories (id, name) VALUES (1, 'Notes')")
    conn.execute(
        "INSERT INTO subjects (id, name, code, is_active) VALUES (1, 'Algorithms', 'CS501', 1)"
    )
    conn.execute(
        "INSERT INTO materials (id, title, description, subject_id, category_id, file_name, file_path, file_type, is_active) "
        "VALUES (1, 'Algorithms Lecture Notes', 'Graph traversal notes', 1, 1, 'algo.pdf', 'notes/algo.pdf', 'pdf', 1)"
    )
    conn.commit()
    conn.close()


@pytest.fixture
def prod_app(tmp_path, monkeypatch):
    from app import create_app

    db_path = str(tmp_path / 'prod_fixes_test.sqlite')
    _init_prod_fix_db(db_path)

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
        'PUBLIC_BASE_URL': Config.PUBLIC_BASE_URL,
    }

    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'SQLITE_DB', db_path)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', True)
    monkeypatch.setattr(Config, 'SECRET_KEY', 'prod-fixes-test-secret')
    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'FORCE_HTTPS', False)
    monkeypatch.setattr(Config, 'SESSION_COOKIE_SECURE', False)
    monkeypatch.setattr(Config, 'TRUST_PROXY_HEADERS', False)
    monkeypatch.setattr(Config, 'PUBLIC_BASE_URL', '')

    app = create_app()
    app.config['TESTING'] = True
    yield app

    for k, v in original.items():
        monkeypatch.setattr(Config, k, v)


def _create_active_session(app, user_id=1):
    raw_token = generate_session_token()
    expires = datetime.now() + timedelta(hours=4)
    with app.app_context():
        with immediate_transaction() as conn:
            sid = UserSession.create(
                conn,
                user_id=user_id,
                token_hash=hash_session_token(raw_token),
                device_name='Chrome on Windows',
                browser_name='Chrome',
                operating_system='Windows',
                ip_address='127.0.0.1',
                expires_at=expires,
            )
    return sid, raw_token


def test_socketio_polling_behind_render_proxyfix_origin_with_port(prod_app):
    """Render X-Forwarded-Port: 443 rewrites HTTP_HOST to :443; Socket.IO must still accept same-origin HTTPS requests."""
    prod_app.config['IS_RENDER'] = True
    prod_app.config['FORCE_HTTPS'] = True
    prod_app.config['TRUST_PROXY_HEADERS'] = True

    client = Client(prod_app.wsgi_app, Response)
    render_headers = {
        'Host': 'college-study-material.onrender.com',
        'Origin': 'https://college-study-material.onrender.com',
        'X-Forwarded-Proto': 'https',
        'X-Forwarded-Port': '443',
        'X-Forwarded-For': '198.51.100.10',
    }

    handshake = client.get(
        '/socket.io/?EIO=4&transport=polling&t=render1',
        headers=render_headers,
    )
    assert handshake.status_code == 200
    payload = handshake.get_data(as_text=True)
    assert payload.startswith('0')
    sid = json.loads(payload[1:])['sid']

    post_connect = client.post(
        f'/socket.io/?EIO=4&transport=polling&t=render2&sid={sid}',
        data='40',
        headers=render_headers,
    )
    assert post_connect.status_code == 200

    evil = client.get(
        '/socket.io/?EIO=4&transport=polling&t=render3',
        headers={
            **render_headers,
            'Origin': 'https://evil-origin.example',
        },
    )
    assert evil.status_code == 400


def test_socketio_authenticated_polling_notification_and_websocket_support(prod_app):
    """Verify authenticated Socket.IO polling connect, notification emit, and WebSocket upgrade readiness."""
    _, raw_token = _create_active_session(prod_app, user_id=1)

    flask_client = prod_app.test_client()
    with flask_client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token
    home_resp = flask_client.get('/')
    assert home_resp.status_code == 200
    cookie_val = flask_client.get_cookie('session').value

    wsgi_client = Client(prod_app.wsgi_app, Response)
    wsgi_client.set_cookie(
        'session',
        cookie_val,
        domain='college-study-material.onrender.com',
    )
    req_headers = {
        'Host': 'college-study-material.onrender.com',
        'Origin': 'https://college-study-material.onrender.com',
        'X-Forwarded-Proto': 'https',
        'X-Forwarded-Port': '443',
    }
    prod_app.config['IS_RENDER'] = True
    prod_app.config['FORCE_HTTPS'] = True
    prod_app.config['TRUST_PROXY_HEADERS'] = True

    handshake = wsgi_client.get(
        '/socket.io/?EIO=4&transport=polling&t=ws1',
        base_url='https://college-study-material.onrender.com',
        headers=req_headers,
    )
    assert handshake.status_code == 200
    open_payload = json.loads(handshake.get_data(as_text=True)[1:])
    sid = open_payload['sid']
    assert 'websocket' in open_payload['upgrades']
    assert socketio.server.eio._async.get('websocket') is not None

    post_connect = wsgi_client.post(
        f'/socket.io/?EIO=4&transport=polling&t=ws2&sid={sid}',
        base_url='https://college-study-material.onrender.com',
        data='40',
        headers=req_headers,
    )
    assert post_connect.status_code == 200

    poll_connect = wsgi_client.get(
        f'/socket.io/?EIO=4&transport=polling&t=ws3&sid={sid}',
        base_url='https://college-study-material.onrender.com',
        headers=req_headers,
    )
    assert poll_connect.status_code == 200
    assert poll_connect.get_data(as_text=True).startswith('40')

    with prod_app.app_context():
        emit_notification(1, {'title': 'Live Alert', 'unread_count': 1})

    poll_event = wsgi_client.get(
        f'/socket.io/?EIO=4&transport=polling&t=ws4&sid={sid}',
        base_url='https://college-study-material.onrender.com',
        headers=req_headers,
    )
    assert poll_event.status_code == 200
    event_body = poll_event.get_data(as_text=True)
    assert 'notification:new' in event_body
    assert 'Live Alert' in event_body

    # Non-upgrade GET transport=websocket cleanly returns 400 (Invalid websocket upgrade), proving WebSocket endpoint is wired
    bad_ws = wsgi_client.get(
        '/socket.io/?EIO=4&transport=websocket',
        base_url='https://college-study-material.onrender.com',
        headers=req_headers,
    )
    assert bad_ws.status_code == 400
    assert 'Invalid websocket upgrade' in bad_ws.get_data(as_text=True)


def test_socketio_authentication_handles_db_error_safely(prod_app):
    """Transient database errors inside Socket.IO connect handler reject cleanly instead of raising."""
    flask_client = prod_app.test_client()
    with flask_client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = 'some-token'
    flask_client.get('/')
    cookie_val = flask_client.get_cookie('session').value

    client = Client(prod_app.wsgi_app, Response)
    client.set_cookie('session', cookie_val, domain='localhost')
    with patch('utils.realtime.UserSession.get_session_with_user', side_effect=psycopg.OperationalError('db down')) as mocked_lookup:
        r1 = client.get('/socket.io/?EIO=4&transport=polling&t=db1')
        assert r1.status_code == 200
        sid = json.loads(r1.get_data(as_text=True)[1:])['sid']
        r2 = client.post(
            f'/socket.io/?EIO=4&transport=polling&t=db2&sid={sid}',
            data='40',
        )
        assert r2.status_code == 200
        assert mocked_lookup.called
        r3 = client.get(f'/socket.io/?EIO=4&transport=polling&t=db3&sid={sid}')
        assert r3.status_code == 200
        assert '44' in r3.get_data(as_text=True)


def test_session_status_logged_out_active_revoked_and_error_responses(prod_app):
    """Verify /account/session-status returns safe JSON for anonymous, active, revoked, and error states."""
    client = prod_app.test_client()

    # 1. Logged-out / anonymous user
    r_anon = client.get('/account/session-status')
    assert r_anon.status_code == 200
    assert r_anon.get_json() == {'valid': True, 'reason': 'no_session'}

    # 2. Malformed non-string session token
    with client.session_transaction() as sess:
        sess['session_token'] = 12345
    r_bad_tok = client.get('/account/session-status')
    assert r_bad_tok.status_code == 200
    assert r_bad_tok.get_json() == {'valid': True, 'reason': 'no_session'}

    # 3. Active logged-in session
    session_id, raw_token = _create_active_session(prod_app, user_id=1)
    with client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token

    r_active = client.get('/account/session-status')
    assert r_active.status_code == 200
    assert r_active.get_json() == {'valid': True, 'reason': 'active'}

    # 4. Revoked by admin
    with prod_app.app_context():
        with immediate_transaction() as conn:
            UserSession.revoke(
                conn, session_id, reason='Ended by admin', when=datetime.now(), ended_by_admin=True
            )
    r_revoked = client.get('/account/session-status')
    assert r_revoked.status_code == 200
    assert r_revoked.get_json() == {'valid': False, 'reason': 'revoked_by_admin'}

    # 5. Database connectivity failure -> JSON 503 (never HTML, never 502/200)
    with patch(
        'routes.user.UserSession.get_by_token_hash',
        side_effect=psycopg.OperationalError('timeout expired'),
    ):
        r_db_down = client.get('/account/session-status')
    assert r_db_down.status_code == 503
    assert r_db_down.is_json
    assert r_db_down.get_json()['reason'] == 'db_unavailable'

    # 6. Unexpected non-DB exception -> JSON 500 (never silently returns valid: true)
    with patch(
        'routes.user.UserSession.get_by_token_hash',
        side_effect=RuntimeError('unexpected failure'),
    ):
        r_err = client.get('/account/session-status')
    assert r_err.status_code == 500
    assert r_err.is_json
    assert r_err.get_json()['error'] == 'internal_error'


def test_search_suggestions_dom_service_worker_and_studyhub_js_safety(prod_app):
    """Verify hero-search-container, versioned JS assets, search suggestions API, and JS null-safety."""
    client = prod_app.test_client()

    home = client.get('/')
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    assert 'hero-search-container' in html
    assert '/static/js/studyhub.js?v=' in html

    for auth_path in ('/login', '/register', '/forgot-password'):
        resp = client.get(auth_path)
        assert resp.status_code == 200
        assert '/static/js/studyhub.js?v=' in resp.get_data(as_text=True)

    sw = client.get('/service-worker.js')
    assert sw.status_code == 200
    assert 'studyhub-static-v4' in sw.get_data(as_text=True)

    suggestions = client.get('/api/search/suggestions?q=Algorithms')
    assert suggestions.status_code == 200
    items = suggestions.get_json()['suggestions']
    assert len(items) >= 1
    assert any('Algorithms' in item['title'] for item in items)

    root = Path(__file__).resolve().parents[1]
    js_path = root / 'static' / 'js' / 'studyhub.js'
    sw_path = root / 'static' / 'service-worker.js'
    for path in (js_path, sw_path):
        check = subprocess.run(['node', '--check', str(path)], capture_output=True, text=True)
        assert check.returncode == 0, check.stderr

    # Simulate DOM click with missing .hero-search-container and with valid container
    node_script = r"""
    const fs = require('fs');
    const vm = require('vm');
    const code = fs.readFileSync(process.argv[1], 'utf8');

    function runClickScenario(withContainer) {
        const docListeners = {};
        const box = {
            hidden: false,
            children: [],
            replaceChildren() { this.children = []; },
            appendChild(n) { this.children.push(n); },
            append(...ns) { this.children.push(...ns); },
            addEventListener() {},
            querySelectorAll() { return []; },
        };
        const statusEl = { textContent: '' };
        const containerEl = {
            contains(target) { return target === inputEl; }
        };
        const inputEl = {
            value: 'algo',
            dataset: { suggestionsUrl: '/api/search/suggestions' },
            setAttribute() {},
            addEventListener() {},
            closest(sel) {
                if (!withContainer) return null;
                if (sel === '.hero-search-container') return containerEl;
                return null;
            },
            parentElement: null,
        };
        function NodeMock() {}
        const outsideTarget = new NodeMock();
        const documentMock = {
            getElementById(id) {
                if (id === 'heroSearchInput') return inputEl;
                if (id === 'heroSearchSuggestions') return box;
                if (id === 'heroSearchStatus') return statusEl;
                return null;
            },
            querySelector() { return null; },
            querySelectorAll() { return []; },
            addEventListener(ev, fn) { docListeners[ev] = fn; },
            documentElement: { setAttribute() {} },
            body: { classList: { contains() { return false; }, remove() {} }, dataset: {} },
        };
        const windowMock = {
            location: { origin: 'https://college-study-material.onrender.com' },
            clearTimeout() {},
            setTimeout() { return 1; },
        };
        const ctx = vm.createContext({
            document: documentMock,
            window: windowMock,
            Node: NodeMock,
            URL: URL,
            AbortController: AbortController,
            console: console,
        });
        vm.runInContext(code, ctx);
        // Trigger document click -> must never throw even when closest() returns null
        docListeners.click({ target: outsideTarget });
        return box.hidden;
    }

    if (runClickScenario(false) !== true) throw new Error('Expected close when container missing');
    if (runClickScenario(true) !== true) throw new Error('Expected close when clicking outside');
    """
    sim = subprocess.run(
        ['node', '-e', node_script, str(js_path)],
        capture_output=True,
        text=True,
    )
    assert sim.returncode == 0, sim.stderr


def test_socketio_render_external_url_and_modal_focus_management(prod_app, monkeypatch):
    """Verify RENDER_EXTERNAL_URL fallback for 1-arg Engine.IO origin checks and modal focus management."""
    _, raw_token = _create_active_session(prod_app, user_id=1)

    # Simulate 1-arg cors_allowed_origins(origin) (older python-engineio) with RENDER_EXTERNAL_URL set
    prod_app.config['RENDER_EXTERNAL_URL'] = 'https://college-study-material.onrender.com'
    allowed_fn = socketio.server.eio.cors_allowed_origins
    assert callable(allowed_fn)
    assert allowed_fn('https://college-study-material.onrender.com') is True
    assert allowed_fn('https://evil.example') is False

    # Check #sessionRevokedModal aria-hidden focus cleanup handlers in rendered authenticated page
    client = prod_app.test_client()
    with client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token
    html = client.get('/').get_data(as_text=True)
    assert 'id="sessionRevokedModal"' in html
    assert 'role="dialog" aria-modal="true"' in html
    assert 'hide.bs.modal' in html
    assert 'document.activeElement.blur()' in html
    assert 'ackBtn.blur()' in html


def test_profile_photo_b2_persistent_storage_validation_and_cleanup(prod_app, monkeypatch):
    """Verify B2 persistent profile photo upload, retrieval, replacement cleanup, deletion, and strict validation."""
    import io
    from models.user import User

    class FakeB2Storage:
        def __init__(self):
            self.is_configured = True
            self.objects = {}
            self.deleted_keys = []

        def upload_fileobj(self, stream, key, content_type=None):
            data = stream.read()
            self.objects[key] = {'data': data, 'content_type': content_type}
            return len(data), 'fake-sha256'

        def object_exists(self, key):
            return key in self.objects

        def get_presigned_url(self, key, download_name=None, inline=True):
            return f'https://b2.example.test/{key}?signed=1'

        def delete_object_versions(self, key):
            self.deleted_keys.append(key)
            self.objects.pop(key, None)

    fake_storage = FakeB2Storage()
    monkeypatch.setattr('routes.user.get_storage', lambda: fake_storage)
    monkeypatch.setattr('routes.main.get_storage', lambda: fake_storage)
    monkeypatch.setattr('utils.storage.get_storage', lambda: fake_storage)

    anon_client = prod_app.test_client()
    anon_upload = anon_client.post('/profile/upload-image', follow_redirects=False)
    assert anon_upload.status_code == 302
    assert '/login' in anon_upload.headers['Location']

    _, raw_token = _create_active_session(prod_app, user_id=1)
    client = prod_app.test_client()
    with client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token
    profile_page = client.get('/profile')
    assert profile_page.status_code == 200
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32

    # 1. Disguised HTML pretending to be PNG must be rejected
    bad_magic = client.post(
        '/profile/upload-image',
        data={
            'csrf_token': csrf,
            'profile_image': (io.BytesIO(b'<script>alert(1)</script>'), 'evil.png', 'image/png'),
        },
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert 'not a valid image' in bad_magic.get_data(as_text=True).lower()
    assert len(fake_storage.objects) == 0

    # 2. Oversized image must be rejected cleanly
    monkeypatch.setattr(Config, 'PROFILE_IMAGE_MAX_BYTES', 32)
    too_big = client.post(
        '/profile/upload-image',
        data={
            'csrf_token': csrf,
            'profile_image': (io.BytesIO(png_bytes + b'\x00' * 64), 'big.png', 'image/png'),
        },
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert 'or smaller' in too_big.get_data(as_text=True).lower()
    assert len(fake_storage.objects) == 0
    monkeypatch.setattr(Config, 'PROFILE_IMAGE_MAX_BYTES', 5 * 1024 * 1024)

    # 3. Valid PNG uploads to B2 under profiles/1/... and renders across pages
    r_up1 = client.post(
        '/profile/upload-image',
        data={
            'csrf_token': csrf,
            'profile_image': (io.BytesIO(png_bytes), 'avatar1.png', 'image/png'),
        },
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert r_up1.status_code == 302
    with prod_app.app_context():
        user_after_1 = User.get_by_id(1)
    first_stored = user_after_1['profile_image']
    assert first_stored.startswith('b2://profiles/1/')
    first_key = first_stored[len('b2://'):]
    assert first_key in fake_storage.objects

    # Display URL in profile page resolves and redirects to signed B2 URL
    prof_html = client.get('/profile').get_data(as_text=True)
    assert first_key in prof_html
    img_resp = client.get(f'/static/uploads/{first_key}', follow_redirects=False)
    assert img_resp.status_code == 302
    assert img_resp.headers['Location'] == f'https://b2.example.test/{first_key}?signed=1'

    # Private study material keys cannot be fetched via /static/uploads/materials/...
    fake_storage.objects['materials/secret.pdf'] = {'data': b'%PDF', 'content_type': 'application/pdf'}
    mat_block = client.get('/static/uploads/materials/secret.pdf', follow_redirects=False)
    assert mat_block.status_code == 404

    # 4. Replacing photo uploads new key and cleans up old B2 object
    r_up2 = client.post(
        '/profile/upload-image',
        data={
            'csrf_token': csrf,
            'profile_image': (io.BytesIO(png_bytes), 'avatar2.png', 'image/png'),
        },
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert r_up2.status_code == 302
    with prod_app.app_context():
        user_after_2 = User.get_by_id(1)
    second_stored = user_after_2['profile_image']
    assert second_stored != first_stored
    assert first_key in fake_storage.deleted_keys
    assert first_key not in fake_storage.objects

    # 5. Deleting photo clears DB column and cleans up B2 object
    second_key = second_stored[len('b2://'):]
    r_del = client.post(
        '/profile/delete-image',
        data={'csrf_token': csrf},
        follow_redirects=False,
    )
    assert r_del.status_code == 302
    with prod_app.app_context():
        user_after_del = User.get_by_id(1)
    assert user_after_del['profile_image'] is None
    assert second_key in fake_storage.deleted_keys

    # 6. On Render without B2 configured, upload must not write to ephemeral local disk
    fake_storage.is_configured = False
    monkeypatch.setattr(Config, 'IS_RENDER', True)
    r_render_no_b2 = client.post(
        '/profile/upload-image',
        data={
            'csrf_token': csrf,
            'profile_image': (io.BytesIO(png_bytes), 'avatar3.png', 'image/png'),
        },
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert 'cloud storage is temporarily unavailable' in r_render_no_b2.get_data(as_text=True).lower()
    with prod_app.app_context():
        assert User.get_by_id(1)['profile_image'] is None


def test_whatsapp_og_image_generation_metadata_and_diagnostics(prod_app, monkeypatch, caplog):
    """Verify OG/Twitter metadata, RENDER_EXTERNAL_URL without IS_RENDER, PUBLIC_BASE_URL priority, and diagnostics."""
    import logging
    import struct
    import utils.seo as seo_mod

    client = prod_app.test_client()
    seo_mod._logged_seo_states.clear()

    # 1. RENDER_EXTERNAL_URL works even when IS_RENDER is False and PUBLIC_BASE_URL is empty
    monkeypatch.setitem(prod_app.config, 'PUBLIC_BASE_URL', '')
    monkeypatch.setitem(prod_app.config, 'IS_RENDER', False)
    monkeypatch.setitem(prod_app.config, 'RENDER_EXTERNAL_URL', 'https://college-study-material.onrender.com')

    with caplog.at_level(logging.INFO, logger='studyhub.seo'):
        home = client.get('/')
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    expected_og = 'https://college-study-material.onrender.com/static/images/og-studyhub.png'

    for prop in (
        'property="og:title"',
        'property="og:description"',
        f'<meta property="og:image" content="{expected_og}">',
        f'<meta property="og:image:secure_url" content="{expected_og}">',
        '<meta property="og:image:type" content="image/png">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        'property="og:image:alt"',
        '<meta property="og:url" content="https://college-study-material.onrender.com/">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="StudyHub">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:image" content="{expected_og}">',
    ):
        assert prop in html

    assert 'endpoint=main.index' in caplog.text
    assert 'public_page=True' in caplog.text
    assert 'public_origin=https://college-study-material.onrender.com' in caplog.text
    assert 'og_image_exists=True' in caplog.text
    assert f'og_image_url={expected_og}' in caplog.text

    # Verify OG image endpoint works without auth and has PNG 1200x630
    img_resp = client.get('/static/images/og-studyhub.png')
    assert img_resp.status_code == 200
    assert img_resp.mimetype == 'image/png'
    assert img_resp.data[:8] == b'\x89PNG\r\n\x1a\n'
    w, h = struct.unpack('>II', img_resp.data[16:24])
    assert (w, h) == (1200, 630)
    robots_txt = client.get('/robots.txt').get_data(as_text=True)
    assert 'Disallow: /static/images' not in robots_txt

    # 2. PUBLIC_BASE_URL takes priority over RENDER_EXTERNAL_URL
    monkeypatch.setitem(prod_app.config, 'PUBLIC_BASE_URL', 'https://custom.studyhub.org')
    custom_html = client.get('/').get_data(as_text=True)
    assert '<meta property="og:image" content="https://custom.studyhub.org/static/images/og-studyhub.png">' in custom_html
    assert '<link rel="canonical" href="https://custom.studyhub.org/">' in custom_html

    # 3. Non-public pages must not emit og:image or canonical URL
    for priv_path in ('/login', '/register'):
        priv_html = client.get(priv_path).get_data(as_text=True)
        assert 'property="og:image"' not in priv_html
        assert '<link rel="canonical"' not in priv_html
        assert '<meta name="robots" content="noindex, nofollow">' in priv_html

    # 4. Missing OG image on filesystem logs warning and omits og:image cleanly
    caplog.clear()
    with patch('utils.seo.os.path.isfile', return_value=False):
        with caplog.at_level(logging.WARNING, logger='studyhub.seo'):
            no_img_html = client.get('/').get_data(as_text=True)
    assert 'property="og:image"' not in no_img_html
    assert 'og_image_exists=False' in caplog.text

    # 5. Missing env vars (PUBLIC_BASE_URL='', RENDER_EXTERNAL_URL='', IS_RENDER=False) omits og:image
    monkeypatch.setitem(prod_app.config, 'PUBLIC_BASE_URL', '')
    monkeypatch.setitem(prod_app.config, 'RENDER_EXTERNAL_URL', '')
    monkeypatch.setitem(prod_app.config, 'IS_RENDER', False)
    no_env_html = client.get('/').get_data(as_text=True)
    assert 'property="og:image"' not in no_env_html

    # 6. Invalid public origins (localhost, non-https, private IP) never leak in production
    monkeypatch.setitem(prod_app.config, 'TESTING', False)
    monkeypatch.setitem(prod_app.config, 'DEBUG', False)
    for bad_origin in ('https://localhost:5000', 'http://studyhub.example', 'https://10.0.0.1'):
        monkeypatch.setitem(prod_app.config, 'PUBLIC_BASE_URL', bad_origin)
        bad_html = client.get('/').get_data(as_text=True)
        assert 'property="og:image"' not in bad_html
        assert bad_origin not in bad_html


def test_admin_users_profile_image_fallback_and_b2_retrieval(prod_app, monkeypatch):
    """Verify student list renders B2/local avatars and handles missing legacy paths without broken icons."""
    from utils.database import get_connection

    class FakeB2Storage:
        is_configured = True
        bucket_name = 'test-bucket'

        def __init__(self):
            self.objects = {
                'profiles/legacy_in_b2.jpeg': b'\xff\xd8\xff\xe0legacy',
                'profiles/120/avatar.png': b'\x89PNG\r\n\x1a\n',
            }

        def object_exists(self, key):
            return key in self.objects

        def get_presigned_url(self, key, download_name=None, inline=True):
            return f'https://b2.example.test/{key}?signed=1'

    fake_storage = FakeB2Storage()
    monkeypatch.setattr('routes.main.get_storage', lambda: fake_storage)
    monkeypatch.setattr('utils.storage.get_storage', lambda: fake_storage)

    with prod_app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO admins (id, name, username, email, password_hash) "
            "VALUES (1, 'Admin One', 'admin1', 'admin1@example.test', ?)",
            (generate_password_hash('AdminPass123!'),),
        )
        # User 119: orphaned legacy ephemeral path (not on disk, not in B2)
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, profile_image, is_active, deleted_by_user) "
            "VALUES (119, 'Meet Chauhan', 'meet@example.test', ?, 'profiles/24eef9efdc32494ca11e9bd71e6b8cde.jpeg', 1, 0)",
            (generate_password_hash('SecretPass123!'),),
        )
        # User 120: persistent Backblaze B2 avatar
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, profile_image, is_active, deleted_by_user) "
            "VALUES (120, 'B2 Student', 'b2@example.test', ?, 'b2://profiles/120/avatar.png', 1, 0)",
            (generate_password_hash('SecretPass123!'),),
        )
        # User 121: legacy path present in Backblaze B2 without b2:// prefix
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, profile_image, is_active, deleted_by_user) "
            "VALUES (121, 'Legacy B2 User', 'legacyb2@example.test', ?, 'profiles/legacy_in_b2.jpeg', 1, 0)",
            (generate_password_hash('SecretPass123!'),),
        )
        conn.commit()
        conn.close()

    client = prod_app.test_client()
    with client.session_transaction() as sess:
        sess['admin_id'] = 1
        sess['admin_name'] = 'Admin One'

    # 1. On Render (IS_RENDER=True), missing legacy paths omit doomed <img> 404s and show initial avatar,
    #    while B2-backed avatars (both b2:// and legacy keys in B2) render valid URLs + fallback nodes.
    monkeypatch.setitem(prod_app.config, 'IS_RENDER', True)
    resp_render = client.get('/admin/users')
    assert resp_render.status_code == 200
    html_render = resp_render.get_data(as_text=True)
    assert 'Meet Chauhan' in html_render
    assert '24eef9efdc32494ca11e9bd71e6b8cde.jpeg' not in html_render
    assert 'src="/uploads/profiles/120/avatar.png"' in html_render
    assert 'src="/static/uploads/profiles/legacy_in_b2.jpeg"' in html_render
    assert 'data-avatar-fallback' in html_render

    # 2. Both /uploads/profiles/... and /static/uploads/profiles/... serve B2 presigned redirects (and 404 when absent)
    b2_resp = client.get('/uploads/profiles/120/avatar.png', follow_redirects=False)
    assert b2_resp.status_code == 302
    assert b2_resp.headers['Location'] == 'https://b2.example.test/profiles/120/avatar.png?signed=1'
    assert b2_resp.headers.get('Cache-Control') == 'private, no-store'

    legacy_b2_resp = client.get('/static/uploads/profiles/legacy_in_b2.jpeg', follow_redirects=False)
    assert legacy_b2_resp.status_code == 302
    assert legacy_b2_resp.headers['Location'] == 'https://b2.example.test/profiles/legacy_in_b2.jpeg?signed=1'

    missing_resp = client.get('/static/uploads/profiles/24eef9efdc32494ca11e9bd71e6b8cde.jpeg', follow_redirects=False)
    assert missing_resp.status_code == 404

    # 3. When IS_RENDER=False and a legacy file is missing locally, template still provides data-avatar-fallback
    monkeypatch.setitem(prod_app.config, 'IS_RENDER', False)
    resp_dev = client.get('/admin/users')
    assert resp_dev.status_code == 200
    html_dev = resp_dev.get_data(as_text=True)
    assert 'src="/static/uploads/profiles/24eef9efdc32494ca11e9bd71e6b8cde.jpeg"' in html_dev
    assert 'data-avatar-img' in html_dev
    assert 'data-avatar-fallback' in html_dev

    # 4. Also verify user detail dossier renders cleanly without breaking on missing legacy photo
    monkeypatch.setitem(prod_app.config, 'IS_RENDER', True)
    detail_resp = client.get('/admin/users/119')
    assert detail_resp.status_code == 200
    detail_html = detail_resp.get_data(as_text=True)
    assert 'Meet Chauhan' in detail_html
    assert 'src="/static/uploads/profiles/24eef9efdc32494ca11e9bd71e6b8cde.jpeg"' not in detail_html


def test_b2_profile_presigned_url_sets_image_content_type(monkeypatch):
    """Ensure B2 presigned URLs for inline profile photos explicitly set ResponseContentType."""
    from utils.storage import B2Storage

    captured = {}

    class StubClient:
        def generate_presigned_url(self, operation, Params, ExpiresIn):
            captured['operation'] = operation
            captured['params'] = dict(Params)
            captured['expires'] = ExpiresIn
            return 'https://b2.example.test/signed'

    storage = B2Storage()
    monkeypatch.setattr(Config, 'B2_BUCKET_NAME', 'studyhub-bucket')
    monkeypatch.setattr(storage, '_client', lambda log_errors=True: StubClient())

    url = storage.get_presigned_url('profiles/119/photo.jpeg', inline=True)
    assert url == 'https://b2.example.test/signed'
    assert captured['params']['ResponseContentDisposition'] == 'inline'
    assert captured['params']['ResponseContentType'] == 'image/jpeg'


def test_socketio_client_uses_websocket_transport_with_polling_fallback():
    """Verify studyhub.js connects directly via WebSocket to avoid cross-instance polling 400s."""
    js_path = Path(__file__).resolve().parent.parent / 'static' / 'js' / 'studyhub.js'
    js_text = js_path.read_text(encoding='utf-8')
    assert "transports: ['websocket']" in js_text
    assert "socket.on('connect_error', startPolling)" in js_text
    assert "socket.on('reconnect_failed', startPolling)" in js_text
    check = subprocess.run(['node', '--check', str(js_path)], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr


def test_guest_material_view_and_download_single_transaction_and_counts(prod_app, monkeypatch, tmp_path):
    """Verify single-transaction guest tracking, combined counts, and strict guest limits."""
    from models.material import Material
    from utils.database import get_connection
    from utils.guest_activity import GuestActivity

    upload_dir = tmp_path / 'uploads' / 'notes'
    upload_dir.mkdir(parents=True, exist_ok=True)
    sample_pdf = upload_dir / 'algo.pdf'
    sample_pdf.write_bytes(b'%PDF-1.4\n%test\n')
    monkeypatch.setattr(Config, 'UPLOAD_FOLDER', str(tmp_path / 'uploads'))
    monkeypatch.setattr(Config, 'GUEST_VIEW_LIMIT', 2)
    monkeypatch.setattr(Config, 'GUEST_DOWNLOAD_LIMIT', 2)

    client = prod_app.test_client()

    # Visit details page first: 0 views, 0 downloads
    d0 = client.get('/material/1')
    assert d0.status_code == 200

    # First view & download
    v1 = client.get('/material/1/view')
    assert v1.status_code == 200
    dl1 = client.get('/material/1/download')
    assert dl1.status_code == 200

    with prod_app.app_context():
        mat = Material.get_by_id(1)
        assert mat['view_count'] == 1
        assert mat['download_count'] == 1

    with client.session_transaction() as sess:
        sid = sess['guest_session_id']
    with prod_app.test_request_context('/'):
        from flask import session as req_session
        req_session['guest_session_id'] = sid
        assert GuestActivity.get_counts() == (1, 1)

    # Second view & download hit the limit on the 3rd attempt
    assert client.get('/material/1/view').status_code == 200
    assert client.get('/material/1/download').status_code == 200
    v3 = client.get('/material/1/view', follow_redirects=False)
    assert v3.status_code == 302
    assert '/login' in v3.headers['Location']
    dl3 = client.get('/material/1/download', follow_redirects=False)
    assert dl3.status_code == 302
    assert '/login' in dl3.headers['Location']


def test_authenticated_request_caches_user_from_single_session_lookup(prod_app, monkeypatch):
    """Verify enforce_session_validity caches current_user without a second User.get_by_id round trip."""
    from models.user import User

    _, raw_token = _create_active_session(prod_app, user_id=1)
    client = prod_app.test_client()
    with client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token

    extra_user_queries = []
    orig_get_by_id = User.get_by_id
    monkeypatch.setattr(
        User,
        'get_by_id',
        staticmethod(lambda uid, conn=None: (extra_user_queries.append(uid), orig_get_by_id(uid, conn=conn))[1]),
    )
    resp = client.get('/explore')
    assert resp.status_code == 200
    assert extra_user_queries == []


def test_csp_allows_configured_b2_endpoint_in_connect_and_frame_src_without_wildcards(prod_app, monkeypatch):
    """Ensure CSP connect-src, frame-src, and media-src allow the exact Backblaze B2 origin without wildcards."""
    monkeypatch.setitem(prod_app.config, 'B2_ENDPOINT_URL', 'https://s3.eu-central-003.backblazeb2.com')
    resp = prod_app.test_client().get('/')
    assert resp.status_code == 200
    csp = resp.headers.get('Content-Security-Policy', '')
    assert '*' not in csp

    directives = {
        part.strip().split(' ', 1)[0]: part.strip()
        for part in csp.split(';')
        if part.strip()
    }
    for key in ('connect-src', 'frame-src', 'media-src'):
        assert 'https://s3.eu-central-003.backblazeb2.com' in directives[key]

    # Custom B2 endpoint origin is also reflected without wildcards
    monkeypatch.setitem(prod_app.config, 'B2_ENDPOINT_URL', 'https://s3.us-west-004.backblazeb2.com/extra/ignored')
    resp_custom = prod_app.test_client().get('/')
    csp_custom = resp_custom.headers.get('Content-Security-Policy', '')
    assert '*' not in csp_custom
    custom_directives = {
        part.strip().split(' ', 1)[0]: part.strip()
        for part in csp_custom.split(';')
        if part.strip()
    }
    assert 'https://s3.us-west-004.backblazeb2.com' in custom_directives['connect-src']
    assert '/extra/ignored' not in custom_directives['connect-src']


def test_pdf_viewer_toolbar_and_native_fallback_behavior(prod_app, monkeypatch, tmp_path):
    """Verify PDF.js single-toolbar state sync and hiding of duplicate controls in native fallback mode."""
    import re
    from utils.database import get_connection

    class FakeB2Storage:
        is_configured = True
        bucket_name = 'studyhub-storage-2026'

        def object_exists(self, key):
            return key == 'materials/1/algo.pdf'

        def get_presigned_url(self, key, download_name=None, inline=True):
            return 'https://s3.eu-central-003.backblazeb2.com/studyhub-storage-2026/' + key

    monkeypatch.setattr('routes.main.get_storage', lambda: FakeB2Storage())
    with prod_app.app_context():
        conn = get_connection()
        conn.execute("UPDATE materials SET file_path = 'b2://materials/1/algo.pdf' WHERE id = 1")
        conn.commit()
        conn.close()

    resp = prod_app.test_client().get('/material/1/view')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="pdfjsControlsGroup"' in html
    assert 'id="pdfFallbackBadge"' in html
    assert '<iframe src="/material/1/file#view=FitH"' in html

    scripts = re.findall(r'<script>(.*?)</script>', html, re.DOTALL)
    viewer_script = next(s for s in scripts if 'pdfjsLib.getDocument' in s)
    script_file = tmp_path / 'viewer_inline.js'
    script_file.write_text(viewer_script, encoding='utf-8')
    syntax = subprocess.run(['node', '--check', str(script_file)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    node_test = r"""
    const fs = require('fs');
    const vm = require('vm');
    const code = fs.readFileSync(process.argv[1], 'utf8');

    function runViewer(shouldFail) {
        function makeClassList(initial = []) {
            const set = new Set(initial);
            return {
                add: (...cs) => cs.forEach(c => set.add(c)),
                remove: (...cs) => cs.forEach(c => set.delete(c)),
                contains: (c) => set.has(c),
                _set: set,
            };
        }
        function makeEl(id, extra = {}) {
            return Object.assign({
                id,
                value: '1',
                max: '1',
                disabled: false,
                textContent: '',
                innerHTML: '',
                style: { setProperty() {} },
                classList: makeClassList(),
                attributes: {},
                setAttribute(k, v) { this.attributes[k] = String(v); },
                getAttribute(k) { return this.attributes[k] || null; },
                addEventListener() {},
                querySelector() { return null; },
                querySelectorAll() { return []; },
                appendChild() {},
                focus() {},
                scrollTo() {},
                scrollTop: 0,
                scrollHeight: 1000,
                clientWidth: 900,
                clientHeight: 700,
                offsetHeight: 1000,
            }, extra);
        }

        const els = {
            pdfjsControlsGroup: makeEl('pdfjsControlsGroup', { classList: makeClassList(['d-inline-flex']) }),
            pdfFallbackBadge: makeEl('pdfFallbackBadge', { classList: makeClassList(['d-none']) }),
            btnPrevPage: makeEl('btnPrevPage'),
            btnNextPage: makeEl('btnNextPage'),
            btnZoomIn: makeEl('btnZoomIn'),
            btnZoomOut: makeEl('btnZoomOut'),
            btnFitWidth: makeEl('btnFitWidth'),
            btnToggleSearch: makeEl('btnToggleSearch'),
            pageNumberInput: makeEl('pageNumberInput', { value: '1' }),
            totalPagesText: makeEl('totalPagesText', { textContent: '...' }),
            zoomLevel: makeEl('zoomLevel', { textContent: '100%' }),
            pdfContainer: makeEl('pdfContainer'),
            pdfCanvasWrapper: makeEl('pdfCanvasWrapper', { style: { display: 'none' } }),
            pdfPagesContainer: makeEl('pdfPagesContainer'),
            pdfPageContainer: makeEl('pdfPageContainer'),
            pdfCanvas: makeEl('pdfCanvas', { getContext: () => ({}) }),
            pdfTextLayer: makeEl('pdfTextLayer', { style: { setProperty() {} } }),
            pdfLoadingSpinner: makeEl('pdfLoadingSpinner'),
            pdfFallbackIframe: makeEl('pdfFallbackIframe', {
                attributes: { src: '/material/1/file#view=FitH' },
                style: { display: 'none' },
                set src(v) { this.attributes.src = v; },
                get src() { return this.attributes.src; },
            }),
            pdfSearchBar: makeEl('pdfSearchBar', { style: { display: 'none' } }),
            pdfSearchInput: makeEl('pdfSearchInput'),
            pdfSearchStatus: makeEl('pdfSearchStatus'),
            btnPrevMatch: makeEl('btnPrevMatch'),
            btnNextMatch: makeEl('btnNextMatch'),
        };

        const documentMock = {
            getElementById: (id) => els[id] || null,
            querySelectorAll: () => [],
            createElement: (tag) => makeEl(tag),
            addEventListener() {},
        };

        const pdfjsMock = {
            GlobalWorkerOptions: { workerSrc: '' },
            renderTextLayer: () => ({ promise: Promise.resolve() }),
            getDocument: () => ({
                promise: shouldFail
                    ? Promise.reject(Object.assign(new Error('Failed to fetch'), { name: 'UnknownErrorException' }))
                    : Promise.resolve({
                        numPages: 42,
                        getPage: () => Promise.resolve({
                            getViewport: ({ scale }) => ({ width: 612 * scale, height: 792 * scale, scale }),
                            render: () => ({ promise: Promise.resolve() }),
                            getTextContent: () => Promise.resolve({ items: [{ str: 'Digital Marketing study notes' }] }),
                        }),
                    }),
            }),
        };

        const windowMock = {
            innerWidth: 1280,
            devicePixelRatio: 1,
            pdfjsLib: pdfjsMock,
            addEventListener() {},
        };

        const ctx = vm.createContext({
            window: windowMock,
            pdfjsLib: pdfjsMock,
            document: documentMock,
            console: { log() {}, warn() {}, error() {} },
            setTimeout,
            clearTimeout,
            Promise,
            Set,
            Math,
            parseInt,
            isNaN,
            RegExp,
        });
        vm.runInContext(code, ctx);
        return new Promise((resolve) => setTimeout(() => resolve({ els, windowMock }), 40));
    }

    (async () => {
        // 1. Success path: single authoritative PDF.js toolbar synced to 42 pages and zoom/nav/search
        const ok = await runViewer(false);
        if (String(ok.els.totalPagesText.textContent) !== '42') throw new Error('Expected 42 pages, got ' + ok.els.totalPagesText.textContent);
        if (ok.els.pdfFallbackIframe.src !== 'about:blank') throw new Error('Expected iframe unloaded, got ' + ok.els.pdfFallbackIframe.src);
        if (ok.els.pdfjsControlsGroup.classList.contains('d-none')) throw new Error('Controls should stay visible');
        ok.windowMock.zoomIn();
        if (ok.els.zoomLevel.textContent !== '125%') throw new Error('Expected 125% zoom, got ' + ok.els.zoomLevel.textContent);
        ok.windowMock.onPageInputChange('13');
        if (ok.els.pageNumberInput.value !== 13 && ok.els.pageNumberInput.value !== '13') throw new Error('Expected page 13');
        ok.windowMock.fitWidth();
        if (!String(ok.els.zoomLevel.textContent).startsWith('Fit (')) throw new Error('Expected Fit zoom');

        // 2. Fallback path: hides duplicate PDF.js controls, prevents 175% fake zoom, enables native iframe
        const fb = await runViewer(true);
        if (!fb.windowMock.isFallbackActive) throw new Error('Expected fallback active');
        if (!fb.els.pdfjsControlsGroup.classList.contains('d-none')) throw new Error('Expected PDF.js controls hidden');
        if (fb.els.pdfFallbackBadge.classList.contains('d-none')) throw new Error('Expected Native Viewer badge visible');
        if (fb.els.pdfFallbackIframe.style.display !== 'block') throw new Error('Expected iframe visible');
        fb.windowMock.zoomIn();
        fb.windowMock.zoomIn();
        fb.windowMock.zoomIn();
        if (fb.els.zoomLevel.textContent !== '100%') throw new Error('Zoom should remain guarded in fallback');
    })().catch((err) => { console.error(err); process.exit(1); });
    """
    sim = subprocess.run(['node', '-e', node_test, str(script_file)], capture_output=True, text=True)
    assert sim.returncode == 0, sim.stderr


def test_direct_tab_fresh_b2_presigned_url_head_and_authorization(prod_app, monkeypatch):
    """Verify Direct Tab uses StudyHub origin, refreshes presigned URLs, handles HEAD cleanly, and enforces auth."""
    from utils.database import get_connection

    signed_seq = [0]

    class FakeB2Storage:
        is_configured = True
        bucket_name = 'studyhub-storage-2026'

        def object_exists(self, key):
            return key == 'materials/1/algo.pdf'

        def object_info(self, key):
            if key != 'materials/1/algo.pdf':
                return None
            return {'ContentType': 'application/pdf', 'ContentLength': 4096}

        def get_presigned_url(self, key, download_name=None, inline=True):
            signed_seq[0] += 1
            return (
                f'https://s3.eu-central-003.backblazeb2.com/studyhub-storage-2026/{key}'
                f'?inline={1 if inline else 0}&seq={signed_seq[0]}'
            )

    monkeypatch.setattr('routes.main.get_storage', lambda: FakeB2Storage())
    monkeypatch.setattr(Config, 'GUEST_VIEW_LIMIT', 1)

    with prod_app.app_context():
        conn = get_connection()
        conn.execute("UPDATE materials SET file_path = 'b2://materials/1/algo.pdf' WHERE id = 1")
        conn.execute(
            "INSERT INTO materials (id, title, description, subject_id, category_id, file_name, file_path, file_type, is_active) "
            "VALUES (2, 'Inactive Draft', 'Hidden', 1, 1, 'draft.pdf', 'b2://materials/1/algo.pdf', 'pdf', 0)"
        )
        conn.execute(
            "INSERT INTO materials (id, title, description, subject_id, category_id, file_name, file_path, file_type, is_active) "
            "VALUES (3, 'Another PDF', 'Other', 1, 1, 'algo.pdf', 'b2://materials/1/algo.pdf', 'pdf', 1)"
        )
        conn.commit()
        conn.close()

    client = prod_app.test_client()

    # 1. Viewer page links Direct Tab to /material/1/direct (same-origin wrapper)
    view_resp = client.get('/material/1/view')
    assert view_resp.status_code == 200
    assert 'href="/material/1/direct"' in view_resp.get_data(as_text=True)

    # 2. Direct Tab returns 200 on StudyHub origin (prevents B2 /favicon.ico 403), never cached
    direct_resp = client.get('/material/1/direct')
    assert direct_resp.status_code == 200
    assert direct_resp.headers.get('Cache-Control') == 'private, no-store'
    assert 'noindex' in direct_resp.headers.get('X-Robots-Tag', '')
    direct_html = direct_resp.get_data(as_text=True)
    assert 'src="/material/1/file#view=FitH"' in direct_html
    assert 'favicon.svg' in direct_html
    assert 's3.eu-central-003.backblazeb2.com' not in direct_html

    # 3. Every GET /material/1/file generates a fresh presigned URL with no-store cache headers (even after expiry)
    r1 = client.get('/material/1/file', follow_redirects=False)
    r2 = client.get('/material/1/file', follow_redirects=False)
    assert r1.status_code == 302 and r2.status_code == 302
    assert r1.headers.get('Cache-Control') == 'private, no-store'
    assert 'seq=1' in r1.headers['Location']
    assert 'seq=2' in r2.headers['Location']

    # 4. HEAD /material/1/file and HEAD /material/1/download return 200 metadata instead of 302 -> B2 403
    h_file = client.head('/material/1/file', follow_redirects=False)
    assert h_file.status_code == 200
    assert h_file.headers.get('Content-Type') == 'application/pdf'
    assert h_file.headers.get('Content-Length') == '4096'
    assert h_file.headers.get('Accept-Ranges') == 'bytes'

    h_dl = client.head('/material/1/download', follow_redirects=False)
    assert h_dl.status_code == 200
    assert h_dl.headers.get('Content-Type') == 'application/pdf'

    # 5. Unauthorized / inactive / guest-limit / revoked-session access is blocked
    assert client.get('/material/2/direct').status_code == 404
    assert client.get('/material/2/file').status_code == 404

    # Guest already hit limit=1 on material 1; opening unviewed material 3 Direct Tab redirects to login
    unauth_guest = client.get('/material/3/direct', follow_redirects=False)
    assert unauth_guest.status_code == 302
    assert '/login' in unauth_guest.headers['Location']

    # Revoked user session cannot open Direct Tab
    sid, raw_token = _create_active_session(prod_app, user_id=1)
    with prod_app.app_context():
        with immediate_transaction() as conn:
            UserSession.revoke(conn, sid, reason='revoked test')
    revoked_client = prod_app.test_client()
    with revoked_client.session_transaction() as sess:
        sess['user_id'] = 1
        sess['session_token'] = raw_token
    revoked_direct = revoked_client.get('/material/1/direct', follow_redirects=False)
    assert revoked_direct.status_code == 302
    assert '/login' in revoked_direct.headers['Location']
