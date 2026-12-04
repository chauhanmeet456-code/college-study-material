"""Tests for Gmail API HTTPS timeout, retry, and notification resilience.

These tests mock the Gmail API HTTPS transport (``GmailEmailService._build_service``
and ``GmailEmailService._get_credentials``) so no real network access is required.
They verify:

* Transient failures (connection errors, 429/5xx HTTP errors, auth-phase timeouts)
  are retried up to ``MAX_SEND_ATTEMPTS``.
* Ambiguous failures (read timeout during ``users.messages.send``) are NOT retried
  (to avoid duplicate emails).
* Authentication failures (``RefreshError``, HTTP 401) are NOT retried.
* Successful delivery returns ``RESULT_SUCCESS`` on the first attempt.
* Session revocation commits even when notification delivery fails.
* The notification queue persists failed deliveries for later retry.
* Transaction rollback occurs when revocation raises.

Run: python -m pytest tests/tests_smtp_resilience.py -v
"""

import os
import sys
import json
import logging
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, 'tests'))
os.chdir(root)

from config import Config

# Force SQLite so tests are self-contained; .env is untouched.
Config.USE_POSTGRES = False
Config.USE_SQLITE = True

from app import create_app  # noqa: E402
from utils.gmail_service import GmailEmailService  # noqa: E402
from utils.otp import (  # noqa: E402
    OTPManager,
    RESULT_SUCCESS,
    RESULT_FAILURE,
    RESULT_AMBIGUOUS,
    EmailDeliveryResult,
)

from conftest import (  # noqa: E402
    SAVED_SEND_EMAIL,
    SAVED_SEND_OTP_EMAIL,
    SAVED_IS_CONFIGURED,
    SAVED_MAX_SEND_ATTEMPTS,
    SAVED_RETRY_DELAY_SECONDS,
)

from utils.database import (  # noqa: E402
    get_connection,
    immediate_transaction,
)

app = create_app()


def _make_http_error(status, reason='error'):
    resp = SimpleNamespace(status=status, reason=reason)
    content = json.dumps({
        'error': {
            'code': status,
            'message': reason,
            'errors': [{'reason': reason}],
        }
    }).encode('utf-8')
    return HttpError(resp=resp, content=content)


class FakeGmailTransport:
    """Controllable stand-in for Gmail API HTTPS transport.

    ``scenario`` is a 5-tuple:
    ``(connect_fail, refresh_net_fail, auth_fail, send_fail, send_timeout_ambiguous)``.
    """

    scenario = None
    instance_count = 0
    sent_bodies = []

    @classmethod
    def reset(cls):
        cls.scenario = None
        cls.instance_count = 0
        cls.sent_bodies = []

    @classmethod
    def get_credentials(cls, timeout_seconds):
        cls.instance_count += 1
        sc = cls.scenario or (False, False, False, False, False)
        connect_fail, refresh_net_fail, auth_fail, _, _ = sc
        if connect_fail:
            raise TimeoutError('OAuth token endpoint timed out')
        if refresh_net_fail:
            raise ConnectionError('Connection reset during OAuth refresh')
        if auth_fail:
            raise RefreshError('invalid_grant: Token has been expired or revoked.')
        return MagicMock(valid=True, token='fake-access-token')

    @classmethod
    def build_service(cls, credentials, timeout_seconds):
        sc = cls.scenario or (False, False, False, False, False)
        _, _, _, send_fail, send_timeout_ambiguous = sc

        class _ExecuteCall:
            def __init__(self, body):
                self._body = body

            def execute(self, num_retries=0):
                if send_fail:
                    if send_timeout_ambiguous:
                        raise TimeoutError('Read timed out waiting for Gmail API send response')
                    raise _make_http_error(503, 'backendError')
                cls.sent_bodies.append(self._body)
                return {'id': 'msg-12345', 'labelIds': ['SENT']}

        class _MessagesResource:
            def send(self, userId='me', body=None):
                assert userId == 'me'
                return _ExecuteCall(body)

        class _UsersResource:
            def messages(self):
                return _MessagesResource()

        class _Service:
            def users(self):
                return _UsersResource()

        return _Service()


