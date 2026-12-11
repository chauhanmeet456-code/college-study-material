"""Comprehensive tests for the centralized Gmail API (HTTPS) email service
and every StudyHub transactional email workflow.
"""

import base64
from email import message_from_bytes
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from werkzeug.security import generate_password_hash

from config import Config
from utils.gmail_service import (
    GMAIL_SEND_SCOPE,
    GMAIL_TOKEN_URI,
    GmailEmailService,
)
from utils.otp import OTPManager


def _http_error(status, reason):
    resp = SimpleNamespace(status=status, reason=reason)
    content = json.dumps({
        'error': {
            'code': status,
            'message': reason,
            'errors': [{'reason': reason}],
        }
    }).encode('utf-8')
    return HttpError(resp=resp, content=content)


def _decode_raw_mime(raw_b64url):
    decoded = base64.urlsafe_b64decode(raw_b64url.encode('ascii'))
    return message_from_bytes(decoded)


def _init_gmail_test_db(db_path):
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
        "VALUES (1, 'Student Test', 'student@example.test', ?, 1, 0)",
        (generate_password_hash('SecretPass123!'),),
    )
    conn.execute(
        "INSERT INTO admins (id, name, username, email, password_hash) "
        "VALUES (1, 'Admin', 'admin', 'studyhubsupport456@gmail.com', ?)",
        (generate_password_hash('AdminPass123!'),),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def gmail_app(tmp_path, monkeypatch):
    from conftest import (
        SAVED_SEND_EMAIL,
        SAVED_SEND_OTP_EMAIL,
        SAVED_IS_CONFIGURED,
        SAVED_MAX_SEND_ATTEMPTS,
    )
    from app import create_app

    db_path = str(tmp_path / 'gmail_api_test.sqlite')
    _init_gmail_test_db(db_path)

    original = {
        'USE_SQLITE': Config.USE_SQLITE,
        'USE_POSTGRES': Config.USE_POSTGRES,
        'SQLITE_DB': Config.SQLITE_DB,
        'RUN_SCHEMA_EXTENSIONS': Config.RUN_SCHEMA_EXTENSIONS,
        'SECRET_KEY': Config.SECRET_KEY,
        'IS_RENDER': Config.IS_RENDER,
        'FORCE_HTTPS': Config.FORCE_HTTPS,
        'SESSION_COOKIE_SECURE': Config.SESSION_COOKIE_SECURE,
        'GMAIL_CLIENT_ID': Config.GMAIL_CLIENT_ID,
        'GMAIL_CLIENT_SECRET': Config.GMAIL_CLIENT_SECRET,
        'GMAIL_REFRESH_TOKEN': Config.GMAIL_REFRESH_TOKEN,
        'GMAIL_SENDER_EMAIL': Config.GMAIL_SENDER_EMAIL,
        'GOOGLE_CLIENT_ID': Config.GOOGLE_CLIENT_ID,
        'GOOGLE_CLIENT_SECRET': Config.GOOGLE_CLIENT_SECRET,
        'OTP_RESEND_COOLDOWN_SECONDS': Config.OTP_RESEND_COOLDOWN_SECONDS,
    }

    monkeypatch.setattr(Config, 'USE_SQLITE', True)
    monkeypatch.setattr(Config, 'USE_POSTGRES', False)
    monkeypatch.setattr(Config, 'SQLITE_DB', db_path)
    monkeypatch.setattr(Config, 'RUN_SCHEMA_EXTENSIONS', True)
    monkeypatch.setattr(Config, 'SECRET_KEY', 'gmail-test-secret')
    monkeypatch.setattr(Config, 'IS_RENDER', False)
    monkeypatch.setattr(Config, 'FORCE_HTTPS', False)
    monkeypatch.setattr(Config, 'SESSION_COOKIE_SECURE', False)
    monkeypatch.setattr(Config, 'GMAIL_CLIENT_ID', 'oauth-client-id-123')
    monkeypatch.setattr(Config, 'GMAIL_CLIENT_SECRET', 'oauth-client-secret-456')
    monkeypatch.setattr(Config, 'GMAIL_REFRESH_TOKEN', 'offline-refresh-token-789')
    monkeypatch.setattr(Config, 'GMAIL_SENDER_EMAIL', 'studyhubsupport456@gmail.com')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'login-client-id-123')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'login-client-secret-456')
    monkeypatch.setattr(Config, 'OTP_RESEND_COOLDOWN_SECONDS', 0)

    OTPManager.send_email = staticmethod(SAVED_SEND_EMAIL)
    OTPManager.send_otp_email = staticmethod(SAVED_SEND_OTP_EMAIL)
    OTPManager.is_configured = staticmethod(SAVED_IS_CONFIGURED)
    OTPManager.MAX_SEND_ATTEMPTS = SAVED_MAX_SEND_ATTEMPTS
    OTPManager.RETRY_DELAY_SECONDS = 0
    GmailEmailService.clear_cached_credentials()

    app = create_app()
    app.config['TESTING'] = True
    yield app

    GmailEmailService.clear_cached_credentials()
    for k, v in original.items():
        monkeypatch.setattr(Config, k, v)


