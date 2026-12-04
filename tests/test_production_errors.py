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
    with patch('utils.realtime.User.get_by_id', side_effect=psycopg.OperationalError('db down')) as mocked_lookup:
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