def _get_existing_user_id():
    with app.app_context():
        conn = get_connection()
        row = conn.execute("SELECT id FROM users LIMIT 1").fetchone()
        conn.close()
        return row["id"] if row else None


@pytest.fixture(autouse=True)
def _reset_gmail_and_delay(monkeypatch):
    """Reset FakeGmailTransport, configure test Gmail creds, and zero retry delay."""
    FakeGmailTransport.reset()
    GmailEmailService.clear_cached_credentials()
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'test-gmail-client-id')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'test-gmail-client-secret')
    monkeypatch.setattr(Config, 'GMAIL_REFRESH_TOKEN', 'test-gmail-refresh-token')
    monkeypatch.setattr(Config, 'GMAIL_SENDER_EMAIL', 'sender@example.com')
    with patch.object(OTPManager, 'RETRY_DELAY_SECONDS', 0):
        yield
    FakeGmailTransport.reset()
    GmailEmailService.clear_cached_credentials()


@pytest.fixture(autouse=True)
def _restore_otp_methods():
    """Restore real OTPManager methods before each test in this module."""
    OTPManager.send_email = staticmethod(SAVED_SEND_EMAIL)
    OTPManager.is_configured = staticmethod(SAVED_IS_CONFIGURED)
    OTPManager.send_otp_email = staticmethod(SAVED_SEND_OTP_EMAIL)
    OTPManager.MAX_SEND_ATTEMPTS = SAVED_MAX_SEND_ATTEMPTS
    OTPManager.RETRY_DELAY_SECONDS = SAVED_RETRY_DELAY_SECONDS
    yield


@pytest.fixture(autouse=True)
def _cleanup_test_notifications():
    with app.app_context():
        conn = get_connection()
        conn.execute("DELETE FROM pending_notifications WHERE dedupe_key LIKE 'smtp_%'")
        conn.execute("DELETE FROM pending_notifications WHERE dedupe_key LIKE 'session_terminated:%'")
        conn.commit()
        conn.close()
    yield
    with app.app_context():
        conn = get_connection()
        conn.execute("DELETE FROM pending_notifications WHERE dedupe_key LIKE 'smtp_%'")
        conn.execute("DELETE FROM pending_notifications WHERE dedupe_key LIKE 'session_terminated:%'")
        conn.commit()
        conn.close()


@pytest.fixture
def mock_gmail():
    """Patch GmailEmailService transport methods with FakeGmailTransport."""
    with patch.object(GmailEmailService, '_get_credentials', side_effect=FakeGmailTransport.get_credentials), \
         patch.object(GmailEmailService, '_build_service', side_effect=FakeGmailTransport.build_service):
        yield FakeGmailTransport


# ---------------------------------------------------------------------------
# Tests for OTPManager.send_email / GmailEmailService retry behaviour
# ---------------------------------------------------------------------------


def test_successful_email_delivery_returns_success(mock_gmail):
    """A clean Gmail API exchange must return RESULT_SUCCESS on first attempt."""
    with app.app_context():
        result = OTPManager.send_email(
            'recipient@example.com', 'Subject', '<p>Body</p>',
        )
        assert result.is_success
        assert mock_gmail.instance_count == 1
        assert len(mock_gmail.sent_bodies) == 1
        assert 'raw' in mock_gmail.sent_bodies[0]


def test_timeout_during_connect_retries_and_succeeds():
    """A TimeoutError during auth/connect must be retried and succeed on retry."""
    call_log = []

    def flaky_creds(timeout_seconds):
        call_log.append('auth')
        if len(call_log) <= 1:
            raise TimeoutError('OAuth token request timed out')
        return MagicMock(valid=True, token='token')

    with app.app_context():
        with patch.object(GmailEmailService, '_get_credentials', side_effect=flaky_creds), \
             patch.object(GmailEmailService, '_build_service', side_effect=FakeGmailTransport.build_service):
            result = OTPManager.send_email(
                'user@example.com', 'Test', '<p>Body</p>',
            )

    assert result.is_success
    assert len(call_log) == 2


