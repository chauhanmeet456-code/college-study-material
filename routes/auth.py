from datetime import datetime, timedelta

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import logging
import re
import sqlite3
import time
from collections.abc import Mapping
from urllib.parse import parse_qs, urlsplit

import psycopg
import pymysql

from config import Config
from models.session import (
    FailedLoginAttempt,
    LoginHistory,
    UserSession,
    generate_session_token,
    hash_session_token,
)
from models.user import User
from models.oauth_account import OAuthAccount
from utils.auth import get_current_user
from utils.device import get_request_device_info, sanitize_device_hints
from utils.database import immediate_transaction
from utils.google_oauth import google_callback_uri
from utils.otp import OTPManager, EmailDeliveryResult
from utils.security import (
    check_login_rate_limit,
    clear_login_rate_limit,
    csrf_protect,
    register_login_failure,
)

logger = logging.getLogger('studyhub.auth')


def _mask_email(email):
    """Redact an email address for diagnostic logging."""
    if not email:
        return 'unknown'
    parts = email.split('@')
    if len(parts) == 2 and len(parts[0]) > 1:
        return parts[0][0] + '***@' + parts[1]
    return '***'


def _log_auth(event, **kwargs):
    """Emit a sanitized diagnostic log line for authentication events.

    Never logs passwords, OTPs, session tokens, or cookie values.
    Only records the event name, redirect destination, and outcomes.
    """
    safe = {}
    for k, v in kwargs.items():
        v = str(v)
        if k in ('password', 'otp', 'csrf_token', 'session_token'):
            v = '[REDACTED]'
        safe[k] = v
    detail = ' '.join(f'{k}={v}' for k, v in sorted(safe.items()))
    logger.info('[LOGIN_DIAG] %s %s', event, detail)


def _delivery_log_fields(result):
    """Extract sanitized delivery diagnostics without secrets, tokens, or emails."""
    status_code = getattr(result, 'status_code', None)
    return {
        'phase': getattr(result, 'phase', None) or 'none',
        'status': status_code if status_code is not None else 'none',
        'exception': getattr(result, 'exception_type', None) or 'none',
        'reason': getattr(result, 'error_reason', None) or 'none',
    }

auth_bp = Blueprint('auth', __name__)

LOGIN_RATE_SCOPE = 'login'

# Session keys used for the two step login before an authenticated session
# exists.  The plain password is never stored here or anywhere else.
PENDING_LOGIN_EMAIL = 'pending_login_email'
LOGIN_VERIFIED_USER = 'login_verified_user_id'
VERIFIED_LOGIN_METHOD = 'verified_login_method'


def _now():
    return datetime.now()


