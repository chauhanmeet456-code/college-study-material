"""Centralized Gmail API email delivery service over HTTPS (port 443).

Replaces legacy SMTP transport with Google's official Gmail API
(``users.messages.send`` with ``userId="me"``) authenticated via OAuth 2.0
offline refresh tokens and scoped strictly to
``https://www.googleapis.com/auth/gmail.send``.

This module is intentionally decoupled from the user-facing Google Sign-In
OAuth client in ``utils.google_oauth``.
"""

import base64
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
import html as html_lib
import json
import logging
import mimetypes
import os
import re
import socket
import ssl
import threading
import time
import uuid

import certifi
import google_auth_httplib2
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import httplib2

from config import Config

GMAIL_SEND_SCOPE = 'https://www.googleapis.com/auth/gmail.send'
GMAIL_TOKEN_URI = 'https://oauth2.googleapis.com/token'
GMAIL_API_ENDPOINT = 'https://gmail.googleapis.com'

_logger = logging.getLogger('studyhub.gmail')
_HEADER_CR_LF_RE = re.compile(r'[\r\n]')
_HTML_TAG_RE = re.compile(r'<[^>]+>')


class EmailDeliveryResult:
    """Three-state result for Gmail API delivery attempts.

    * ``SUCCESS`` – Google's Gmail API accepted the message and returned a
      message ID. Note: API acceptance confirms handoff to Gmail's outbound
      queue, not guaranteed placement in the recipient's primary inbox.
    * ``FAILURE`` – Request did not succeed (invalid credentials, quota limit,
      network connect failure, or bad payload).
    * ``AMBIGUOUS`` – Transport read timed out after sending the ``send``
      request payload; Gmail may have queued the email, so callers should not
      auto-retry and risk duplicates.
    """

    SUCCESS = 'success'
    FAILURE = 'failure'
    AMBIGUOUS = 'ambiguous'

    def __init__(
        self,
        status,
        retryable=False,
        phase=None,
        exception_type=None,
        status_code=None,
        message_id=None,
        error_reason=None,
    ):
        self.status = status
        self.retryable = retryable
        self.phase = phase
        self.exception_type = exception_type
        self.status_code = status_code
        self.message_id = message_id
        self.error_reason = error_reason

    @property
    def accepted_by_api(self):
        return self.status == EmailDeliveryResult.SUCCESS

    @property
    def is_success(self):
        return self.status == EmailDeliveryResult.SUCCESS

    @property
    def is_failure(self):
        return self.status == EmailDeliveryResult.FAILURE

    @property
    def is_ambiguous(self):
        return self.status == EmailDeliveryResult.AMBIGUOUS

    def __bool__(self):
        return self.status == EmailDeliveryResult.SUCCESS

    def __eq__(self, other):
        if isinstance(other, bool):
            return (other is True) == self.is_success
        if isinstance(other, EmailDeliveryResult):
            return self.status == other.status
        return False

    def __repr__(self):
        return f'EmailDeliveryResult({self.status})'


RESULT_SUCCESS = EmailDeliveryResult(EmailDeliveryResult.SUCCESS)
RESULT_FAILURE = EmailDeliveryResult(EmailDeliveryResult.FAILURE)
RESULT_AMBIGUOUS = EmailDeliveryResult(EmailDeliveryResult.AMBIGUOUS)


def _html_to_plain_text(html_content):
    """Derive a clean plain-text fallback from an HTML body."""
    if not html_content:
        return ''
    text = re.sub(r'(?i)<\s*(br|/?p|/?div|/?tr|/?h[1-6]|/?li)\b[^>]*>', '\n', html_content)
    text = _HTML_TAG_RE.sub(' ', text)
    text = html_lib.unescape(text)
    lines = [' '.join(line.split()) for line in text.splitlines()]
    return '\n'.join(line for line in lines if line)


def _normalize_recipients(recipients):
    """Normalize a string or sequence of email addresses into a validated list."""
    if not recipients:
        return []
    if isinstance(recipients, str):
        items = [part.strip() for part in recipients.split(',') if part.strip()]
    else:
        items = [str(part).strip() for part in recipients if str(part).strip()]
    cleaned = []
    for addr in items:
        if _HEADER_CR_LF_RE.search(addr):
            raise ValueError('Invalid newline character in recipient header.')
        cleaned.append(addr)
    return cleaned


def _clean_header_value(value, field_name):
    text = '' if value is None else str(value).strip()
    if _HEADER_CR_LF_RE.search(text):
        raise ValueError(f'Invalid newline character in {field_name} header.')
    return text