def test_transient_network_error_during_auth_retries():
    """ConnectionError during token refresh must be retried."""
    call_log = []

    def flaky_creds(timeout_seconds):
        call_log.append('auth')
        if len(call_log) < OTPManager.MAX_SEND_ATTEMPTS:
            raise ConnectionError('Network connection dropped')
        return MagicMock(valid=True, token='token')

    with app.app_context():
        with patch.object(GmailEmailService, '_get_credentials', side_effect=flaky_creds), \
             patch.object(GmailEmailService, '_build_service', side_effect=FakeGmailTransport.build_service):
            result = OTPManager.send_email(
                'user@example.com', 'Test', '<p>Body</p>',
            )

    assert result.is_success
    assert len(call_log) == OTPManager.MAX_SEND_ATTEMPTS


def test_timeout_during_send_is_ambiguous_no_retry(mock_gmail):
    """Read timeout during Gmail API send must NOT retry (ambiguous)."""
    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, True, True)
        result = OTPManager.send_email(
            'user@example.com', 'Test', '<p>Body</p>',
        )
    assert result.is_ambiguous
    assert not result.is_success
    assert not result.is_failure
    assert mock_gmail.instance_count == 1


def test_auth_failure_no_retry(mock_gmail):
    """RefreshError (expired/revoked token) must return FAILURE without retry."""
    with app.app_context():
        FakeGmailTransport.scenario = (False, False, True, False, False)
        result = OTPManager.send_email(
            'user@example.com', 'Test', '<p>Body</p>',
        )
    assert result.is_failure
    assert not result.retryable
    assert mock_gmail.instance_count == 1


def test_all_retries_exhausted_returns_failure(mock_gmail):
    """All retries exhausted on transient failure must return FAILURE."""
    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        result = OTPManager.send_email(
            'user@example.com', 'Test', '<p>Body</p>',
        )
    assert result.is_failure
    assert mock_gmail.instance_count == OTPManager.MAX_SEND_ATTEMPTS


def test_gmail_logs_do_not_include_credentials_otp_or_message_body(mock_gmail, caplog, monkeypatch):
    """Gmail API diagnostics must never expose client secrets, tokens, OTPs, or full emails."""
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_ID', 'secret-client-id-xyz')
    monkeypatch.setattr(Config, 'GOOGLE_CLIENT_SECRET', 'secret-client-secret-xyz')
    monkeypatch.setattr(Config, 'GMAIL_REFRESH_TOKEN', 'secret-refresh-token-xyz')
    with app.app_context(), caplog.at_level(logging.WARNING, logger='studyhub.gmail'):
        FakeGmailTransport.scenario = (True, False, False, False, False)
        OTPManager.send_email(
            'private-recipient@example.com',
            'Your OTP is 998877',
            '<p>Secret OTP body 998877</p>',
        )
    assert 'secret-client-id-xyz' not in caplog.text
    assert 'secret-client-secret-xyz' not in caplog.text
    assert 'secret-refresh-token-xyz' not in caplog.text
    assert '998877' not in caplog.text
    assert 'private-recipient@example.com' not in caplog.text


def test_send_email_catches_any_exception_from_attempt_send():
    """send_email must return RESULT_FAILURE if _attempt_send raises."""
    with app.app_context():
        with patch.object(GmailEmailService, '_attempt_send',
                          side_effect=RuntimeError('unexpected')):
            result = OTPManager.send_email(
                'user@example.com', 'Test', '<p>Body</p>',
            )
        assert result.is_failure


# ---------------------------------------------------------------------------
# Tests for deliver() and notification queue
# ---------------------------------------------------------------------------


