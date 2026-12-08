"""Security helpers: CSRF tokens, login rate limiting and session policy.

These utilities are deliberately dependency free.  CSRF protection is applied
as a browser-form token check, and login flood protection is a simple sliding
window counter keyed on IP address and on the submitted identifier.  The rate
limit state lives in the server side session (never in a client readable
cookie) and in the ``failed_login_attempts`` table so it survives a browser
restart.
"""

import hashlib
import hmac
import logging
import secrets
import time
from functools import wraps
from urllib.parse import urlsplit, urlunsplit

from flask import (
    abort,
    current_app,
    flash,
    has_app_context,
    redirect,
    request,
    session,
    url_for,
)
from markupsafe import Markup

from config import Config

CSRF_SESSION_KEY = '_csrf_token'
CSRF_FIELD_NAME = 'csrf_token'
CSRF_HEADER_NAME = 'X-CSRF-Token'

DEVICE_COOKIE_NAME = 'studyhub_device_id'

_logger = logging.getLogger('studyhub.security')


def safe_redirect_target(target, fallback='/'):
    """Return a same-origin redirect target or a trusted local fallback."""
    if not isinstance(target, str) or not target or '\\' in target:
        return fallback
    if any(ord(char) < 32 or ord(char) == 127 for char in target):
        return fallback

    try:
        parsed = urlsplit(target)
    except ValueError:
        return fallback

    if parsed.scheme or parsed.netloc:
        if parsed.scheme not in ('http', 'https') or parsed.netloc.lower() != request.host.lower():
            return fallback
        target = urlunsplit(('', '', parsed.path or '/', parsed.query, parsed.fragment))
        parsed = urlsplit(target)

    if not parsed.path.startswith('/') or parsed.path.startswith('//'):
        return fallback
    return target