def _client_ip():
    """Client IP, preferring ProxyFix or socket peer over raw forwarded headers.

    X-Forwarded-For is only honoured when the deployment explicitly enables
    it, because a client can otherwise forge the header to evade rate limiting.
    """
    if 'werkzeug.proxy_fix.orig' in request.environ:
        return request.remote_addr
    if current_app.config.get('TRUST_PROXY_HEADERS') or Config.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get('X-Forwarded-For', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.remote_addr


CLIENT_DEVICE_HINTS_SESSION_KEY = '_device_client_hints'


def _capture_request_device_hints():
    """Validate optional UA-CH JSON sent in a login form and cache it in session."""
    raw = request.form.get('device_hints')
    if not raw:
        return
    clean_hints = sanitize_device_hints(raw)
    if clean_hints:
        session[CLIENT_DEVICE_HINTS_SESSION_KEY] = clean_hints
        session.permanent = True


def _clear_login_state():
    session.pop(PENDING_LOGIN_EMAIL, None)
    session.pop(LOGIN_VERIFIED_USER, None)
    session.pop(VERIFIED_LOGIN_METHOD, None)
    session.pop('login_email', None)
    session.pop('login_password', None)


GOOGLE_OAUTH_FLOW_KEY = 'google_oauth_flow'
GOOGLE_OAUTH_STATE_FLOWS_KEY = 'google_oauth_state_flows'
VALID_GOOGLE_OAUTH_FLOWS = {'login', 'register'}


def _prune_oauth_states(max_kept=1):
    """Drop expired or excess Authlib OAuth state keys to prevent cookie bloat."""
    now = time.time()
    pending = []
    for key in list(session.keys()):
        if not key.startswith('_state_google_'):
            continue
        entry = session.get(key)
        exp = entry.get('exp') if isinstance(entry, Mapping) else None
        if not isinstance(exp, (int, float)) or exp < now:
            session.pop(key, None)
        else:
            pending.append((exp, key))
    if len(pending) > max_kept:
        pending.sort()
        for _, old_key in pending[:len(pending) - max_kept]:
            session.pop(old_key, None)

    state_flows = session.get(GOOGLE_OAUTH_STATE_FLOWS_KEY)
    if isinstance(state_flows, dict):
        cleaned = {}
        valid_items = []
        for state_key, info in state_flows.items():
            if not isinstance(info, Mapping):
                continue
            exp = info.get('exp')
            flow = info.get('flow')
            if (
                isinstance(exp, (int, float))
                and exp >= now
                and flow in VALID_GOOGLE_OAUTH_FLOWS
            ):
                valid_items.append((exp, state_key, {'flow': flow, 'exp': exp}))
        valid_items.sort()
        for _, state_key, info in valid_items[-max_kept:]:
            cleaned[state_key] = info
        if cleaned:
            session[GOOGLE_OAUTH_STATE_FLOWS_KEY] = cleaned
        else:
            session.pop(GOOGLE_OAUTH_STATE_FLOWS_KEY, None)
    elif GOOGLE_OAUTH_STATE_FLOWS_KEY in session:
        session.pop(GOOGLE_OAUTH_STATE_FLOWS_KEY, None)


def _start_google_oauth_flow(flow):
    """Initiate Google OAuth while binding the allowed flow server-side in session."""
    if flow not in VALID_GOOGLE_OAUTH_FLOWS:
        flash('Google sign-in could not be completed. Please try again.', 'danger')
        return redirect(url_for('auth.login'))

    google = current_app.extensions.get('google_oauth_client')
    if not google:
        flash('Google sign-in is not configured. Please use email and password.', 'warning')
        return redirect(url_for('auth.login'))

    callback_uri = google_callback_uri()
    if not callback_uri:
        flash('Google sign-in requires a valid HTTPS public URL.', 'warning')
        return redirect(url_for('auth.login'))

    _prune_oauth_states()
    session[GOOGLE_OAUTH_FLOW_KEY] = flow
    response = google.authorize_redirect(callback_uri)

    location = response.headers.get('Location') if response is not None else None
    if location:
        try:
            state_values = parse_qs(urlsplit(location).query).get('state') or []
            state_token = str(state_values[0]).strip() if state_values else ''
        except ValueError:
            state_token = ''
        if state_token:
            state_flows = session.get(GOOGLE_OAUTH_STATE_FLOWS_KEY)
            if not isinstance(state_flows, dict):
                state_flows = {}
            state_flows[state_token] = {
                'flow': flow,
                'exp': time.time() + 3600,
            }
            session[GOOGLE_OAUTH_STATE_FLOWS_KEY] = state_flows
    return response


def _consume_google_oauth_flow(callback_state):
    """Validate and consume the server-side intended OAuth flow from session state."""
    session_flow = session.pop(GOOGLE_OAUTH_FLOW_KEY, None)
    state_flows = session.pop(GOOGLE_OAUTH_STATE_FLOWS_KEY, None)
    now = time.time()

    state_flow = None
    has_recorded_states = False
    if isinstance(state_flows, dict) and state_flows:
        has_recorded_states = True
        entry = state_flows.get(callback_state) if callback_state else None
        if isinstance(entry, Mapping):
            exp = entry.get('exp')
            candidate = entry.get('flow')
            if (
                isinstance(exp, (int, float))
                and exp >= now
                and candidate in VALID_GOOGLE_OAUTH_FLOWS
            ):
                state_flow = candidate

    if state_flow in VALID_GOOGLE_OAUTH_FLOWS:
        return state_flow

    if has_recorded_states:
        return None

    if session_flow in VALID_GOOGLE_OAUTH_FLOWS:
        return session_flow

    return None


def _google_error_redirect(flow_hint):
    """Return user to the page they started from (/register or /login)."""
    if flow_hint == 'register':
        return redirect(url_for('auth.register'))
    return redirect(url_for('auth.login'))


def _user_facing_oauth_error(oauth_error, query_error, exc_name):
    """Map non-sensitive OAuth error codes to helpful user-facing messages."""
    code = query_error if query_error != 'none' else oauth_error
    if code == 'access_denied':
        return 'Google sign-in was cancelled.', 'info'
    if code == 'mismatching_state' or exc_name == 'MismatchingStateError':
        return 'Your sign-in session expired or did not match. Please try again.', 'warning'
    if code == 'invalid_grant':
        return 'Google authorization expired or was already used. Please try again.', 'warning'
    if code in ('invalid_client', 'unauthorized_client', 'redirect_uri_mismatch'):
        return (
            'Google sign-in is temporarily unavailable due to OAuth configuration. '
            'Please try again later or use email and password.'
        ), 'danger'
    return 'Google sign-in could not be completed. Please try again.', 'danger'


def _safe_oauth_error_code(exc):
    """Return a sanitized, non-secret OAuth/Authlib error identifier if present."""
    raw = getattr(exc, 'error', None)
    if not raw:
        return 'none'
    cleaned = re.sub(r'[^A-Za-z0-9_.-]', '', str(raw))[:64]
    return cleaned or 'none'


def _safe_http_status(exc):
    resp = getattr(exc, 'response', None)
    status = getattr(resp, 'status_code', None)
    return int(status) if isinstance(status, int) else 'none'


@auth_bp.route('/google')
def google_login():
    return _start_google_oauth_flow('login')


@auth_bp.route('/google/login')
def google_login_alias():
    return _start_google_oauth_flow('login')


@auth_bp.route('/google/register')
def google_register():
    return _start_google_oauth_flow('register')


@auth_bp.route('/google/callback')
def google_callback():
    google = current_app.extensions.get('google_oauth_client')
    if not google:
        flash('Google sign-in is not configured. Please use email and password.', 'warning')
        return redirect(url_for('auth.login'))

    oauth_error_param = re.sub(
        r'[^A-Za-z0-9_.-]', '', str(request.args.get('error') or ''),
    )[:64] or 'none'
    callback_state = str(request.args.get('state') or '').strip()

    try:
        token = google.authorize_access_token()
    except Exception as exc:
        flow_hint = _consume_google_oauth_flow(callback_state)
        oauth_err = _safe_oauth_error_code(exc)
        exc_name = type(exc).__name__
        logger.warning(
            'Google OAuth callback failed stage=authorize_access_token '
            'flow=%s exc=%s oauth_error=%s query_error=%s http_status=%s has_state=%s has_code=%s',
            flow_hint or 'unknown',
            exc_name,
            oauth_err,
            oauth_error_param,
            _safe_http_status(exc),
            bool(callback_state),
            bool(request.args.get('code')),
        )
        msg, category = _user_facing_oauth_error(oauth_err, oauth_error_param, exc_name)
        flash(msg, category)
        return _google_error_redirect(flow_hint)

    oauth_flow = _consume_google_oauth_flow(callback_state)
    if oauth_flow not in VALID_GOOGLE_OAUTH_FLOWS:
        logger.warning('Google OAuth callback rejected stage=flow_validation reason=missing_or_mismatched_flow')
        flash('Your sign-in session expired or did not match. Please try again.', 'warning')
        return redirect(url_for('auth.login'))

    if not isinstance(token, Mapping):
        logger.warning('Google OAuth callback failed stage=token_shape flow=%s exc=InvalidToken', oauth_flow)
        flash('Google sign-in could not be completed. Please try again.', 'danger')
        return _google_error_redirect(oauth_flow)

    profile = token.get('userinfo')
    if not profile:
        try:
            profile = google.userinfo()
        except Exception as exc:
            oauth_err = _safe_oauth_error_code(exc)
            logger.warning(
                'Google OAuth callback failed stage=userinfo flow=%s exc=%s oauth_error=%s http_status=%s',
                oauth_flow,
                type(exc).__name__,
                oauth_err,
                _safe_http_status(exc),
            )
            msg, category = _user_facing_oauth_error(oauth_err, 'none', type(exc).__name__)
            flash(msg, category)
            return _google_error_redirect(oauth_flow)

    if not isinstance(profile, Mapping):
        logger.warning('Google OAuth callback failed stage=profile_type flow=%s exc=InvalidProfile', oauth_flow)
        flash('Google did not return a valid account profile.', 'danger')
        return _google_error_redirect(oauth_flow)

    email = str(profile.get('email') or '').strip().lower()
    provider_subject = str(profile.get('sub') or '').strip()
    if (
        profile.get('email_verified') is not True
        or len(email) > 254
        or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email)
        or not provider_subject
        or len(provider_subject) > 255
    ):
        logger.warning(
            'Google OAuth profile rejected stage=profile_validation flow=%s '
            'email_verified=%s has_sub=%s valid_email_len=%s',
            oauth_flow,
            profile.get('email_verified') is True,
            bool(provider_subject) and len(provider_subject) <= 255,
            0 < len(email) <= 254,
        )
        flash('Google must provide a verified email address to sign in.', 'danger')
        return _google_error_redirect(oauth_flow)

    db_stage = 'oauth_get_user'
    try:
        if oauth_flow == 'login':
            user = OAuthAccount.get_user(OAuthAccount.PROVIDER_GOOGLE, provider_subject)
            if not user:
                db_stage = 'oauth_get_user_by_email'
                existing_user = OAuthAccount.get_user_by_email(email)
                if not existing_user:
                    flash('Account not found. Please register first.', 'warning')
                    return redirect(url_for('auth.login'))
                if existing_user.get('deleted_by_user') or not existing_user.get('is_active', 1):
                    flash('This account is unavailable. Please contact StudyHub support.', 'warning')
                    return redirect(url_for('auth.login'))
                db_stage = 'oauth_check_provider_link'
                if OAuthAccount.has_provider_link(existing_user['id'], OAuthAccount.PROVIDER_GOOGLE):
                    flash('This account is unavailable. Please contact StudyHub support.', 'warning')
                    return redirect(url_for('auth.login'))
                user = existing_user

            if not user or user.get('deleted_by_user') or not user.get('is_active', 1):
                flash('This account is unavailable. Please contact StudyHub support.', 'warning')
                return redirect(url_for('auth.login'))
            success_message = 'Login successful!'
        else:
            existing_oauth_user = OAuthAccount.get_user(OAuthAccount.PROVIDER_GOOGLE, provider_subject)
            db_stage = 'oauth_get_user_by_email'
            existing_email_user = OAuthAccount.get_user_by_email(email)
            existing = existing_oauth_user or existing_email_user
            if existing:
                if existing.get('deleted_by_user') or not existing.get('is_active', 1):
                    flash('This account is unavailable. Please contact StudyHub support.', 'warning')
                    return redirect(url_for('auth.login'))
                flash('Account already exists. Please login instead.', 'warning')
                return redirect(url_for('auth.login'))

            display_name = re.sub(
                r'[\x00-\x1f\x7f]', '', str(profile.get('name') or ''),
            ).strip()[:100] or email.split('@', 1)[0][:100]
            db_stage = 'oauth_create_user'
            try:
                user = OAuthAccount.create_google_user(
                    display_name, email, provider_subject,
                )
            except (sqlite3.IntegrityError, psycopg.IntegrityError, pymysql.err.IntegrityError) as dup_exc:
                logger.warning(
                    'Google registration duplicate prevented stage=oauth_create_user exc=%s sqlstate=%s',
                    type(dup_exc).__name__,
                    getattr(dup_exc, 'sqlstate', None) or 'none',
                )
                flash('Account already exists. Please login instead.', 'warning')
                return redirect(url_for('auth.login'))
            try:
                from utils.web_push import notify_admin_user_registered
                notify_admin_user_registered(user['id'], user.get('name') or display_name)
            except Exception:
                pass
            success_message = 'Account created successfully! Welcome to StudyHub.'
    except Exception as exc:
        sqlstate = getattr(exc, 'sqlstate', None) or 'none'
        logger.warning(
            'Google account %s failed stage=%s exc=%s sqlstate=%s',
            oauth_flow,
            db_stage,
            type(exc).__name__,
            sqlstate,
        )
        flash('Google sign-in could not be completed. Please try again.', 'danger')
        return redirect(url_for('auth.login'))

    if not user or user.get('deleted_by_user') or not user.get('is_active', 1):
        flash('This account is unavailable. Please contact StudyHub support.', 'warning')
        return redirect(url_for('auth.login'))

    conflicts = _active_sessions_other_than(user['id'])
    if conflicts:
        session[LOGIN_VERIFIED_USER] = user['id']
        session[VERIFIED_LOGIN_METHOD] = 'google'
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=False,
            conflict=True,
            conflict_sessions=conflicts,
        )

    return _complete_login(user, login_method='google', success_message=success_message)