def test_email_failure_does_not_crash_notification_delivery(mock_gmail):
    """deliver() must return a confirmed failure (not raise) when Gmail API fails."""
    from utils.notifications import deliver

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        result = deliver('user@example.com', 'Subject', 'Body')
        assert result.is_failure


def test_deliver_success_returns_success(mock_gmail):
    """deliver() must return a success result when Gmail API succeeds."""
    from utils.notifications import deliver

    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, False, False)
        result = deliver('user@example.com', 'Subject', 'Body')
        assert result.is_success


def test_notification_queued_on_delivery_failure(mock_gmail):
    """A failed notification must be persisted in the queue for retry."""
    from utils.notifications import NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        r = NotificationService.send_or_enqueue(
            'queue_test@example.com', 'Subject', 'Body',
            'test', related_id=1, dedupe_key='smtp_queue_test_dedupe',
        )

        conn = get_connection()
        row = conn.execute(
            "SELECT status FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_queue_test_dedupe',),
        ).fetchone()
        conn.close()

        assert row is not None
        assert row["status"] == 'failed'
        assert r == NotificationService.RESULT_QUEUED


def test_notification_not_duplicated(mock_gmail):
    """Sending the same notification twice via dedupe_key must skip the second."""
    from utils.notifications import NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, False, False)
        r1 = NotificationService.send_or_enqueue(
            'dup_test@example.com', 'Subject', 'Body',
            'test', related_id=1, dedupe_key='smtp_dup_test_dedupe',
        )
        r2 = NotificationService.send_or_enqueue(
            'dup_test@example.com', 'Subject', 'Body',
            'test', related_id=1, dedupe_key='smtp_dup_test_dedupe',
        )

        assert r1 == NotificationService.RESULT_SENT
        assert r2 == NotificationService.RESULT_SKIPPED

        conn = get_connection()
        count = conn.execute(
            "SELECT COUNT(*) AS total FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_dup_test_dedupe',),
        ).fetchone()["total"]
        conn.close()
        assert count == 1


def test_ambiguous_delivery_not_queued_for_retry(mock_gmail):
    """An ambiguous send (read timeout during send) must NOT be retried."""
    from utils.notifications import NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, True, True)
        r = NotificationService.send_or_enqueue(
            'ambiguous_test@example.com', 'Subject', 'Body',
            'test', related_id=1, dedupe_key='smtp_ambiguous_test',
        )

        conn = get_connection()
        row = conn.execute(
            "SELECT status FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_ambiguous_test',),
        ).fetchone()
        conn.close()

    assert r == NotificationService.RESULT_AMBIGUOUS
    assert row is not None
    assert row["status"] == 'ambiguous'


def test_failed_delivery_queued_for_retry(mock_gmail):
    """A hard failure (connect timeout) must still be queued for retry."""
    from utils.notifications import NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        r = NotificationService.send_or_enqueue(
            'retry_test@example.com', 'Subject', 'Body',
            'test', related_id=1, dedupe_key='smtp_retry_test',
        )

        conn = get_connection()
        row = conn.execute(
            "SELECT status FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_retry_test',),
        ).fetchone()
        conn.close()

    assert r == NotificationService.RESULT_QUEUED
    assert row is not None
    assert row["status"] == 'failed'


def test_process_pending_does_not_retry_ambiguous(mock_gmail):
    """The notification retry sweep must skip ambiguous notifications."""
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'ambiguous')",
            ('ambiguous@example.com', 'Subject', 'Body', 'test', 1,
             'smtp_no_retry_ambiguous', 0),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (True, False, False, False, False)
        processed, sent = NotificationService.process_pending(limit=10)

    assert sent == 0