@pytest.fixture
def captured_gmail_sends(gmail_app):
    """Mock Credentials.refresh and googleapiclient.discovery.build at the HTTP boundary."""
    sent = []

    def fake_refresh(self, request):
        self.token = 'fresh-https-access-token'

    def fake_build(service_name, version, http=None, cache_discovery=False):
        assert service_name == 'gmail'
        assert version == 'v1'
        assert cache_discovery is False
        assert http is not None

        class _Exec:
            def __init__(self, userId, body):
                self._userId = userId
                self._body = body

            def execute(self, num_retries=0):
                mime = _decode_raw_mime(self._body['raw'])
                sent.append({
                    'userId': self._userId,
                    'raw': self._body['raw'],
                    'mime': mime,
                })
                return {'id': f'gmail-msg-{len(sent)}', 'labelIds': ['SENT']}

        class _Msgs:
            def send(self, userId='me', body=None):
                return _Exec(userId, body)

        class _Users:
            def messages(self):
                return _Msgs()

        class _Svc:
            def users(self):
                return _Users()

        return _Svc()

    with patch('google.oauth2.credentials.Credentials.refresh', fake_refresh), \
         patch('utils.gmail_service.build', side_effect=fake_build):
        yield sent


def test_mime_encoding_html_plain_multiple_recipients_and_attachments(gmail_app, captured_gmail_sends):
    """Verify Base64 URL-safe MIME encoding, HTML+plain parts, multiple recipients, and attachments."""
    result = GmailEmailService.send_email(
        to_email=['one@example.com', 'two@example.com'],
        subject='Multi Recipient Test',
        body='<p>Hello <strong>World</strong></p>',
        cc='cc@example.com',
        bcc='bcc@example.com',
        attachments=[('notes.txt', b'sample attachment bytes', 'text/plain')],
    )
    assert result.is_success
    assert len(captured_gmail_sends) == 1
    req = captured_gmail_sends[0]
    assert req['userId'] == 'me'

    msg = req['mime']
    assert msg['From'] == 'studyhubsupport456@gmail.com'
    assert msg['To'] == 'one@example.com, two@example.com'
    assert msg['Cc'] == 'cc@example.com'
    assert msg['Bcc'] == 'bcc@example.com'
    assert msg['Subject'] == 'Multi Recipient Test'
    assert msg.is_multipart()

    payloads = [part.get_content_type() for part in msg.walk()]
    assert 'text/plain' in payloads
    assert 'text/html' in payloads
    assert 'multipart/mixed' in payloads

    attachments = [
        part.get_filename()
        for part in msg.walk()
        if part.get_filename()
    ]
    assert attachments == ['notes.txt']


def test_oauth_credentials_refresh_scope_and_cache_invalidation(gmail_app, monkeypatch):
    """Verify OAuth2 offline credentials use gmail.send scope and refresh on expired/invalid grant."""
    refresh_calls = []

    def fake_refresh_ok(self, request):
        refresh_calls.append(list(self.scopes or []))
        assert self.token_uri == GMAIL_TOKEN_URI
        self.token = 'refreshed-access-token'

    with patch('google.oauth2.credentials.Credentials.refresh', fake_refresh_ok):
        creds1 = GmailEmailService._get_credentials(15)
        creds2 = GmailEmailService._get_credentials(15)
        assert creds1 is creds2
        assert creds1.token == 'refreshed-access-token'
        assert refresh_calls == [[GMAIL_SEND_SCOPE]]

    # Now simulate revoked refresh token on fresh credentials
    GmailEmailService.clear_cached_credentials()
    with patch('google.oauth2.credentials.Credentials.refresh', side_effect=RefreshError('invalid_grant')):
        res = GmailEmailService.send_email('a@example.com', 'Sub', '<p>Hi</p>')
        assert res.is_failure
        assert not res.retryable
        assert GmailEmailService._cached_credentials is None


def test_gmail_quota_and_http_error_handling(gmail_app):
    """Verify quota 429 retryability, dailyLimitExceeded non-retry, and 401 auth failure."""
    call_count = 0

    def quota_then_succeed(service_name, version, http=None, cache_discovery=False):
        class _Exec:
            def execute(self, num_retries=0):
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise _http_error(429, 'rateLimitExceeded')
                return {'id': 'msg-after-429'}

        class _Msgs:
            def send(self, userId='me', body=None):
                return _Exec()

        class _Users:
            def messages(self):
                return _Msgs()

        class _Svc:
            def users(self):
                return _Users()

        return _Svc()

    with patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=quota_then_succeed):
        res = GmailEmailService.send_email('user@example.com', 'Quota Test', '<p>Hi</p>', retry_delay=0)
        assert res.is_success
        assert call_count == 2

    # dailyLimitExceeded (403) must fail without retrying
    daily_calls = 0

    def daily_limit_error(service_name, version, http=None, cache_discovery=False):
        class _Exec:
            def execute(self, num_retries=0):
                nonlocal daily_calls
                daily_calls += 1
                raise _http_error(403, 'dailyLimitExceeded')

        class _Msgs:
            def send(self, userId='me', body=None):
                return _Exec()

        class _Users:
            def messages(self):
                return _Msgs()

        class _Svc:
            def users(self):
                return _Users()

        return _Svc()

    with patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=daily_limit_error):
        res2 = GmailEmailService.send_email('user@example.com', 'Daily Limit', '<p>Hi</p>', retry_delay=0)
        assert res2.is_failure
        assert not res2.retryable
        assert daily_calls == 1