def _clear_pending_otp(email, purpose):
    """Remove a stored OTP challenge for the given email and purpose."""
    session.pop(f'otp_{purpose}_{email}', None)


def _record_failed_login(user_id, email, category='invalid_credentials'):
    """Persist a failed attempt and an auth event. Never stores a password."""
    device = get_request_device_info(
        request,
        client_hints=session.get(CLIENT_DEVICE_HINTS_SESSION_KEY),
    )
    ip = _client_ip()
    try:
        FailedLoginAttempt.record(
            email=email or '',
            ip_address=ip,
            device_description=device['device_name'],
            user_id=user_id,
            failure_category=category,
        )
    except Exception:
        pass
    if user_id:
        try:
            with immediate_transaction() as conn:
                LoginHistory.create(
                    conn,
                    user_id,
                    LoginHistory.EVENT_LOGIN_FAILED,
                    device_description=device['device_name'],
                    ip_address=ip,
                    login_method='password_otp',
                    result=LoginHistory.RESULT_FAILURE,
                    failure_reason=category,
                )
        except Exception:
            pass


@auth_bp.route('/api/send-otp', methods=['POST'])
@csrf_protect
def send_otp():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, Mapping):
        data = {}
    email = str(data.get('email') or '').strip()
    purpose = str(data.get('purpose') or 'login').strip() or 'login'

    if not email:
        return {'success': False, 'message': 'Email is required'}, 400

    if purpose == 'register' and User.get_by_email(email):
        return {'success': False, 'message': 'Email already registered'}, 400

    if check_login_rate_limit(LOGIN_RATE_SCOPE, email,
                              Config.LOGIN_RATE_LIMIT_ATTEMPTS,
                              Config.LOGIN_RATE_LIMIT_WINDOW):
        return {
            'success': False,
            'message': 'Too many login attempts. Please try again later.',
        }, 429

    allowed, reason = OTPManager.can_resend(email, purpose)
    if not allowed:
        if reason == 'max_resends_reached':
            return {
                'success': False,
                'message': 'You have reached the maximum of 3 resend attempts. Please try again with a new verification process later.',
            }, 429
        if reason and reason.startswith('cooldown'):
            seconds = int(reason.split(':')[1])
            return {
                'success': False,
                'message': 'Please wait %d seconds before requesting another code.' % seconds,
            }, 429

    if not OTPManager.is_configured():
        _log_auth(
            'api_send_otp_delivery',
            purpose=purpose,
            delivery_result='failure',
            phase='config',
            status='none',
            exception='GmailNotConfigured',
        )
        return {
            'success': False,
            'message': "We couldn't send the verification code. Please try again later.",
        }, 503

    otp_key = f'otp_{purpose}_{email}'
    existing_otp_state = session.get(otp_key)
    previous_otp_state = dict(existing_otp_state) if isinstance(existing_otp_state, dict) else None

    otp = OTPManager.generate_otp()
    OTPManager.store_otp(email, otp, purpose, ip_address=_client_ip())

    result = OTPManager.send_otp_email(email, otp, purpose)
    is_success = bool(
        result is not None and getattr(result, 'is_success', False) is True
    )
    is_ambiguous = bool(
        not is_success
        and result is not None
        and getattr(result, 'is_ambiguous', False) is True
    )
    outcome = 'success' if is_success else ('ambiguous' if is_ambiguous else 'failure')
    diag = _delivery_log_fields(result)

    _log_auth(
        'api_send_otp_delivery',
        purpose=purpose,
        delivery_result=outcome,
        accepted_by_api='yes' if is_success else 'no',
        **diag,
    )

    if is_success:
        OTPManager.increment_resend_count(email, purpose)
        remaining = OTPManager.get_resend_remaining(email, purpose)
        return {
            'success': True,
            'message': 'Verification code sent to your email address.',
            'remaining_resends': remaining,
        }
    if is_ambiguous:
        # The API may have accepted the message before the request timed out.
        # Do not increment the resend counter so the user can retry if the
        # code never arrives.
        remaining = OTPManager.get_resend_remaining(email, purpose)
        return {
            'success': False,
            'ambiguous': True,
            'message': (
                'The verification code may have been sent. '
                'Please check your inbox before requesting another code.'
            ),
            'remaining_resends': remaining,
        }, 202
    if previous_otp_state is not None:
        session[otp_key] = previous_otp_state
    else:
        session.pop(otp_key, None)
    return {
        'success': False,
        'message': "We couldn't send the verification code. Please try again later.",
        'remaining_resends': OTPManager.get_resend_remaining(email, purpose),
    }, 503