def test_process_pending_preserves_ambiguous_without_retry(mock_gmail):
    """When Gmail API outcome is ambiguous, keep it distinct and never retry it."""
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'failed')",
            ('ambiguous_retry@example.com', 'Subject', 'Body', 'test', 1,
             'smtp_ambiguous_retry_test', 0),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (False, False, False, True, True)
        processed, sent = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt, retryable FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_ambiguous_retry_test',),
        ).fetchone()
        conn.close()

    assert processed == 1
    assert sent == 0
    assert row is not None
    assert row["status"] == 'ambiguous'
    assert row["attempt"] == 1
    assert row["retryable"] == 0


def test_retryable_failure_uses_bounded_backoff(mock_gmail):
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, 0, 'pending')",
            ('backoff@example.com', 'Subject', 'Body', 'test', 'smtp_backoff_test'),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (True, False, False, False, False)
        processed, sent = NotificationService.process_pending(limit=10)
        processed_again, sent_again = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt, retryable, next_attempt_at "
            "FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_backoff_test',),
        ).fetchone()
        conn.close()

    assert (processed, sent) == (1, 0)
    assert (processed_again, sent_again) == (0, 0)
    assert row['status'] == 'failed'
    assert row['attempt'] == 1
    assert row['retryable'] == 1
    assert row['next_attempt_at'] is not None


def test_permanent_authentication_failure_stops_retrying(mock_gmail):
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, 0, 'pending')",
            ('auth-failure@example.com', 'Subject', 'Body', 'test', 'smtp_auth_failure_test'),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (False, False, True, False, False)
        first = NotificationService.process_pending(limit=10)
        second = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt, retryable FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_auth_failure_test',),
        ).fetchone()
        conn.close()

    assert first == (1, 0)
    assert second == (0, 0)
    assert row['status'] == 'failed'
    assert row['attempt'] == 1
    assert row['retryable'] == 0


def test_expired_processing_job_becomes_ambiguous_not_retried(mock_gmail):
    from utils.notifications import NotificationService

    with app.app_context():
        stale_claim = datetime.now() - timedelta(
            seconds=Config.NOTIFICATION_PROCESSING_LEASE_SECONDS + 1,
        )
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, dedupe_key, attempt, "
            "status, claimed_at) VALUES (?, ?, ?, ?, ?, 1, 'processing', ?)",
            ('stale@example.com', 'Subject', 'Body', 'test',
             'smtp_stale_processing_test', stale_claim),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = None
        processed, sent = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, retryable, last_error FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_stale_processing_test',),
        ).fetchone()
        conn.close()

    assert (processed, sent) == (0, 0)
    assert row['status'] == 'ambiguous'
    assert row['retryable'] == 0
    assert row['last_error'] == 'processing_lease_expired'
    assert mock_gmail.instance_count == 0


def test_process_pending_retries_pending_status(mock_gmail):
    """'pending' status rows must be picked up and delivered once configured."""
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            ('pending_retry@example.com', 'Subject', 'Body', 'test', 1,
             'smtp_pending_retry_test', 0),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (False, False, False, False, False)
        processed, sent = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_pending_retry_test',),
        ).fetchone()
        conn.close()

    assert processed == 1
    assert sent == 1
    assert row is not None
    assert row["status"] == 'sent'


def test_process_pending_skips_when_mail_unconfigured(mock_gmail):
    """Unconfigured transport leaves pending rows untouched for a future sweep."""
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            ('unconfigured@example.com', 'Subject', 'Body', 'test', 1,
             'smtp_unconfigured_test', 0),
        )
        conn.commit()
        conn.close()

        with patch.object(OTPManager, 'is_configured', return_value=False):
            processed, sent = NotificationService.process_pending(limit=10)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_unconfigured_test',),
        ).fetchone()
        conn.close()

    assert processed == 0
    assert sent == 0
    assert row is not None
    assert row["status"] == 'pending'
    assert row["attempt"] == 0


# ---------------------------------------------------------------------------
# Tests for session revocation resilience
# ---------------------------------------------------------------------------