def test_login_otp_resend_verification_forgot_password_delete_and_notifications(gmail_app, captured_gmail_sends):
    """End-to-end verification of every email workflow over the mocked Gmail API."""
    client = gmail_app.test_client()

    # 1. Login OTP workflow
    page = client.get('/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    r_login = client.post('/login', data={
        'csrf_token': csrf,
        'email': 'student@example.test',
        'password': 'SecretPass123!',
    })
    assert r_login.status_code == 200
    assert len(captured_gmail_sends) == 1
    assert captured_gmail_sends[0]['mime']['To'] == 'student@example.test'
    assert captured_gmail_sends[0]['mime']['Subject'] == 'Your StudyHub Login OTP'

    # 2. OTP Resend workflow (/api/send-otp)
    r_resend = client.post(
        '/api/send-otp',
        json={'email': 'student@example.test', 'purpose': 'login'},
        headers={'X-CSRF-Token': csrf},
    )
    assert r_resend.status_code == 200
    assert r_resend.get_json()['success'] is True
    assert len(captured_gmail_sends) == 2
    assert captured_gmail_sends[1]['mime']['Subject'] == 'Your StudyHub Login OTP'

    # 3. Registration email verification OTP workflow
    r_reg = client.post(
        '/api/send-otp',
        json={'email': 'newstudent@example.test', 'purpose': 'register'},
        headers={'X-CSRF-Token': csrf},
    )
    assert r_reg.status_code == 200
    assert len(captured_gmail_sends) == 3
    assert captured_gmail_sends[2]['mime']['To'] == 'newstudent@example.test'
    assert captured_gmail_sends[2]['mime']['Subject'] == 'Your StudyHub Registration OTP'

    # Complete login using latest OTP
    with client.session_transaction() as sess:
        latest_otp = sess['otp_login_student@example.test']['otp']
    r_otp_verify = client.post('/login', data={'csrf_token': csrf, 'otp': latest_otp})
    assert r_otp_verify.status_code == 302

    # 4. Account deletion OTP email workflow
    r_del = client.post('/profile/delete-account', data={
        'csrf_token': csrf,
        'password': 'SecretPass123!',
    }, follow_redirects=False)
    assert r_del.status_code == 302
    assert '/profile/confirm-delete-account' in r_del.headers['Location']
    assert len(captured_gmail_sends) == 4
    assert captured_gmail_sends[3]['mime']['Subject'] == 'Confirm Your Account Deletion - StudyHub'

    # 5. Student forgot-password OTP workflow
    client.get('/logout')
    r_forgot = client.post('/forgot-password', data={
        'csrf_token': csrf,
        'email': 'student@example.test',
    }, follow_redirects=False)
    assert r_forgot.status_code == 302
    assert len(captured_gmail_sends) == 5
    assert captured_gmail_sends[4]['mime']['Subject'] == 'Your StudyHub Password Reset OTP'

    # 6. Admin forgot-password email workflow
    admin_client = gmail_app.test_client()
    admin_client.get('/admin/login')
    with admin_client.session_transaction() as sess:
        admin_csrf = sess['_csrf_token']
    r_admin_fp = admin_client.post('/admin/forgot-password', data={
        'csrf_token': admin_csrf,
        'email': 'studyhubsupport456@gmail.com',
    }, follow_redirects=False)
    assert r_admin_fp.status_code == 302
    assert len(captured_gmail_sends) == 6
    assert captured_gmail_sends[5]['mime']['To'] == 'studyhubsupport456@gmail.com'
    assert captured_gmail_sends[5]['mime']['Subject'] == 'Reset your StudyHub admin password'

    # 7. Admin notification template delivery (transactional)
    from utils.notifications import send_template_notification, NotificationService
    with gmail_app.app_context():
        notif_res = send_template_notification(
            'session_terminated',
            'student@example.test',
            related_id=1,
            dedupe_key='gmail-api-test-session-term',
        )
        assert notif_res == NotificationService.RESULT_SENT
    assert len(captured_gmail_sends) == 7
    assert captured_gmail_sends[6]['mime']['Subject'] == 'Your StudyHub Session Was Ended'