@auth_bp.route('/api/device-hints', methods=['POST'])
@csrf_protect
def device_hints():
    """Store sanitized UA-CH hints in session for login and Google OAuth flows."""
    data = request.get_json(silent=True)
    clean_hints = sanitize_device_hints(data)
    if clean_hints:
        session[CLIENT_DEVICE_HINTS_SESSION_KEY] = clean_hints
        session.permanent = True
    return {'success': True, 'stored': bool(clean_hints)}, 200


@auth_bp.route('/api/verify-otp', methods=['POST'])
@csrf_protect
def verify_otp():
    data = request.get_json()
    email = data.get('email', '').strip()
    otp = data.get('otp', '').strip()
    purpose = data.get('purpose', 'login')

    if not email or not otp:
        return {'success': False, 'message': 'Email and OTP are required'}, 400

    if OTPManager.verify_otp(email, otp, purpose):
        session[f'otp_verified_{purpose}_{email}'] = True
        session.permanent = True
        return {'success': True, 'message': 'OTP verified successfully'}

    return {'success': False, 'message': 'Invalid OTP'}, 400


@auth_bp.route('/login', methods=['GET', 'POST'])
@csrf_protect
def login():
    existing_session_warning = 'user_id' in session

    if request.method == 'POST':
        _capture_request_device_hints()
        otp = request.form.get('otp', '').strip()

        if otp:
            return _handle_otp_step(otp)

        if request.form.get('replace_session') == '1':
            return _handle_replace_choice()

        if request.form.get('keep_session') == '1':
            return _handle_keep_existing()

        if request.form.get('cancel_login') == '1':
            return _handle_cancel()

        return _handle_credential_step()

    _log_auth('login_page_rendered', method='GET')
    return render_template(
        'auth/login.html',
        current_user=get_current_user(),
        show_otp=False,
        existing_session_warning=existing_session_warning,
    )