def test_session_revocation_commits_before_notification():
    """Session revocation must commit even when notification delivery fails."""
    from models.session import UserSession

    with app.app_context():
        user_id = _get_existing_user_id()
        if user_id is None:
            pytest.skip("No users in the database")

        now = datetime.now()
        expires_at = now + timedelta(hours=8)
        conn = get_connection()
        conn.execute(
            "INSERT INTO user_sessions (user_id, session_token_hash, "
            "created_at, last_activity_at, expires_at, status) "
            "VALUES (?, ?, ?, ?, ?, 'active')",
            (user_id, 'smtp_test_hash', now, now, expires_at),
        )
        conn.commit()
        session_row = conn.execute(
            "SELECT id FROM user_sessions WHERE session_token_hash = ?",
            ('smtp_test_hash',),
        ).fetchone()
        conn.close()
        session_id = session_row["id"]

        try:
            try:
                with immediate_transaction() as conn:
                    UserSession.revoke_all_for_user(
                        conn, user_id,
                        'All sessions revoked by administrator (TestAdmin)',
                        when=now,
                        ended_by_admin=True,
                    )
            except Exception:
                pass

            conn = get_connection()
            row = conn.execute(
                "SELECT status FROM user_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            conn.close()

            assert row is not None
            assert row["status"] == 'revoked'
        finally:
            conn = get_connection()
            conn.execute(
                "DELETE FROM user_sessions WHERE session_token_hash = ?",
                ('smtp_test_hash',),
            )
            conn.execute(
                "DELETE FROM pending_notifications WHERE dedupe_key = ?",
                ('session_terminated:%d' % user_id,),
            )
            conn.commit()
            conn.close()


def test_transaction_rollback_when_revocation_fails():
    """If revocation raises an exception inside the transaction, it must roll back."""
    from models.session import UserSession

    with app.app_context():
        user_id = _get_existing_user_id()
        if user_id is None:
            pytest.skip("No users in the database")

        now = datetime.now()
        expires_at = now + timedelta(hours=8)
        conn = get_connection()
        conn.execute(
            "INSERT INTO user_sessions (user_id, session_token_hash, "
            "created_at, last_activity_at, expires_at, status) "
            "VALUES (?, ?, ?, ?, ?, 'active')",
            (user_id, 'rollback_test_hash', now, now, expires_at),
        )
        conn.commit()
        session_row = conn.execute(
            "SELECT id FROM user_sessions WHERE session_token_hash = ?",
            ('rollback_test_hash',),
        ).fetchone()
        conn.close()
        session_id = session_row["id"]

        try:
            with pytest.raises(RuntimeError):
                with immediate_transaction() as conn:
                    UserSession.revoke_all_for_user(
                        conn, user_id, 'test reason',
                        when=now, ended_by_admin=True,
                    )
                    raise RuntimeError('simulated failure')

            conn = get_connection()
            row = conn.execute(
                "SELECT status FROM user_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            conn.close()

            assert row is not None
            assert row["status"] == 'active'
        finally:
            conn = get_connection()
            conn.execute(
                "DELETE FROM user_sessions WHERE session_token_hash = ?",
                ('rollback_test_hash',),
            )
            conn.commit()
            conn.close()


def test_account_deletion_email_still_works(mock_gmail):
    """Account deletion must still send the account_deleted_by_admin email."""
    from utils.notifications import send_template_notification, NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, False, False)
        result = send_template_notification(
            'account_deleted_by_admin',
            'deleted_admin_test@example.com',
            related_id=99999,
            dedupe_key='smtp_account_delete_test',
        )

    assert result == NotificationService.RESULT_SENT


# ---------------------------------------------------------------------------
# Tests for the durable background queue (enqueue + worker)
# ---------------------------------------------------------------------------


def test_enqueue_does_not_call_gmail_api(mock_gmail):
    """enqueue must store 'pending' WITHOUT calling Gmail API."""
    from utils.notifications import NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        result = NotificationService.enqueue(
            'enqueue_test@example.com', 'Subject', 'Body',
            'test_enqueue', related_id=1,
            dedupe_key='smtp_enqueue_no_smtp_test',
        )
        assert result == NotificationService.RESULT_QUEUED

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_enqueue_no_smtp_test',),
        ).fetchone()
        conn.close()

    assert row is not None
    assert row["status"] == 'pending'
    assert row["attempt"] == 0
    assert mock_gmail.instance_count == 0