def test_admin_forgot_password_does_not_report_success_on_gmail_failure(gmail_app):
    """Never flash success when Gmail API fails to send the admin reset link."""
    client = gmail_app.test_client()
    client.get('/admin/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    with patch('google.oauth2.credentials.Credentials.refresh', side_effect=RefreshError('invalid_grant')):
        res = client.post('/admin/forgot-password', data={
            'csrf_token': csrf,
            'email': 'studyhubsupport456@gmail.com',
        }, follow_redirects=True)
        html = res.get_data(as_text=True)
        assert 'Password reset link sent to your email.' not in html
        assert 'We could not send the password reset email' in html


def test_gmail_oauth_remains_separate_from_google_login(gmail_app, monkeypatch):
    """Gmail sending credentials never overwrite or break Google Sign-In OAuth."""
    from utils.google_oauth import google_callback_uri, google_oauth_enabled, init_google_oauth

    monkeypatch.setattr(gmail_app.config, 'update', gmail_app.config.update)
    gmail_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    gmail_app.config['GOOGLE_CLIENT_ID'] = Config.GOOGLE_CLIENT_ID
    gmail_app.config['GOOGLE_CLIENT_SECRET'] = Config.GOOGLE_CLIENT_SECRET
    init_google_oauth(gmail_app)

    # Clear Gmail credentials -> Gmail sending disabled, Google Sign-In still enabled!
    monkeypatch.setattr(Config, 'GMAIL_CLIENT_ID', '')
    monkeypatch.setattr(Config, 'GMAIL_CLIENT_SECRET', '')
    monkeypatch.setattr(Config, 'GMAIL_REFRESH_TOKEN', '')
    assert GmailEmailService.is_configured() is False
    with gmail_app.test_request_context():
        assert google_oauth_enabled() is True
        assert google_callback_uri() == 'https://studyhub.example/google/callback'


def test_http_error_diagnostic_logging_and_redaction(gmail_app, caplog):
    """HttpError logs API reason and message safely without exposing secrets, tokens, OTPs, or emails."""
    import logging

    def fail_with_http_error(http_error):
        def _build(service_name, version, http=None, cache_discovery=False):
            class _Exec:
                def execute(self, num_retries=0):
                    raise http_error

            class _Msgs:
                def send(self, userId='me', body=None):
                    return _Exec()

            class _Users:
                def messages(self):
                    return _Msgs()

            class _Svc:
                def users(self):
                    return _Users()

            return _Svc()

        return _build

    # 1. Realistic 403 Google API JSON error (e.g., Gmail API disabled / not configured)
    api_err = HttpError(
        resp=SimpleNamespace(status=403, reason='Forbidden'),
        content=json.dumps({
            'error': {
                'code': 403,
                'message': 'Gmail API has not been used in project 123456789 or it is disabled.',
                'errors': [{
                    'reason': 'accessNotConfigured',
                    'message': 'Gmail API has not been used in project 123456789 or it is disabled.',
                }],
                'status': 'PERMISSION_DENIED',
            }
        }).encode('utf-8'),
    )

    with caplog.at_level(logging.WARNING, logger='studyhub.gmail'), \
         patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'ya29.live-secret-token')), \
         patch('utils.gmail_service.build', side_effect=fail_with_http_error(api_err)):
        res = GmailEmailService.send_email('student@example.test', 'OTP', '<p>Your OTP is 842910</p>', retry_delay=0)

    assert res.is_failure
    assert res.phase == 'send'
    assert not res.retryable
    assert 'phase=send' in caplog.text
    assert 'status=403' in caplog.text
    assert 'exception=HttpError' in caplog.text
    assert 'reason=accessNotConfigured' in caplog.text
    assert 'message=Gmail API has not been used in project 123456789 or it is disabled.' in caplog.text
    assert 'student@example.test' not in caplog.text
    assert '842910' not in caplog.text
    assert 'ya29.live-secret-token' not in caplog.text

    # 2. HttpError payload echoing email, tokens, client_secret, and OTP -> all must be redacted
    caplog.clear()
    leaky_err = HttpError(
        resp=SimpleNamespace(status=400, reason='Bad Request'),
        content=json.dumps({
            'error': {
                'code': 400,
                'message': (
                    'Invalid recipient student@example.test; '
                    'ya29.secretAccessToken123 1//secretRefreshToken456 '
                    'client_secret=super-secret-val otp=991122'
                ),
                'errors': [{'reason': 'invalidArgument'}],
            }
        }).encode('utf-8'),
    )

    with caplog.at_level(logging.WARNING, logger='studyhub.gmail'), \
         patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=fail_with_http_error(leaky_err)):
        res2 = GmailEmailService.send_email('student@example.test', 'OTP', '<p>Code</p>', retry_delay=0)

    assert res2.is_failure
    assert res2.phase == 'send'
    assert not res2.retryable
    assert 'reason=invalidArgument' in caplog.text
    assert '[redacted-email]' in caplog.text
    assert 'student@example.test' not in caplog.text
    assert 'secretAccessToken123' not in caplog.text
    assert 'secretRefreshToken456' not in caplog.text
    assert 'super-secret-val' not in caplog.text
    assert '991122' not in caplog.text

    # 3. Malformed non-JSON HttpError.content -> does not raise or log raw payload secrets
    caplog.clear()
    bad_json_err = HttpError(
        resp=SimpleNamespace(status=403, reason='Forbidden'),
        content=b'<html>raw secret=never-leak-this student@example.test</html>',
    )

    with caplog.at_level(logging.WARNING, logger='studyhub.gmail'), \
         patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=fail_with_http_error(bad_json_err)):
        res3 = GmailEmailService.send_email('student@example.test', 'OTP', '<p>Code</p>', retry_delay=0)

    assert res3.is_failure
    assert 'status=403' in caplog.text
    assert 'exception=HttpError' in caplog.text
    assert 'never-leak-this' not in caplog.text
    assert 'student@example.test' not in caplog.text