def _handle_credential_step():
    """Step 1: validate credentials, then start OTP verification."""
    email = request.form.get('email', '').strip()
    password = request.form.get('password', '')

    if not email or not password:
        _log_auth('credential_step_failed', reason='empty_fields',
                  redirect_to='auth.login')
        flash('Please enter both email and password.', 'danger')
        return redirect(url_for('auth.login'))

    if check_login_rate_limit(LOGIN_RATE_SCOPE, email,
                              Config.LOGIN_RATE_LIMIT_ATTEMPTS,
                              Config.LOGIN_RATE_LIMIT_WINDOW):
        _log_auth('credential_step_failed', reason='rate_limited',
                  redirect_to='auth.login')
        _record_failed_login(None, email, 'rate_limited')
        retry_minutes = max(1, Config.LOGIN_RATE_LIMIT_WINDOW // 60)
        flash(
            'Too many failed login attempts. Please try again in about %d minute(s).'
            % retry_minutes,
            'warning',
        )
        return redirect(url_for('auth.login'))

    user = User.get_by_email(email)

    # A single generic message so the form never reveals whether an address
    # is registered.
    if not user:
        register_login_failure(LOGIN_RATE_SCOPE, email, Config.LOGIN_RATE_LIMIT_WINDOW)
        _record_failed_login(None, email, 'invalid_credentials')
        _log_auth('credential_step_failed', reason='user_not_found',
                  redirect_to='auth.login')
        flash('Invalid email or password.', 'danger')
        return redirect(url_for('auth.login'))

    if not User.verify_password(user, password):
        register_login_failure(LOGIN_RATE_SCOPE, email, Config.LOGIN_RATE_LIMIT_WINDOW)
        _record_failed_login(user['id'], email, 'invalid_credentials')
        _log_auth('credential_step_failed', reason='password_mismatch',
                  redirect_to='auth.login')
        flash('Invalid email or password.', 'danger')
        return redirect(url_for('auth.login'))

    if not user.get('is_active', 1):
        _record_failed_login(user['id'], email, 'account_inactive')
        _log_auth('credential_step_failed', reason='account_inactive',
                  redirect_to='auth.login')
        flash('Your account is deactivated. Please contact support.', 'warning')
        return redirect(url_for('auth.login'))

    _log_auth('credential_step_passed', user_id=user['id'])

    # Credentials are correct but the user is not authenticated yet: the OTP
    # step, and any multi-device confirmation, still have to succeed.

    # Duplicate-submission guard: if a valid OTP challenge is already pending
    # for this email, do not generate a new one (avoids duplicate emails from
    # double-clicks / fast double-submits).
    if OTPManager.is_otp_valid(email, 'login'):
        session[PENDING_LOGIN_EMAIL] = email
        session.permanent = True
        _log_auth('otp_already_pending', email=_mask_email(email))
        flash('A verification code has already been sent. Please check your email.',
            'info')
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=True,
            login_email=email,
            remaining_attempts=_otp_remaining_attempts(email),
        )

    session[PENDING_LOGIN_EMAIL] = email
    session.permanent = True

    if not OTPManager.is_configured():
        _log_auth('otp_delivery_skipped', reason='email_not_configured',
                  redirect_to='auth.login')
        flash("We couldn't send the verification code. Please try again later.", 'danger')
        _clear_login_state()
        _clear_pending_otp(email, 'login')
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=False,
            email_error=True,
        )

    otp_code = OTPManager.generate_otp()
    OTPManager.store_otp(email, otp_code, 'login', ip_address=_client_ip())

    result = OTPManager.send_otp_email(email, otp_code, 'login')
    if result.is_success:
        _log_auth('otp_sent', email=_mask_email(email))
        flash('Verification code sent to your email address. Please verify to complete login.',
            'success')
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=True,
            login_email=email,
            remaining_attempts=Config.OTP_MAX_VERIFICATION_ATTEMPTS,
        )
    if result.is_ambiguous:
        _log_auth('otp_send_ambiguous', email=_mask_email(email))
        # The request timed out while reading the Gmail API response; the
        # email may already have been queued for delivery. Keep the pending
        # OTP state and show the verification screen so the user can enter
        # the code they received.
        flash(
            'We sent the verification code to your email address. '
            'If you do not see it within a few minutes, please check your '
            'spam folder or request another code.',
            'info',
        )
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=True,
            login_email=email,
            remaining_attempts=Config.OTP_MAX_VERIFICATION_ATTEMPTS,
            delivery_ambiguous=True,
        )
    # Definitive delivery failure
    _log_auth(
        'otp_delivery_failed',
        email=_mask_email(email),
        redirect_to='auth.login',
        **_delivery_log_fields(result),
    )
    flash("We couldn't send the verification code. Please try again later.", 'danger')
    _clear_login_state()
    _clear_pending_otp(email, 'login')
    return render_template(
        'auth/login.html',
        current_user=get_current_user(),
        show_otp=False,
        email_error=True,
    )