def test_queue_template_notification_uses_templates(mock_gmail):
    """queue_template_notification must populate subject/body from templates."""
    from utils.notifications import queue_template_notification, NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        result = queue_template_notification(
            'account_deleted_by_admin',
            'queued_admin@example.com',
            related_id=88888,
            dedupe_key='smtp_queued_admin_test',
        )
        assert result == NotificationService.RESULT_QUEUED

        conn = get_connection()
        row = conn.execute(
            "SELECT subject, body, status FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_queued_admin_test',),
        ).fetchone()
        conn.close()

    assert row is not None
    assert row["status"] == 'pending'
    assert len(row["subject"]) > 0
    assert len(row["body"]) > 0


def test_worker_processes_pending_job(mock_gmail):
    """The background worker must process a 'pending' row and mark it 'sent'."""
    from utils.notification_worker import run_worker

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            ('worker_test@example.com', 'Worker Test', 'Body',
             'test_worker', 1, 'smtp_worker_test', 0),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (False, False, False, False, False)
        processed, sent = run_worker(once=True)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_worker_test',),
        ).fetchone()
        conn.close()

    assert processed >= 1
    assert sent >= 1
    assert row is not None
    assert row["status"] == 'sent'


def test_worker_skips_when_mail_unconfigured(mock_gmail):
    """The worker must not process jobs when Gmail API is not configured."""
    from utils.notification_worker import run_worker

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            ('unconfigured_worker@example.com', 'Test', 'Body',
             'test', 1, 'smtp_worker_unconfigured_test', 0),
        )
        conn.commit()
        conn.close()

        with patch.object(OTPManager, 'is_configured', return_value=False):
            processed, sent = run_worker(once=True)

        conn = get_connection()
        row = conn.execute(
            "SELECT status FROM pending_notifications WHERE dedupe_key = ?",
            ('smtp_worker_unconfigured_test',),
        ).fetchone()
        conn.close()

    assert processed == 0
    assert sent == 0
    assert row is not None
    assert row["status"] == 'pending'


def test_worker_preserves_ambiguous_state(mock_gmail):
    """The worker must NOT retry ambiguous deliveries."""
    from utils.notification_worker import run_worker

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'failed')",
            ('worker_ambiguous@example.com', 'Worker Ambiguous', 'Body',
             'test', 1, 'smtp_worker_ambiguous_test', 0),
        )
        conn.commit()
        conn.close()

        FakeGmailTransport.scenario = (False, False, False, True, True)
        run_worker(once=True)

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_worker_ambiguous_test',),
        ).fetchone()
        conn.close()

    assert row is not None
    assert row["status"] == 'ambiguous'
    assert row["attempt"] == 1


# ---------------------------------------------------------------------------
# Tests for login OTP Gmail API reliability
# ---------------------------------------------------------------------------


def test_send_otp_email_confirmed_failure(mock_gmail):
    """A confirmed Gmail API auth failure returns FAILURE, not SUCCESS."""
    with app.app_context():
        FakeGmailTransport.scenario = (False, False, True, False, False)
        result = OTPManager.send_otp_email(
            'otp_failure@example.com', '123456', 'login',
        )

    assert isinstance(result, EmailDeliveryResult)
    assert result.is_failure
    assert not result.is_success
    assert not result.is_ambiguous