def test_api_send_otp_success_failure_and_ambiguous_gmail_results(gmail_app, caplog):
    """Verify /api/send-otp traces through OTPManager.send_email -> GmailEmailService for success, failure, and ambiguous results."""
    import logging
    import socket

    client = gmail_app.test_client()
    client.get('/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    send_email_calls = []
    orig_send_email = OTPManager.send_email

    def spy_send_email(to_email, subject, body, **kwargs):
        res = orig_send_email(to_email, subject, body, **kwargs)
        send_email_calls.append(res)
        return res

    def build_with_exec(exec_fn):
        def _build(service_name, version, http=None, cache_discovery=False):
            class _Exec:
                def execute(self, num_retries=0):
                    return exec_fn()

            class _Msgs:
                def send(self, userId='me', body=None):
                    return _Exec()

            class _Users:
                def messages(self):
                    return _Msgs()

            class _Svc:
                def users(self):
                    return _Users()

            return _Svc()

        return _build

    with patch.object(OTPManager, 'send_email', side_effect=spy_send_email):
        # 1. Successful Gmail API delivery (200 + message id)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='studyhub.auth'), \
             patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'ya29.secret-tok')), \
             patch('utils.gmail_service.build', side_effect=build_with_exec(lambda: {'id': 'gmail-otp-1'})):
            r_ok = client.post(
                '/api/send-otp',
                json={'email': 'student@example.test', 'purpose': 'login'},
                headers={'X-CSRF-Token': csrf},
            )

        assert r_ok.status_code == 200
        d_ok = r_ok.get_json()
        assert d_ok['success'] is True
        assert d_ok['remaining_resends'] == 2
        assert len(send_email_calls) == 1
        assert send_email_calls[-1].is_success
        assert send_email_calls[-1].phase == 'send'
        assert send_email_calls[-1].status_code == 200
        assert 'delivery_result=success' in caplog.text
        assert 'phase=send' in caplog.text
        assert 'status=200' in caplog.text
        assert 'exception=none' in caplog.text
        with client.session_transaction() as sess:
            otp_1 = sess['otp_login_student@example.test']['otp']
        assert otp_1 not in caplog.text
        assert 'student@example.test' not in caplog.text
        assert 'ya29.secret-tok' not in caplog.text
        assert 'oauth-client-secret-456' not in caplog.text
        assert 'offline-refresh-token-789' not in caplog.text

        # 2. Failed Gmail API delivery (403 accessNotConfigured) -> never returns success: true
        caplog.clear()
        err_403 = _http_error(403, 'accessNotConfigured')
        with caplog.at_level(logging.INFO, logger='studyhub.auth'), \
             patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
             patch('utils.gmail_service.build', side_effect=build_with_exec(lambda: (_ for _ in ()).throw(err_403))):
            r_fail = client.post(
                '/api/send-otp',
                json={'email': 'student@example.test', 'purpose': 'login'},
                headers={'X-CSRF-Token': csrf},
            )

        assert r_fail.status_code == 503
        d_fail = r_fail.get_json()
        assert d_fail['success'] is False
        assert d_fail['remaining_resends'] == 2
        assert len(send_email_calls) == 2
        assert send_email_calls[-1].is_failure
        assert 'delivery_result=failure' in caplog.text
        assert 'phase=send' in caplog.text
        assert 'status=403' in caplog.text
        assert 'exception=HttpError' in caplog.text
        with client.session_transaction() as sess:
            otp_2 = sess['otp_login_student@example.test']['otp']
        assert otp_2 not in caplog.text
        assert 'student@example.test' not in caplog.text

        # 3. Ambiguous Gmail API timeout during send -> returns 202 with success: False, ambiguous: True
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='studyhub.auth'), \
             patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
             patch('utils.gmail_service.build', side_effect=build_with_exec(lambda: (_ for _ in ()).throw(socket.timeout('read timed out')))):
            r_amb = client.post(
                '/api/send-otp',
                json={'email': 'student@example.test', 'purpose': 'login'},
                headers={'X-CSRF-Token': csrf},
            )

        assert r_amb.status_code == 202
        d_amb = r_amb.get_json()
        assert d_amb['success'] is False
        assert d_amb['ambiguous'] is True
        assert d_amb['remaining_resends'] == 2
        assert len(send_email_calls) == 3
        assert send_email_calls[-1].is_ambiguous
        assert 'delivery_result=ambiguous' in caplog.text
        assert 'phase=send' in caplog.text
        assert 'exception=TimeoutError' in caplog.text or 'exception=timeout' in caplog.text
        with client.session_transaction() as sess:
            otp_3 = sess['otp_login_student@example.test']['otp']
        assert otp_3 not in caplog.text
        assert 'student@example.test' not in caplog.text

    # 4. Unexpected non-EmailDeliveryResult return (e.g. raw True bool) must not return success: True
    with patch.object(OTPManager, 'send_otp_email', return_value=True):
        r_bad = client.post(
            '/api/send-otp',
            json={'email': 'student@example.test', 'purpose': 'login'},
            headers={'X-CSRF-Token': csrf},
        )
    assert r_bad.status_code == 503
    assert r_bad.get_json()['success'] is False