def _handle_otp_step(otp):
    """Step 2: verify the OTP, then continue to the session decision."""
    email = session.get(PENDING_LOGIN_EMAIL)

    if not email:
        _log_auth('otp_step_failed', reason='no_pending_email',
                  redirect_to='auth.login')
        flash('Session expired. Please login again.', 'warning')
        return redirect(url_for('auth.login'))

    if not OTPManager.verify_otp(email, otp, 'login'):
        remaining = _otp_remaining_attempts(email)
        _log_auth('otp_step_failed', reason='otp_invalid',
                  redirect_to='auth.login (render)')
        flash('Invalid or expired OTP.', 'danger')
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=True,
            login_email=email,
            remaining_attempts=remaining,
        )

    user = User.get_by_email(email)
    if not user or not user.get('is_active', 1):
        _clear_login_state()
        _log_auth('otp_step_failed', reason='account_inactive',
                  redirect_to='auth.login')
        flash('Your account is deactivated. Please contact support.', 'warning')
        return redirect(url_for('auth.login'))

    _log_auth('otp_verified', user_id=user['id'])

    # The account is now proven, but not yet authenticated in a new session.
    session[LOGIN_VERIFIED_USER] = user['id']

    conflicts = _active_sessions_other_than(user['id'])
    if conflicts:
        return render_template(
            'auth/login.html',
            current_user=get_current_user(),
            show_otp=False,
            conflict=True,
            login_email=email,
            conflict_sessions=conflicts,
        )

    return _complete_login(user)