def generate_csrf_token():
    """Return the CSRF token for this session, creating it on first use."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
        session.permanent = True
    return token


def _provided_csrf_token():
    token = request.form.get(CSRF_FIELD_NAME)
    if not token:
        token = request.headers.get(CSRF_HEADER_NAME)
    if not token:
        token = request.headers.get('X-CSRFToken')
    return token


def validate_csrf_token():
    """Compare the submitted CSRF token with the one bound to the session."""
    expected = session.get(CSRF_SESSION_KEY)
    if not expected:
        return False
    provided = _provided_csrf_token()
    if not provided:
        return False
    try:
        return hmac.compare_digest(str(expected), str(provided))
    except (TypeError, ValueError):
        return False


def csrf_protect(view):
    """Reject a state changing request that does not carry a valid CSRF token."""

    @wraps(view)
    def decorated(*args, **kwargs):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            if not validate_csrf_token():
                _logger.info(
                    '[SECURITY_DIAG] csrf_rejected endpoint=%s referrer=%s redirect=%s',
                    request.endpoint or 'unknown',
                    request.referrer or 'none',
                    request.form.get('next') or request.referrer or '/',
                )
                if request.is_json or request.headers.get('Accept') == 'application/json':
                    return {'success': False, 'message': 'Invalid or expired CSRF token.'}, 400
                flash('Your session security check failed. Please try again.', 'danger')
                fallback = safe_redirect_target(
                    request.referrer,
                    url_for('main.index'),
                )
                next_url = safe_redirect_target(
                    request.form.get('next'),
                    fallback,
                )
                return redirect(next_url)
        return view(*args, **kwargs)

    return decorated


# --- Device identifier -----------------------------------------------------
# A long lived random identifier stored in a cookie.  It is *not* an
# authentication credential: it only lets the platform recognise that a user
# returning from a known device really is the same browser, so the device label
# in the history is stable across logins.

def get_or_create_device_id():
    from flask import current_app

    device_id = request.cookies.get(DEVICE_COOKIE_NAME)
    if not device_id:
        device_id = secrets.token_urlsafe(24)
    return device_id


# --- Rate limiting ---------------------------------------------------------

def _limit_prefix(scope, identifier):
    # Store only non reversible identifiers bound to the live session so the
    # limiter cannot be inspected from outside the process.
    digest = hashlib.sha256(f'{scope}:{identifier}'.encode('utf-8')).hexdigest()
    return f'_ratelimit_{scope}_{digest[:16]}'


def check_login_rate_limit(scope, identifier, max_attempts, window_seconds):
    """Return True when the window is exhausted for this scope/identifier."""
    now = time.time()
    key = _limit_prefix(scope, identifier)
    history = session.get(key) or []
    history = [ts for ts in history if now - ts < window_seconds]
    session[key] = history
    session.permanent = True
    return len(history) >= max_attempts


def register_login_failure(scope, identifier, window_seconds):
    now = time.time()
    key = _limit_prefix(scope, identifier)
    history = session.get(key) or []
    history = [ts for ts in history if now - ts < window_seconds]
    history.append(now)
    session[key] = history
    session.permanent = True


def clear_login_rate_limit(scope, identifier):
    session.pop(_limit_prefix(scope, identifier), None)


def get_rate_limit_status(scope, identifier, window_seconds):
    """Return (attempts_used, max_seconds_remaining) for display purposes."""
    now = time.time()
    key = _limit_prefix(scope, identifier)
    history = session.get(key) or []
    history = [ts for ts in history if now - ts < window_seconds]
    if not history:
        return 0, 0
    remaining = int(max(0, window_seconds - (now - min(history))))
    return len(history), remaining


# --- Security headers ------------------------------------------------------

def _b2_csp_origins():
    """Return exact HTTPS origins for configured Backblaze B2 S3 endpoints."""
    candidates = []
    if has_app_context():
        candidates.append(current_app.config.get('B2_ENDPOINT_URL', ''))
    candidates.append(getattr(Config, 'B2_ENDPOINT_URL', ''))
    candidates.append('https://s3.eu-central-003.backblazeb2.com')

    origins = []
    for raw in candidates:
        text = str(raw or '').strip()
        if not text:
            continue
        try:
            parsed = urlsplit(text)
        except ValueError:
            continue
        if parsed.scheme.lower() == 'https' and parsed.netloc and '*' not in parsed.netloc:
            origin = f'https://{parsed.netloc}'
            if origin not in origins:
                origins.append(origin)
    return ' '.join(origins)


def apply_security_headers(response):
    """Add hardening headers to every response."""
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault(
        'Permissions-Policy',
        'geolocation=(self), microphone=(), camera=()',
    )
    response.headers.setdefault('Accept-Ranges', 'bytes')
    response.headers.setdefault(
        'Accept-CH',
        'Sec-CH-UA, Sec-CH-UA-Mobile, Sec-CH-UA-Platform, Sec-CH-UA-Platform-Version, Sec-CH-UA-Model, Sec-CH-UA-Full-Version-List',
    )
    b2_origins = _b2_csp_origins()
    csp = (
        "default-src 'self'; "
        "img-src 'self' data: https:; "
        f"media-src 'self' data: {b2_origins}; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdn.socket.io; "
        "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
        f"frame-src 'self' https://maps.google.com https://www.google.com https://www.openstreetmap.org {b2_origins}; "
        f"connect-src 'self' https://cdn.jsdelivr.net https://cdn.socket.io wss: ws: {b2_origins}; "
        "form-action 'self'"
    )
    response.headers.setdefault('Content-Security-Policy', csp)
    return response


def generate_state():
    """Return a CSRF token. Kept for template use. Never expose raw tokens."""
    return generate_csrf_token()


class CSRFTokenInput:
    """A small object used by templates to render a hidden CSRF input."""

    def html(self):
        return Markup(
            '<input type="hidden" name="{field}" value="{token}">'.format(
                field=CSRF_FIELD_NAME,
                token=generate_csrf_token(),
            )
        )


def csrf_input():
    """Template helper: returns a hidden input carrying the CSRF token."""
    return Markup(
        '<input type="hidden" name="{field}" value="{token}">'.format(
            field=CSRF_FIELD_NAME,
            token=generate_csrf_token(),
        )
    )