def test_registration_and_login_never_send_unintended_test_email(gmail_app, captured_gmail_sends):
    """Registration sends 0 emails; login and forgot-password send only legitimate deduplicated OTP emails."""
    client = gmail_app.test_client()
    reg_page = client.get('/register')
    assert reg_page.status_code == 200
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    new_email = 'brandnewstudent@example.test'
    r_reg = client.post('/register', data={
        'csrf_token': csrf,
        'name': 'Brand New Student',
        'email': new_email,
        'password': 'NewUserPass123!',
        'confirm_password': 'NewUserPass123!',
    }, follow_redirects=False)
    assert r_reg.status_code == 302
    assert len(captured_gmail_sends) == 0

    # Log in with the newly created user -> sends exactly 1 Login OTP email, never any test email
    r_login = client.post('/login', data={
        'csrf_token': csrf,
        'email': new_email,
        'password': 'NewUserPass123!',
    })
    assert r_login.status_code == 200
    assert len(captured_gmail_sends) == 1

    # Duplicate login submit while OTP is active must not send a duplicate email
    r_login_dup = client.post('/login', data={
        'csrf_token': csrf,
        'email': new_email,
        'password': 'NewUserPass123!',
    })
    assert r_login_dup.status_code == 200
    assert len(captured_gmail_sends) == 1

    msg = captured_gmail_sends[0]['mime']
    assert msg['From'] == 'studyhubsupport456@gmail.com'
    assert msg['To'] == new_email
    assert msg['Subject'] == 'Your StudyHub Login OTP'
    assert msg['Date']
    assert msg['Message-ID']
    assert msg['X-Entity-Ref-ID']
    content_types = [part.get_content_type() for part in msg.walk()]
    assert 'text/plain' in content_types
    assert 'text/html' in content_types

    # Resend limits (3 allowed, 4th blocked with 429)
    for expected_remaining in (2, 1, 0):
        rr = client.post(
            '/api/send-otp',
            json={'email': new_email, 'purpose': 'login'},
            headers={'X-CSRF-Token': csrf},
        )
        assert rr.status_code == 200
        assert rr.get_json()['remaining_resends'] == expected_remaining
    assert len(captured_gmail_sends) == 4

    r_blocked = client.post(
        '/api/send-otp',
        json={'email': new_email, 'purpose': 'login'},
        headers={'X-CSRF-Token': csrf},
    )
    assert r_blocked.status_code == 429
    assert r_blocked.get_json()['success'] is False
    assert len(captured_gmail_sends) == 4

    # Password reset sends 1 OTP email (double submit does not duplicate)
    client.get('/forgot-password')
    r_fp1 = client.post('/forgot-password', data={
        'csrf_token': csrf,
        'email': new_email,
    }, follow_redirects=False)
    assert r_fp1.status_code == 302
    assert len(captured_gmail_sends) == 5

    r_fp2 = client.post('/forgot-password', data={
        'csrf_token': csrf,
        'email': new_email,
    }, follow_redirects=False)
    assert r_fp2.status_code == 302
    assert len(captured_gmail_sends) == 5
    assert captured_gmail_sends[4]['mime']['Subject'] == 'Your StudyHub Password Reset OTP'

    for sent in captured_gmail_sends:
        raw_mime = sent['mime'].as_string()
        assert 'StudyHub Gmail API Test' not in raw_mime
        assert 'Test successful' not in raw_mime