def test_send_otp_email_ambiguous(mock_gmail):
    """An ambiguous read timeout during Gmail send returns AMBIGUOUS, not SUCCESS."""
    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, True, True)
        result = OTPManager.send_otp_email(
            'otp_ambiguous@example.com', '123456', 'login',
        )

    assert isinstance(result, EmailDeliveryResult)
    assert result.is_ambiguous
    assert not result.is_success
    assert not result.is_failure


def test_send_otp_email_success(mock_gmail):
    """A successful OTP delivery returns SUCCESS."""
    with app.app_context():
        FakeGmailTransport.scenario = (False, False, False, False, False)
        result = OTPManager.send_otp_email(
            'otp_success@example.com', '123456', 'login',
        )

    assert isinstance(result, EmailDeliveryResult)
    assert result.is_success


def test_send_otp_email_unconfigured(mock_gmail):
    """When Gmail API is not configured, deliver() must return FAILURE."""
    from utils.notifications import deliver

    with app.app_context():
        FakeGmailTransport.scenario = None
        with patch.object(OTPManager, 'is_configured', return_value=False):
            result = deliver('unconfigured@example.com', 'Subject', 'Body')

    assert result.is_failure


def test_account_deletion_enqueue_is_transactional(mock_gmail):
    """queue_template_notification must insert the notification job durably."""
    from utils.notifications import queue_template_notification, NotificationService

    with app.app_context():
        FakeGmailTransport.scenario = (True, False, False, False, False)
        result = queue_template_notification(
            'account_deleted_self',
            'transactional_self_delete@example.com',
            related_id=77777,
            dedupe_key='smtp_transactional_self_delete',
        )

        assert result == NotificationService.RESULT_QUEUED

        conn = get_connection()
        row = conn.execute(
            "SELECT status, purpose, related_id FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_transactional_self_delete',),
        ).fetchone()
        conn.close()

    assert row is not None
    assert row["status"] == 'pending'
    assert row["purpose"] == 'account_deleted_self'
    assert row["related_id"] == 77777


def test_process_pending_is_single_worker_safe(mock_gmail):
    """Concurrent workers atomically claim the job before either sends it."""
    from utils.notifications import NotificationService

    with app.app_context():
        conn = get_connection()
        conn.execute(
            "INSERT INTO pending_notifications "
            "(recipient_email, subject, body, purpose, related_id, "
            "dedupe_key, attempt, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'failed')",
            ('concurrent@example.com', 'Concurrent', 'Body',
             'test', 1, 'smtp_concurrent_test', 0),
        )
        conn.commit()
        conn.close()

        send_started = threading.Event()
        allow_send_to_finish = threading.Event()
        send_count = []

        def blocking_build_service(credentials, timeout_seconds):
            class _Exec:
                def __init__(self, body):
                    self._body = body

                def execute(self, num_retries=0):
                    send_count.append(self._body)
                    send_started.set()
                    assert allow_send_to_finish.wait(5)
                    return {'id': 'msg-concurrent'}

            class _Msgs:
                def send(self, userId='me', body=None):
                    return _Exec(body)

            class _Users:
                def messages(self):
                    return _Msgs()

            class _Svc:
                def users(self):
                    return _Users()

            return _Svc()

        with patch.object(GmailEmailService, '_build_service', side_effect=blocking_build_service):
            first_result = []
            first_worker = threading.Thread(
                target=lambda: first_result.append(
                    NotificationService.process_pending(limit=10)
                )
            )
            first_worker.start()
            assert send_started.wait(5)
            processed2, sent2 = NotificationService.process_pending(limit=10)
            allow_send_to_finish.set()
            first_worker.join(5)
            assert not first_worker.is_alive()

        conn = get_connection()
        row = conn.execute(
            "SELECT status, attempt FROM pending_notifications "
            "WHERE dedupe_key = ?",
            ('smtp_concurrent_test',),
        ).fetchone()
        conn.close()

    assert first_result == [(1, 1)]
    assert (processed2, sent2) == (0, 0)
    assert len(send_count) == 1
    assert row is not None
    assert row["status"] == 'sent'


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