def _handle_keep_existing():
    """Cancel the new login; the existing active session stays untouched."""
    _clear_login_state()
    flash('No new session was created. The existing session is still active.', 'info')
    return redirect(url_for('auth.login'))


def _handle_cancel():
    _clear_login_state()
    flash('Login cancelled.', 'info')
    return redirect(url_for('auth.login'))


def _handle_replace_choice():
    """End the other session and create the new one."""
    user_id = session.get(LOGIN_VERIFIED_USER)

    if not user_id:
        flash('Session expired. Please login again.', 'warning')
        return redirect(url_for('auth.login'))

    user = User.get_by_id(user_id)
    if not user or not user.get('is_active', 1):
        _clear_login_state()
        flash('Session expired. Please login again.', 'warning')
        return redirect(url_for('auth.login'))

    return _complete_login(
        user,
        login_method=session.get(VERIFIED_LOGIN_METHOD, 'password_otp'),
    )


def _complete_login(user, login_method='password_otp', success_message='Login successful!'):
    """Create the authenticated server side session for this device.

    The old session is revoked inside the same transaction that creates the
    new one, so two simultaneous logins cannot both end up active.
    """
    device = get_request_device_info(
        request,
        client_hints=session.get(CLIENT_DEVICE_HINTS_SESSION_KEY),
    )
    ip = _client_ip()
    now = _now()
    expires_at = now + timedelta(minutes=Config.SESSION_LIFETIME_MINUTES)
    device_name = device['device_name']

    token = generate_session_token()
    token_hash = hash_session_token(token)

    try:
        with immediate_transaction() as conn:
            active_rows = UserSession.get_active_for_user(conn, user['id'])

            if len(active_rows) >= max(1, Config.MAX_ACTIVE_SESSIONS_PER_USER):
                keep = active_rows[:max(0, Config.MAX_ACTIVE_SESSIONS_PER_USER - 1)]
                for row in active_rows[len(keep):] if keep else active_rows:
                    UserSession.revoke(
                        conn,
                        row['id'],
                        'Session ended because the account signed in on '
                        'another device',
                        now,
                    )
                    LoginHistory.create(
                        conn,
                        user['id'],
                        LoginHistory.EVENT_SESSION_REPLACED,
                        device_description=device_name,
                        ip_address=ip,
                        login_method=login_method,
                        result=LoginHistory.RESULT_INFO,
                        related_session_id=row['id'],
                    )

            session_row_id = UserSession.create(
                conn,
                user['id'],
                token_hash,
                device_name,
                device['browser_name'],
                device['operating_system'],
                ip,
                expires_at,
            )

            LoginHistory.create(
                conn,
                user['id'],
                LoginHistory.EVENT_LOGIN_SUCCESS,
                device_description=device_name,
                ip_address=ip,
                login_method=login_method,
                result=LoginHistory.RESULT_SUCCESS,
                related_session_id=session_row_id,
            )
    except Exception:
        _log_auth('login_completion_failed', user_id=user['id'],
                  reason='exception', redirect_to='auth.login')
        flash('Something went wrong while signing you in. Please try again.', 'danger')
        _clear_login_state()
        return redirect(url_for('auth.login'))

    # The raw token is held only in this signed, HttpOnly cookie.
    session['user_id'] = user['id']
    session['user_name'] = user['name']
    session['session_id'] = session_row_id
    session['session_token'] = token
    session.permanent = True

    _clear_login_state()
    clear_login_rate_limit(LOGIN_RATE_SCOPE, user['email'])

    try:
        User.update_last_login(user['id'])
    except Exception:
        pass

    try:
        from utils.web_push import notify_admin_user_login
        notify_admin_user_login(
            user['id'],
            user.get('name'),
            session_id=session_row_id,
            login_method=login_method,
            device_name=device_name,
        )
    except Exception:
        pass

    _log_auth('login_success', user_id=user['id'], redirect_to='main.index')
    flash(success_message, 'success')
    return redirect(url_for('main.index'))


@auth_bp.route('/register', methods=['GET', 'POST'])
@csrf_protect
def register():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        if not all([name, email, password, confirm_password]):
            flash('All fields are required.', 'danger')
        elif password != confirm_password:
            flash('Passwords do not match.', 'danger')
        elif len(password) < 6:
            flash('Password must be at least 6 characters.', 'danger')
        else:
            existing = User.get_by_email(email)
            if existing:
                if existing.get('deleted_by_user') == 1:
                    User.permanent_delete(existing['id'])
                else:
                    flash('Email already registered.', 'danger')
                    return redirect(url_for('auth.register'))
            user_id = User.create(name, email, password)
            try:
                from utils.web_push import notify_admin_user_registered
                notify_admin_user_registered(user_id, name)
            except Exception:
                pass
            flash('Registration successful! Please login.', 'success')
            return redirect(url_for('auth.login'))
    return render_template('auth/register.html', current_user=get_current_user())