def test_api_acceptance_metadata_and_failed_resend_preserves_prior_otp(gmail_app, caplog):
    """Gmail API 200 sets accepted_by_api & message_id; failed resend preserves previous valid OTP."""
    import logging

    def _build_ok(service_name, version, http=None, cache_discovery=False):
        class _Exec:
            def execute(self, num_retries=0):
                return {'id': 'msg-accepted-abc'}

        class _Msgs:
            def send(self, userId='me', body=None):
                return _Exec()

        class _Users:
            def messages(self):
                return _Msgs()

        class _Svc:
            def users(self):
                return _Users()

        return _Svc()

    with caplog.at_level(logging.INFO, logger='studyhub.gmail'), \
         patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=_build_ok):
        res = GmailEmailService.send_email('student@example.test', 'Login', '<p>Code 123456</p>')

    assert res.is_success
    assert res.accepted_by_api is True
    assert res.status_code == 200
    assert res.message_id == 'msg-accepted-abc'
    assert 'accepted_by_api=yes' in caplog.text
    assert 'message_id=msg-accepted-abc' in caplog.text

    # Failed /api/send-otp resend preserves previously stored valid OTP
    import time as _time
    client = gmail_app.test_client()
    client.get('/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']
        sess['otp_login_student@example.test'] = {
            'otp': '654321',
            'timestamp': _time.time() - 10,
            'attempts': 0,
            'resend_count': 0,
            'ip_address': '127.0.0.1',
            'purpose': 'login',
        }

    err_500 = _http_error(500, 'backendError')
    def _build_fail(service_name, version, http=None, cache_discovery=False):
        class _Exec:
            def execute(self, num_retries=0):
                raise err_500

        class _Msgs:
            def send(self, userId='me', body=None):
                return _Exec()

        class _Users:
            def messages(self):
                return _Msgs()

        class _Svc:
            def users(self):
                return _Users()

        return _Svc()

    with patch('google.oauth2.credentials.Credentials.refresh', lambda self, req: setattr(self, 'token', 'tok')), \
         patch('utils.gmail_service.build', side_effect=_build_fail):
        r_fail = client.post(
            '/api/send-otp',
            json={'email': 'student@example.test', 'purpose': 'login'},
            headers={'X-CSRF-Token': csrf},
        )
    assert r_fail.status_code == 503
    assert r_fail.get_json()['success'] is False
    with client.session_transaction() as sess:
        assert sess['otp_login_student@example.test']['otp'] == '654321'


def test_gmail_service_uses_gmail_client_credentials_exclusively(gmail_app, monkeypatch):
    """GmailEmailService must load GMAIL_CLIENT_ID/GMAIL_CLIENT_SECRET and never depend on GOOGLE_CLIENT_*."""
    from utils.google_oauth import google_oauth_enabled, init_google_oauth

    # Clear Google Login OAuth credentials -> Gmail API must remain fully configured
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', '')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', '')
    gmail_app.config['GOOGLE_CLIENT_ID'] = ''
    gmail_app.config['GOOGLE_CLIENT_SECRET'] = ''
    init_google_oauth(gmail_app)

    assert GmailEmailService.is_configured() is True
    with gmail_app.test_request_context():
        assert google_oauth_enabled() is False

    refreshed_clients = []

    def _fake_refresh(self, req):
        refreshed_clients.append((self.client_id, self.client_secret, self.refresh_token))
        self.token = 'access-token-from-gmail-client'

    with patch('google.oauth2.credentials.Credentials.refresh', _fake_refresh):
        creds = GmailEmailService._get_credentials(15)

    assert creds.client_id == 'oauth-client-id-123'
    assert creds.client_secret == 'oauth-client-secret-456'
    assert creds.refresh_token == 'offline-refresh-token-789'
    assert refreshed_clients == [('oauth-client-id-123', 'oauth-client-secret-456', 'offline-refresh-token-789')]

    # Clearing GMAIL_CLIENT_ID disables Gmail API even when GOOGLE_CLIENT_* is populated
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'login-only-id')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'login-only-secret')
    monkeypatch.setattr(Config, 'GMAIL_CLIENT_ID', '')
    assert GmailEmailService.is_configured() is False