_EMAIL_RE = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
_OAUTH_TOKEN_RE = re.compile(r'(?:ya29\.[A-Za-z0-9._-]+|1//[A-Za-z0-9._-]+)')
_BEARER_RE = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+')
_KV_SECRET_RE = re.compile(
    r'(?i)\b(access_token|refresh_token|client_secret|token|secret|password|otp|passcode)\s*([=:])\s*([^\s,;\'"&}]+)'
)
_OTP_PHRASE_RE = re.compile(
    r'(?i)\b(otp|verification\s+code|passcode)\s*(?:is|:|=)?\s*\d{4,8}\b'
)
_QUERY_SECRET_RE = re.compile(
    r'(?i)([?&](?:access_token|refresh_token|client_secret|token|secret|otp|key)=)([^&\s]+)'
)


def _sanitize_log_text(value, max_len=240):
    """Redact sensitive values and normalize whitespace for safe single-line logging."""
    if not value:
        return ''
    text = ' '.join(str(value).split())
    text = _QUERY_SECRET_RE.sub(r'\1[redacted]', text)
    text = _BEARER_RE.sub('Bearer [redacted]', text)
    text = _OAUTH_TOKEN_RE.sub('[redacted-token]', text)
    text = _KV_SECRET_RE.sub(r'\1\2[redacted]', text)
    text = _OTP_PHRASE_RE.sub(r'\1 [redacted]', text)
    text = _EMAIL_RE.sub('[redacted-email]', text)
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + '...'
    return text


def _extract_http_error_details(exc):
    """Return (status_code, error_reason, error_message) safely without leaking payload secrets."""
    status = None
    reason = ''
    message = ''
    resp = getattr(exc, 'resp', None)
    if resp is not None:
        try:
            status = int(getattr(resp, 'status', 0)) or None
        except (TypeError, ValueError):
            status = None

    content = getattr(exc, 'content', None)
    if content:
        try:
            raw_text = (
                content.decode('utf-8', errors='ignore')
                if isinstance(content, (bytes, bytearray))
                else str(content)
            )
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                err = parsed.get('error')
                if isinstance(err, dict):
                    errors = err.get('errors')
                    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                        reason = str(errors[0].get('reason') or '')
                        message = str(err.get('message') or errors[0].get('message') or '')
                    else:
                        message = str(err.get('message') or '')
                    if not reason:
                        reason = str(err.get('status') or '')
                elif isinstance(err, str):
                    reason = err
                    message = str(parsed.get('error_description') or '')
        except Exception:
            reason = ''
            message = ''
    return status, _sanitize_log_text(reason, max_len=80), _sanitize_log_text(message, max_len=240)


def _extract_refresh_error_details(exc):
    """Return sanitized (error_reason, error_message) from a Google RefreshError."""
    reason = ''
    message = ''
    args = getattr(exc, 'args', ()) or ()
    if len(args) >= 2 and isinstance(args[1], dict):
        reason = str(args[1].get('error') or '')
        message = str(args[1].get('error_description') or args[1].get('error') or '')
    if not reason and not message:
        raw = str(exc or '')
        if ':' in raw:
            head, tail = raw.split(':', 1)
            head_clean = head.strip()
            if head_clean and ' ' not in head_clean:
                reason = head_clean
                message = tail.strip()
            else:
                message = raw
        else:
            message = raw
    return _sanitize_log_text(reason, max_len=80), _sanitize_log_text(message, max_len=240)