@auth_bp.route('/logout', methods=['GET', 'POST'])
@csrf_protect
def logout():
    session_token = session.get('session_token')

    if session_token:
        try:
            row = UserSession.get_by_token_hash(hash_session_token(session_token))
            if row and row.get('status') == UserSession.STATUS_ACTIVE:
                now = _now()
                with immediate_transaction() as conn:
                    UserSession.mark_logged_out(conn, row['id'], now)
                    LoginHistory.create(
                        conn,
                        row['user_id'],
                        LoginHistory.EVENT_LOGOUT,
                        device_description=row.get('device_name'),
                        ip_address=_client_ip(),
                        result=LoginHistory.RESULT_INFO,
                        related_session_id=row['id'],
                    )
        except Exception:
            # A failed audit write must never block the logout itself.
            pass

    session.pop('session_token', None)
    session.pop('session_id', None)
    session.pop('user_id', None)
    session.pop('user_name', None)
    _clear_login_state()
    flash('Logged out successfully.', 'success')
    return redirect(url_for('main.index'))


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@csrf_protect
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        user = User.get_by_email(email)

        # The same response either way, so the page cannot be used to
        # enumerate registered addresses.
        if user:
            if OTPManager.is_otp_valid(email, 'forgot'):
                session['forgot_email'] = email
                session.permanent = True
                flash('If that email is registered, an OTP has been sent.', 'info')
            elif OTPManager.is_configured():
                session['forgot_email'] = email
                session.permanent = True
                otp = OTPManager.generate_otp()
                OTPManager.store_otp(email, otp, 'forgot', ip_address=_client_ip())
                result = OTPManager.send_otp_email(email, otp, 'forgot')
                if result.is_success:
                    flash('If that email is registered, an OTP has been sent.', 'info')
                elif result.is_ambiguous:
                    # The email may have been delivered despite the server
                    # disconnect.  Show the same generic message as success so
                    # the user can check their inbox and try to verify.
                    flash(
                        'If that email is registered, an OTP has been sent. '
                        'If you do not receive it shortly, please check your '
                        'spam folder.',
                        'info',
                    )
                else:
                    _log_auth(
                        'otp_delivery_failed',
                        purpose='forgot',
                        redirect_to='auth.reset_password',
                        **_delivery_log_fields(result),
                    )
                    session.pop(f'otp_forgot_{email}', None)
                    flash("We couldn't send the verification code. Please try again later.", 'danger')
            else:
                flash("We couldn't send the verification code. Please try again later.", 'danger')
        else:
            flash('If that email is registered, an OTP has been sent.', 'info')
        return redirect(url_for('auth.reset_password'))

    return render_template('auth/forgot_password.html', current_user=get_current_user())


@auth_bp.route('/reset-password', methods=['GET', 'POST'])
@csrf_protect
def reset_password():
    email = session.get('forgot_email')
    if not email:
        flash('Please request a password reset first.', 'warning')
        return redirect(url_for('auth.forgot_password'))

    if request.method == 'POST':
        _capture_request_device_hints()
        otp = request.form.get('otp', '').strip()
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not all([otp, new_password, confirm_password]):
            flash('All fields are required.', 'danger')
        elif new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
        elif len(new_password) < 6:
            flash('Password must be at least 6 characters.', 'danger')
        else:
            if OTPManager.verify_otp(email, otp, 'forgot'):
                user = User.get_by_email(email)
                if user:
                    User.update_password(user['id'], new_password)
                    session.pop('forgot_email', None)
                    flash('Password reset successful! Please login.', 'success')
                    return redirect(url_for('auth.login'))
                flash('User not found.', 'danger')
            else:
                flash('Invalid or expired OTP.', 'danger')

    return render_template('auth/reset_password.html', current_user=get_current_user(), email=email)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _otp_remaining_attempts(email):
    key = f'otp_login_{email}'
    stored = session.get(key) or {}
    attempts = stored.get('attempts', 0)
    return max(0, Config.OTP_MAX_VERIFICATION_ATTEMPTS - attempts)


def _active_sessions_other_than(user_id, current_session_id=None):
    """Safe-to-display descriptors for the user's active sessions."""
    try:
        rows = UserSession.get_active_sessions_for_user(user_id)
    except Exception:
        return []

    conflicts = []
    now = _now()
    for row in rows:
        if current_session_id is not None and row.get('id') == current_session_id:
            continue
        conflicts.append({
            'id': row['id'],
            'device_name': row.get('device_name') or 'Unknown device',
            'browser_name': row.get('browser_name'),
            'operating_system': row.get('operating_system'),
            'ip_address': row.get('ip_address'),
            'created_at': row.get('created_at'),
            'last_activity_at': row.get('last_activity_at'),
        })
    return conflicts