def test_separated_oauth_end_to_end_gmail_google_and_password_otp(
    gmail_app, captured_gmail_sends, monkeypatch,
):
    """Verify Gmail OTP, Continue with Google, Google callback, and password+OTP login together."""
    from utils.google_oauth import init_google_oauth

    gmail_app.config['PUBLIC_BASE_URL'] = 'https://studyhub.example'
    gmail_app.config['GOOGLE_CLIENT_ID'] = 'login-client-id-123'
    gmail_app.config['GOOGLE_CLIENT_SECRET'] = 'login-client-secret-456'
    init_google_oauth(gmail_app)

    client = gmail_app.test_client()

    # 1. Google Login redirect uses GOOGLE_CLIENT_ID (not GMAIL_CLIENT_ID)
    fake_oauth_client = MagicMock()
    fake_oauth_client.authorize_redirect.side_effect = (
        lambda redirect_uri: gmail_app.response_class(
            status=302,
            headers={'Location': f'https://accounts.google.com/o/oauth2/v2/auth?client_id=login-client-id-123&redirect_uri={redirect_uri}'},
        )
    )
    fake_oauth_client.authorize_access_token.return_value = {
        'userinfo': {
            'email': 'googleuser@example.test',
            'email_verified': True,
            'sub': 'google-sub-999',
            'name': 'Google Student',
        }
    }
    monkeypatch.setitem(gmail_app.extensions, 'google_oauth_client', fake_oauth_client)

    r_google = client.get('/google/register')
    assert r_google.status_code == 302
    assert 'client_id=login-client-id-123' in r_google.headers['Location']
    assert 'oauth-client-id-123' not in r_google.headers['Location']
    fake_oauth_client.authorize_redirect.assert_called_once_with('https://studyhub.example/google/callback')

    # 2. Google OAuth callback registers & signs the new user in
    r_cb = client.get('/google/callback')
    assert r_cb.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get('user_id') is not None
    client.get('/logout')

    # 3. Existing email/password login + Gmail API OTP verification
    client.get('/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    r_pw = client.post('/login', data={
        'csrf_token': csrf,
        'email': 'student@example.test',
        'password': 'SecretPass123!',
    })
    assert r_pw.status_code == 200
    assert len(captured_gmail_sends) == 1
    assert captured_gmail_sends[0]['mime']['To'] == 'student@example.test'

    with client.session_transaction() as sess:
        otp_code = sess['otp_login_student@example.test']['otp']

    r_verify = client.post('/login', data={'csrf_token': csrf, 'otp': otp_code})
    assert r_verify.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get('user_id') is not None


def test_refresh_error_logs_sanitized_reason_without_secrets(gmail_app, caplog):
    """RefreshError (e.g. invalid_grant) must log sanitized reason without secrets."""
    GmailEmailService.clear_cached_credentials()
    exc = RefreshError(
        'invalid_grant: Token has been expired or revoked.',
        {
            'error': 'invalid_grant',
            'error_description': 'Token has been expired or revoked. refresh_token=1//secret999',
        },
    )

    caplog.set_level('WARNING', logger='studyhub.gmail')
    with patch('google.oauth2.credentials.Credentials.refresh', side_effect=exc):
        result = GmailEmailService.send_email(
            to_email='student@example.test',
            subject='Your StudyHub Login Verification Code',
            body='<p>OTP 482910</p>',
        )

    assert result.is_failure is True
    assert result.phase == 'auth'
    assert result.status_code == 401
    assert result.exception_type == 'RefreshError'
    assert result.error_reason == 'invalid_grant'
    assert result.retryable is False

    log_text = caplog.text
    assert 'reason=invalid_grant' in log_text
    assert 'Token has been expired or revoked.' in log_text
    assert '1//secret999' not in log_text
    assert 'offline-refresh-token-789' not in log_text
    assert 'oauth-client-secret-456' not in log_text
    assert '482910' not in log_text
    assert 'student@example.test' not in log_text


def test_login_and_api_send_otp_log_refresh_error_diagnostics(gmail_app, caplog):
    """Both /login and /api/send-otp log safe diagnostics on RefreshError without leaking OTPs/secrets."""
    GmailEmailService.clear_cached_credentials()
    exc = RefreshError(
        'invalid_grant: Token has been expired or revoked.',
        {'error': 'invalid_grant', 'error_description': 'Token has been expired or revoked.'},
    )

    client = gmail_app.test_client()
    client.get('/login')
    with client.session_transaction() as sess:
        csrf = sess['_csrf_token']

    caplog.set_level('INFO', logger='studyhub.auth')
    with patch('google.oauth2.credentials.Credentials.refresh', side_effect=exc):
        r_login = client.post('/login', data={
            'csrf_token': csrf,
            'email': 'student@example.test',
            'password': 'SecretPass123!',
        })

    assert r_login.status_code == 200
    assert b"We couldn&#39;t send the verification code. Please try again later." in r_login.data
    assert 'otp_delivery_failed' in caplog.text
    assert 'phase=auth' in caplog.text
    assert 'status=401' in caplog.text
    assert 'exception=RefreshError' in caplog.text
    assert 'reason=invalid_grant' in caplog.text

    with client.session_transaction() as sess:
        assert 'pending_login_email' not in sess
        assert 'otp_login_student@example.test' not in sess
        sess['pending_login_email'] = 'student@example.test'

    caplog.clear()
    with patch('google.oauth2.credentials.Credentials.refresh', side_effect=exc):
        r_api = client.post(
            '/api/send-otp',
            headers={'X-CSRF-Token': csrf},
            json={'email': 'student@example.test', 'purpose': 'login'},
        )

    assert r_api.status_code == 503
    payload = r_api.get_json()
    assert payload['success'] is False
    assert payload['message'] == "We couldn't send the verification code. Please try again later."
    assert 'api_send_otp_delivery' in caplog.text
    assert 'phase=auth' in caplog.text
    assert 'status=401' in caplog.text
    assert 'exception=RefreshError' in caplog.text
    assert 'reason=invalid_grant' in caplog.text
    assert 'offline-refresh-token-789' not in caplog.text
    assert 'oauth-client-secret-456' not in caplog.text