class GmailEmailService:
    """Centralized HTTPS Gmail API delivery service."""

    MAX_SEND_ATTEMPTS = 3
    RETRY_DELAY_SECONDS = 2

    _cred_lock = threading.Lock()
    _cached_cred_key = None
    _cached_credentials = None

    @staticmethod
    def mask_email(email):
        """Mask an email address or list of addresses for safe logging."""
        if not email:
            return '(unknown)'
        if isinstance(email, (list, tuple, set)):
            masked_list = [GmailEmailService.mask_email(item) for item in email]
            return ', '.join(masked_list) if masked_list else '(unknown)'
        text = str(email).strip()
        if '@' not in text:
            return (text[:1] + '***') if text else '(unknown)'
        local, _, domain = text.partition('@')
        masked = (local[:1] + '***') if local else '***'
        return f'{masked}@{domain}'

    @staticmethod
    def _config_values():
        client_id = str(getattr(Config, 'GMAIL_CLIENT_ID', '') or '').strip()
        client_secret = str(getattr(Config, 'GMAIL_CLIENT_SECRET', '') or '').strip()
        refresh_token = str(getattr(Config, 'GMAIL_REFRESH_TOKEN', '') or '').strip()
        sender_email = str(getattr(Config, 'GMAIL_SENDER_EMAIL', '') or '').strip()
        return client_id, client_secret, refresh_token, sender_email

    @staticmethod
    def is_configured():
        """Return True when all required Gmail API OAuth 2.0 credentials are set."""
        return all(GmailEmailService._config_values())

    @staticmethod
    def clear_cached_credentials():
        """Discard any cached in-memory OAuth credentials."""
        with GmailEmailService._cred_lock:
            GmailEmailService._cached_cred_key = None
            GmailEmailService._cached_credentials = None

    @staticmethod
    def _build_http(timeout_seconds):
        return httplib2.Http(
            timeout=timeout_seconds,
            ca_certs=certifi.where(),
        )

    @staticmethod
    def _get_credentials(timeout_seconds):
        """Return valid OAuth 2.0 credentials, refreshing via HTTPS if needed."""
        client_id, client_secret, refresh_token, _ = GmailEmailService._config_values()
        cred_key = (client_id, client_secret, refresh_token)

        with GmailEmailService._cred_lock:
            creds = (
                GmailEmailService._cached_credentials
                if GmailEmailService._cached_cred_key == cred_key
                else None
            )
            if creds is None:
                creds = Credentials(
                    token=None,
                    refresh_token=refresh_token,
                    token_uri=GMAIL_TOKEN_URI,
                    client_id=client_id,
                    client_secret=client_secret,
                    scopes=[GMAIL_SEND_SCOPE],
                )
                GmailEmailService._cached_cred_key = cred_key
                GmailEmailService._cached_credentials = creds

            if not creds.valid or not creds.token:
                http = GmailEmailService._build_http(timeout_seconds)
                auth_request = google_auth_httplib2.Request(http)
                try:
                    creds.refresh(auth_request)
                except RefreshError:
                    GmailEmailService._cached_cred_key = None
                    GmailEmailService._cached_credentials = None
                    raise
            return creds

    @staticmethod
    def _build_service(credentials, timeout_seconds):
        """Construct a thread-local Gmail API v1 service over HTTPS."""
        http = GmailEmailService._build_http(timeout_seconds)
        authorized_http = google_auth_httplib2.AuthorizedHttp(credentials, http=http)
        return build('gmail', 'v1', http=authorized_http, cache_discovery=False)

    @staticmethod
    def build_mime_message(
        sender_email,
        to_email,
        subject,
        body='',
        text_body=None,
        attachments=None,
        cc=None,
        bcc=None,
    ):
        """Construct a MIME email and encode it as Base64 URL-safe text."""
        clean_sender = _clean_header_value(sender_email, 'From')
        if not clean_sender:
            raise ValueError('Sender email address is required.')

        to_list = _normalize_recipients(to_email)
        if not to_list:
            raise ValueError('At least one recipient email address is required.')

        clean_subject = _clean_header_value(subject, 'Subject')
        cc_list = _normalize_recipients(cc)
        bcc_list = _normalize_recipients(bcc)

        html_content = body or ''
        looks_like_html = bool(
            html_content and re.search(r'<[a-zA-Z][^>]*>', html_content)
        )
        plain_content = text_body if text_body is not None else (
            _html_to_plain_text(html_content) if looks_like_html else html_content
        )

        if looks_like_html:
            body_part = MIMEMultipart('alternative')
            body_part.attach(MIMEText(plain_content, 'plain', 'utf-8'))
            body_part.attach(MIMEText(html_content, 'html', 'utf-8'))
        else:
            body_part = MIMEText(plain_content, 'plain', 'utf-8')

        if attachments:
            root = MIMEMultipart('mixed')
            root.attach(body_part)
            for item in attachments:
                GmailEmailService._attach_item(root, item)
            msg = root
        elif looks_like_html:
            msg = body_part
        else:
            msg = body_part

        msg['From'] = clean_sender
        msg['To'] = ', '.join(to_list)
        if cc_list:
            msg['Cc'] = ', '.join(cc_list)
        if bcc_list:
            msg['Bcc'] = ', '.join(bcc_list)
        msg['Subject'] = clean_subject
        msg['Date'] = formatdate(localtime=True)
        sender_domain = clean_sender.rsplit('@', 1)[1] if '@' in clean_sender else None
        msg['Message-ID'] = make_msgid(domain=sender_domain)
        msg['X-Entity-Ref-ID'] = uuid.uuid4().hex

        raw_bytes = base64.urlsafe_b64encode(msg.as_bytes())
        return msg, raw_bytes.decode('ascii')

    @staticmethod
    def _attach_item(container, item):
        if isinstance(item, str):
            filename = os.path.basename(item)
            with open(item, 'rb') as fp:
                payload = fp.read()
            mime_type, _ = mimetypes.guess_type(filename)
        elif isinstance(item, dict):
            filename = str(item.get('filename') or 'attachment.bin')
            payload = item.get('content', b'')
            mime_type = item.get('mime_type')
        elif isinstance(item, (tuple, list)):
            filename = str(item[0])
            payload = item[1]
            mime_type = item[2] if len(item) > 2 else None
        else:
            raise ValueError('Unsupported attachment specification.')

        if isinstance(payload, str):
            payload = payload.encode('utf-8')
        if not mime_type:
            mime_type, _ = mimetypes.guess_type(filename)
        if not mime_type or '/' not in mime_type:
            mime_type = 'application/octet-stream'

        maintype, subtype = mime_type.split('/', 1)
        part = MIMEBase(maintype, subtype)
        part.set_payload(payload)
        encoders.encode_base64(part)
        clean_name = _clean_header_value(filename, 'Attachment')
        part.add_header('Content-Disposition', 'attachment', filename=clean_name)
        container.attach(part)

    @staticmethod
    def _failure_result(
        start,
        phase,
        exc,
        retryable,
        status_code=None,
        error_reason=None,
        error_message=None,
    ):
        clean_reason = _sanitize_log_text(error_reason, max_len=80) or None
        clean_message = _sanitize_log_text(error_message, max_len=240) or None
        elapsed = time.monotonic() - start
        if clean_reason or clean_message:
            _logger.warning(
                'Gmail API phase=%s outcome=failure status=%s elapsed=%.3fs exception=%s retry=%s reason=%s message=%s',
                phase,
                status_code if status_code is not None else 'none',
                elapsed,
                type(exc).__name__,
                'yes' if retryable else 'no',
                clean_reason or 'none',
                clean_message or 'none',
            )
        else:
            _logger.warning(
                'Gmail API phase=%s outcome=failure status=%s elapsed=%.3fs exception=%s retry=%s',
                phase,
                status_code if status_code is not None else 'none',
                elapsed,
                type(exc).__name__,
                'yes' if retryable else 'no',
            )
        return (
            EmailDeliveryResult(
                EmailDeliveryResult.FAILURE,
                retryable=retryable,
                phase=phase,
                exception_type=type(exc).__name__,
                status_code=status_code,
                error_reason=clean_reason,
            ),
            retryable,
            phase,
        )

    @staticmethod
    def _ambiguous_result(start, phase, exc):
        elapsed = time.monotonic() - start
        _logger.warning(
            'Gmail API phase=%s outcome=ambiguous elapsed=%.3fs exception=%s retry=no',
            phase,
            elapsed,
            type(exc).__name__,
        )
        return (
            EmailDeliveryResult(
                EmailDeliveryResult.AMBIGUOUS,
                phase=phase,
                exception_type=type(exc).__name__,
            ),
            False,
            phase,
        )

    @staticmethod
    def _attempt_send(
        to_email,
        subject,
        body,
        text_body=None,
        attachments=None,
        cc=None,
        bcc=None,
    ):
        """Execute a single Gmail API HTTPS send attempt.

        Returns ``(EmailDeliveryResult, can_retry, phase)``.
        """
        start = time.monotonic()
        phase = 'config'

        if not GmailEmailService.is_configured():
            return (
                EmailDeliveryResult(
                    EmailDeliveryResult.FAILURE,
                    retryable=False,
                    phase='config',
                    exception_type='GmailNotConfigured',
                ),
                False,
                'config',
            )

        _, _, _, sender_email = GmailEmailService._config_values()
        timeout_seconds = max(
            1, min(int(getattr(Config, 'GMAIL_API_TIMEOUT', 15)), 60)
        )

        try:
            _, raw_encoded = GmailEmailService.build_mime_message(
                sender_email=sender_email,
                to_email=to_email,
                subject=subject,
                body=body,
                text_body=text_body,
                attachments=attachments,
                cc=cc,
                bcc=bcc,
            )
        except Exception as exc:
            return GmailEmailService._failure_result(
                start, 'mime', exc, retryable=False,
            )

        try:
            phase = 'auth'
            credentials = GmailEmailService._get_credentials(timeout_seconds)
            service = GmailEmailService._build_service(credentials, timeout_seconds)

            phase = 'send'
            response = (
                service.users()
                .messages()
                .send(userId='me', body={'raw': raw_encoded})
                .execute(num_retries=0)
            )
            if not isinstance(response, dict) or not response.get('id'):
                raise RuntimeError('Gmail API returned an unexpected response without message id.')

            msg_id = _sanitize_log_text(str(response.get('id')), max_len=64)
            _logger.info(
                'Gmail API phase=%s outcome=success accepted_by_api=yes status=200 message_id=%s elapsed=%.3fs endpoint=%s recipient=%s',
                phase,
                msg_id or 'none',
                time.monotonic() - start,
                GMAIL_API_ENDPOINT,
                GmailEmailService.mask_email(to_email),
            )
            return (
                EmailDeliveryResult(
                    EmailDeliveryResult.SUCCESS,
                    phase=phase,
                    status_code=200,
                    message_id=msg_id or None,
                ),
                False,
                phase,
            )

        except RefreshError as exc:
            reason, message = _extract_refresh_error_details(exc)
            return GmailEmailService._failure_result(
                start, 'auth', exc, retryable=False, status_code=401,
                error_reason=reason, error_message=message,
            )
        except HttpError as exc:
            status_code, reason, message = _extract_http_error_details(exc)
            reason_lower = reason.lower()
            if status_code == 401 or (
                status_code == 403
                and reason_lower in {
                    'insufficientpermissions',
                    'access_token_scope_insufficient',
                    'forbidden',
                    'autherror',
                }
            ):
                GmailEmailService.clear_cached_credentials()
                return GmailEmailService._failure_result(
                    start, 'auth', exc, retryable=False, status_code=status_code,
                    error_reason=reason, error_message=message,
                )
            if status_code == 429 or (
                status_code == 403
                and reason_lower in {'ratelimitexceeded', 'userratelimitexceeded'}
            ):
                return GmailEmailService._failure_result(
                    start, 'quota', exc, retryable=True, status_code=status_code,
                    error_reason=reason, error_message=message,
                )
            if status_code == 403 and 'dailylimitexceeded' in reason_lower:
                return GmailEmailService._failure_result(
                    start, 'quota', exc, retryable=False, status_code=status_code,
                    error_reason=reason, error_message=message,
                )
            if status_code in (500, 502, 503, 504):
                return GmailEmailService._failure_result(
                    start, 'send', exc, retryable=True, status_code=status_code,
                    error_reason=reason, error_message=message,
                )
            return GmailEmailService._failure_result(
                start, phase, exc, retryable=False, status_code=status_code,
                error_reason=reason, error_message=message,
            )
        except (TimeoutError, socket.timeout) as exc:
            if phase == 'send':
                return GmailEmailService._ambiguous_result(start, phase, exc)
            return GmailEmailService._failure_result(start, phase, exc, retryable=True)
        except (
            httplib2.ServerNotFoundError,
            ConnectionError,
            ssl.SSLError,
            httplib2.HttpLib2Error,
            OSError,
        ) as exc:
            return GmailEmailService._failure_result(start, phase, exc, retryable=True)
        except Exception as exc:
            return GmailEmailService._failure_result(start, phase, exc, retryable=False)

    @staticmethod
    def send_email(
        to_email,
        subject,
        body,
        text_body=None,
        attachments=None,
        cc=None,
        bcc=None,
        max_attempts=None,
        retry_delay=None,
    ):
        """Send an email through Gmail API HTTPS (port 443) with bounded retries."""
        attempts = (
            GmailEmailService.MAX_SEND_ATTEMPTS
            if max_attempts is None
            else max(1, int(max_attempts))
        )
        delay = (
            GmailEmailService.RETRY_DELAY_SECONDS
            if retry_delay is None
            else max(0, retry_delay)
        )

        for attempt in range(1, attempts + 1):
            try:
                result, can_retry, phase = GmailEmailService._attempt_send(
                    to_email,
                    subject,
                    body,
                    text_body=text_body,
                    attachments=attachments,
                    cc=cc,
                    bcc=bcc,
                )
            except Exception as exc:
                _logger.warning(
                    'Gmail API phase=unknown outcome=failure exception=%s retry=no',
                    type(exc).__name__,
                )
                return EmailDeliveryResult(
                    EmailDeliveryResult.FAILURE,
                    exception_type=type(exc).__name__,
                )

            if result.is_success or not can_retry or attempt >= attempts:
                return result

            _logger.warning(
                'Gmail API retry attempt=%d/%d phase=%s exception=%s delay=%ss recipient=%s',
                attempt,
                attempts,
                phase,
                result.exception_type or 'unknown',
                delay,
                GmailEmailService.mask_email(to_email),
            )
            if delay > 0:
                time.sleep(delay)

        return RESULT_FAILURE
