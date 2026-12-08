import logging
import hashlib
import ipaddress
import json
import os
import threading
import time
import uuid
import re
from datetime import datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit, urlunsplit

_session_logger = logging.getLogger('studyhub.session')
_app_logger = logging.getLogger('studyhub.app')

from flask import (
    Flask,
    current_app,
    before_render_template,
    flash,
    g,
    has_request_context,
    redirect,
    request,
    session,
    template_rendered,
    url_for,
)
from markupsafe import Markup
import psycopg
import pymysql
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config
from models.session import UserSession, hash_session_token
from routes.main import main_bp, resolve_local_upload_path
from routes.auth import auth_bp
from routes.user import user_bp
from routes.admin import admin_bp
from utils.database import (
    DatabaseConnectionError,
    ensure_schema_extensions,
    immediate_transaction,
    is_database_connection_error,
    is_database_unavailable_error,
)
from utils.security import (
    apply_security_headers,
    csrf_input,
    generate_csrf_token,
)
from utils.cookie_consent import get_cookie_preferences
from utils.realtime import init_socketio
from utils.google_oauth import google_oauth_enabled, init_google_oauth
from utils.cache import cache_clear, configure_cache
from utils.seo import build_seo_context, clean_meta_description
import utils.storage
from utils.storage import B2StorageError, b2_key, is_b2_path

_LEGACY_B2_PROFILE_CACHE = {}
_LEGACY_B2_PROFILE_CACHE_LOCK = threading.Lock()
_LEGACY_B2_PROFILE_CACHE_TTL = 60.0
_LEGACY_B2_PROFILE_CACHE_MAX = 512

# Endpoints that must not trigger a session validity check, because running it
# would be circular (login, logout, OTP exchange, admin auth) or pointless
# (static assets, public index page).
SKIP_SESSION_CHECK_ENDPOINTS = {
    'static',
    'auth.login',
    'auth.register',
    'auth.logout',
    'auth.google_login',
    'auth.google_register',
    'auth.google_callback',
    'auth.send_otp',
    'auth.verify_otp',
    'auth.device_hints',
    'auth.forgot_password',
    'auth.reset_password',
    'admin.admin_login',
    'admin.admin_logout',
    'admin.admin_forgot_password',
    'admin.admin_reset_password',
    'user.confirm_delete_account',
    'user.login_history',
    'user.revoke_session',
    'user.revoke_all_sessions',
    'user.session_status',
    'main.index',
    'main.health_check',
    'main.favicon',
    'main.privacy_policy',
    'main.terms_of_service',
    'main.cookie_policy',
    'main.raw_material_file',
    'main.serve_uploaded_file',
    'main.save_cookie_consent',
    'main.robots_txt',
    'main.sitemap_xml',
    'main.service_worker',
}

ACTIVITY_TOUCH_INTERVAL_SECONDS = 60


def create_app():
    if Config.IS_RENDER and not Config.SECRET_KEY:
        raise RuntimeError(
            'SECRET_KEY must be configured in the Render environment.'
        )
    if Config.DATABASE_CONFIG_ERROR:
        raise RuntimeError(
            'Database configuration error: {}'.format(
                Config.DATABASE_CONFIG_ERROR
            )
        )
    app = Flask(__name__)
    app.config.from_object(Config)
    if not app.config.get('SECRET_KEY'):
        app.config['SECRET_KEY'] = 'dev-secret-key'

    # Hardened session cookies. HttpOnly blocks script access, SameSite=Lax is
    # the baseline CSRF defence, and Secure is enabled for HTTPS deployments.
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(
        minutes=Config.SESSION_LIFETIME_MINUTES
    )
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_SECURE'] = Config.SESSION_COOKIE_SECURE
    app.config['REMEMBER_COOKIE_HTTPONLY'] = True
    app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'
    app.config['REMEMBER_COOKIE_SECURE'] = Config.SESSION_COOKIE_SECURE
    app.config['FORCE_HTTPS'] = Config.FORCE_HTTPS
    app.config['PREFERRED_URL_SCHEME'] = Config.PREFERRED_URL_SCHEME
    configure_cache(
        max_items=app.config.get('CACHE_MAX_ITEMS', 512),
        default_ttl=app.config.get('CACHE_DEFAULT_TTL', 60),
    )
    cache_clear()
    init_google_oauth(app)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(user_bp)
    app.register_blueprint(admin_bp)
    init_socketio(app)

    # Apply additive schema updates. Connectivity and missing-schema failures
    # are logged without preventing startup; unexpected errors remain visible.
    schema_extensions_ready = ensure_schema_extensions()
    if Config.RUN_SCHEMA_EXTENSIONS and not schema_extensions_ready:
        _app_logger.error(
            "One or more database schema extensions could not be initialized."
        )

    @app.context_processor
    def inject_template_helpers():
        return {
            "now": _now_helper,
            "csrf_input": csrf_input,
            "csrf_token": generate_csrf_token,
            "app_name": Config.APP_NAME,
            "cookie_preferences": get_cookie_preferences(
                request.cookies.get('studyhub_cookie_consent')
            ),
            "seo": build_seo_context(),
            "google_oauth_enabled": google_oauth_enabled(),
            "static_asset_url": _static_asset_url,
            "profile_image_url": _profile_image_url,
        }

    @app.context_processor
    def inject_settings():
        if getattr(g, 'database_unavailable', False):
            return {"settings": {}}
        try:
            from models.settings import Settings
            return {"settings": Settings.get_all()}
        except Exception as exc:
            if not is_database_unavailable_error(exc):
                raise
            if is_database_connection_error(exc):
                g.database_unavailable = True
            _app_logger.warning(
                "Settings unavailable for this request (%s)",
                type(exc).__name__,
            )
            return {"settings": {}}

    app.jinja_env.filters['plain_meta'] = clean_meta_description

    @app.before_request
    def enforce_https_redirect():
        """Redirect plain HTTP requests to HTTPS when HTTPS enforcement is enabled."""
        if not current_app.config.get('FORCE_HTTPS'):
            return None
        if request.is_secure:
            return None
        if request.path == '/healthz':
            return None

        try:
            parsed = urlsplit(request.url)
        except ValueError:
            return None
        if parsed.scheme != 'http' or not parsed.hostname:
            return None

        hostname = parsed.hostname.lower()
        try:
            is_loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            is_loopback = hostname == 'localhost'
        if is_loopback:
            return None

        port = parsed.port
        host = f'[{hostname}]' if ':' in hostname else hostname
        netloc = host if port in (None, 80) else f'{host}:{port}'
        https_url = urlunsplit(('https', netloc, parsed.path or '/', parsed.query, ''))
        status_code = 301 if request.method in ('GET', 'HEAD') else 308
        return redirect(https_url, code=status_code)

    @app.before_request
    def log_request_time():
        request._start_time = time.time()
        g.template_timings = {}
        g.template_render_stack = []
        incoming_id = request.headers.get('X-Request-ID', '')
        g.request_id = (
            incoming_id
            if re.fullmatch(r'[A-Za-z0-9._-]{1,64}', incoming_id)
            else uuid.uuid4().hex
        )

    @before_render_template.connect_via(app, weak=False)
    def start_template_timing(sender, template, context, **extra):
        if has_request_context():
            stack = getattr(g, 'template_render_stack', None)
            if stack is None:
                stack = []
                g.template_render_stack = stack
            stack.append(
                (template.name, time.perf_counter())
            )

    @template_rendered.connect_via(app, weak=False)
    def finish_template_timing(sender, template, context, **extra):
        if not has_request_context():
            return
        stack = getattr(g, 'template_render_stack', [])
        if not stack:
            return
        template_name, started = stack.pop()
        timings = getattr(g, 'template_timings', None)
        if timings is None:
            timings = {}
            g.template_timings = timings
        timings[template_name] = timings.get(template_name, 0.0) + (
            time.perf_counter() - started
        ) * 1000

    @app.after_request
    def log_request_duration(response):
        start = getattr(request, '_start_time', None)
        response.headers.setdefault(
            'X-Request-ID', getattr(g, 'request_id', uuid.uuid4().hex)
        )
        if start is not None:
            duration_ms = (time.time() - start) * 1000
            metrics = getattr(g, 'database_metrics', {})
            pool_metrics = {
                key: value
                for key, value in metrics.items()
                if key.startswith((
                    'pool_checkout_', 'connection_create_',
                    'connection_reuse_', 'health_check_',
                    'connection_reset_', 'connection_rollback_',
                ))
            }
            if duration_ms >= 1000:
                _app_logger.warning(
                    'slow_request request_id=%s method=%s endpoint=%s status=%s '
                    'duration_ms=%.1f db_acquires=%s db_acquire_ms=%.1f '
                    'db_queries=%s db_execute_ms=%.1f db_fetches=%s '
                    'db_fetch_ms=%.1f db_query_ms=%.1f db_slowest_ms=%.1f '
                    'db_slowest_operation=%s db_slowest_query=%s '
                    'db_pool_metrics=%s '
                    'template_timings=%s storage_timings=%s cache_metrics=%s '
                    'response_bytes=%s homepage_timings=%s',
                    getattr(g, 'request_id', 'unknown'),
                    request.method,
                    request.endpoint or 'unknown',
                    response.status_code,
                    duration_ms,
                    metrics.get('acquire_count', 0),
                    metrics.get('acquire_ms', 0.0),
                    metrics.get('query_count', 0),
                    metrics.get('execute_ms', 0.0),
                    metrics.get('fetch_count', 0),
                    metrics.get('fetch_ms', 0.0),
                    metrics.get('query_ms', 0.0),
                    metrics.get('slowest_query_ms', 0.0),
                    metrics.get('slowest_operation', 'none'),
                    metrics.get('slowest_query', 'none'),
                    json.dumps(pool_metrics, sort_keys=True),
                    json.dumps(getattr(g, 'template_timings', {}), sort_keys=True),
                    json.dumps(getattr(g, 'storage_timings', {}), sort_keys=True),
                    json.dumps(getattr(g, 'cache_metrics', {}), sort_keys=True),
                    response.content_length,
                    json.dumps(getattr(g, 'homepage_timings', {}), sort_keys=True),
                )
        return response

    @app.after_request
    def add_security_headers(response):
        apply_security_headers(response)
        if request.is_secure and (
            current_app.config.get('IS_RENDER')
            or current_app.config.get('FORCE_HTTPS')
            or current_app.config.get('SESSION_COOKIE_SECURE')
        ):
            response.headers.setdefault(
                'Strict-Transport-Security',
                'max-age=31536000; includeSubDomains',
            )
        return response

    @app.after_request
    def add_cache_headers(response):
        endpoint = request.endpoint or ''
        path = request.path.lower()

        if response.status_code >= 400:
            response.headers['Cache-Control'] = 'private, no-store'
        elif endpoint == 'main.robots_txt':
            response.headers['Cache-Control'] = 'public, max-age=3600'
        elif endpoint == 'main.sitemap_xml':
            response.headers['Cache-Control'] = 'public, max-age=300'
        elif endpoint == 'main.service_worker':
            response.headers['Cache-Control'] = 'no-cache'
        elif (
            endpoint == 'static'
            and '/uploads/' not in path
            and os.path.splitext(path)[1] in {
                '.css', '.js', '.png', '.svg', '.webp', '.woff', '.woff2',
                '.webmanifest',
            }
        ):
            static_path = os.path.realpath(
                os.path.join(
                    app.static_folder,
                    request.path[len('/static/'):].replace('/', os.sep),
                )
            )
            static_root = os.path.realpath(app.static_folder)
            try:
                is_within_static = (
                    os.path.commonpath((static_root, static_path)) == static_root
                )
                stat = os.stat(static_path) if is_within_static else None
            except (OSError, ValueError):
                stat = None
            version = request.args.get('v')
            expected_version = (
                _static_asset_version(
                    static_path, stat.st_mtime_ns, stat.st_size
                )
                if stat is not None
                else None
            )
            if expected_version and version == expected_version:
                response.headers['Cache-Control'] = (
                    'public, max-age=31536000, immutable'
                )
            else:
                response.headers['Cache-Control'] = (
                    'public, max-age=0, must-revalidate'
                )
        else:
            response.headers['Cache-Control'] = 'private, no-store'

        if (
            response.status_code >= 400
            or endpoint.startswith(('admin.', 'auth.', 'user.'))
            or endpoint.startswith('api.')
            or endpoint in {
                'main.api_search',
                'main.api_search_suggestions',
                'main.api_toggle_favorite',
                'main.raw_material_file',
                'main.direct_material_view',
                'main.download_material',
                'main.view_material',
                'main.serve_uploaded_file',
                'user.notifications_api',
            }
            or request.path.startswith('/api/')
            or '/uploads/' in path
        ):
            response.headers.setdefault('X-Robots-Tag', 'noindex, nofollow')
        return response

    @app.before_request
    def enforce_session_validity():
        """Reject cookies whose server side session is dead or expired.

        The signed Flask cookie is not trusted on its own: every request that
        carries ``user_id`` also has to name a session row that is still
        ``active``.  A revoked or expired session cannot keep using protected
        pages, and the browser is sent to the login page with an explanation.
        """
        endpoint = request.endpoint or ''

        if not endpoint or endpoint == 'static' or _is_admin_endpoint(endpoint):
            return None

        session_token = session.get('session_token')

        if not session_token:
            # No token at all — nothing to validate.  This is the normal state
            # for anonymous visitors and for the login flow itself.
            _session_logger.debug(
                '[SESSION_DIAG] no_token endpoint=%s', endpoint
            )
            return None

        if endpoint in SKIP_SESSION_CHECK_ENDPOINTS:
            # Login/logout/OTP/admin-auth endpoints are intentionally exempt:
            # they may legitimately carry a stale token while establishing a
            # fresh one.
            _session_logger.debug(
                '[SESSION_DIAG] skip_check endpoint=%s', endpoint
            )
            return None

        row, user_row = _resolve_session(session_token)

        if row and row.get('status') == UserSession.STATUS_ACTIVE and not _is_expired(row):
            if user_row and not user_row.get('deleted_by_user'):
                g._cached_current_user = user_row
            if 'user_id' not in session or session.get('user_id') != row.get('user_id'):
                # The cookie still holds a live server side session, so the
                # app may keep using it, but a stale user_id is not trusted.
                session['user_id'] = row.get('user_id')
            if session.get('session_id') != row.get('id'):
                session['session_id'] = row.get('id')
            _touch_activity(row)
            _session_logger.debug(
                '[SESSION_DIAG] valid endpoint=%s status=active', endpoint
            )
            return None

        # Either the row is gone, or its status marks it as finished.
        session_row = row
        if session_row is None:
            try:
                session_row = UserSession.get_by_token_hash(hash_session_token(session_token))
            except Exception:
                session_row = None
        previous_status = session_row.get('status') if session_row else 'missing'
        session.pop('session_token', None)
        session.pop('session_id', None)
        session.pop('user_id', None)
        session.pop('user_name', None)

        _session_logger.info(
            '[SESSION_DIAG] invalid_session endpoint=%s prev_status=%s cleared=True '
            'redirect=auth.login',
            endpoint, previous_status,
        )

        if previous_status == UserSession.STATUS_REVOKED:
            ended_by_admin = (session_row or {}).get('ended_by_admin') if session_row else None
            termination_reason = (session_row or {}).get('termination_reason') or ''
            is_admin_ended = (
                ended_by_admin == 1 or ended_by_admin is True
            ) or (
                'ended_by_admin' not in (session_row or {}) and
                'administrator' in termination_reason.lower()
            )
            if is_admin_ended:
                message = (
                    'Your session was ended by a StudyHub administrator. '
                    'Please sign in again.'
                )
            elif 'another device' in termination_reason.lower():
                message = (
                    'Your session has ended because your account was signed in '
                    'on another device.'
                )
            else:
                message = (
                    'Your session has ended. Please log in again to continue.'
                )
        elif previous_status == UserSession.STATUS_LOGGED_OUT:
            message = (
                'You have been signed out on this device. '
                'Please log in again to continue.'
            )
        else:
            message = 'Your session has expired. Please log in again.'

        flash(message, 'warning')
        return redirect(url_for('auth.login'))

    @app.errorhandler(404)
    def not_found(e):
        if os.path.exists(os.path.join(app.static_folder, "404.html")):
            return app.send_static_file("404.html"), 404
        return "<h1>404 - Page Not Found</h1>", 404

    @app.errorhandler(403)
    def forbidden(e):
        if os.path.exists(os.path.join(app.static_folder, "403.html")):
            return app.send_static_file("403.html"), 403
        return "<h1>403 - Access Denied</h1>", 403

    @app.errorhandler(DatabaseConnectionError)
    def database_unavailable(e):
        _app_logger.error(
            "Required database operation unavailable: %s",
            str(e),
        )
        if (
            request.path.startswith('/api/')
            or request.path == '/account/session-status'
            or request.is_json
            or request.accept_mimetypes.best == 'application/json'
        ):
            return {
                "success": False,
                "message": "The database is temporarily unavailable. Please try again later.",
            }, 503
        return (
            "<h1>Service temporarily unavailable</h1>"
            "<p>The database could not be reached. Please try again later.</p>",
            503,
        )

    @app.errorhandler(psycopg.OperationalError)
    @app.errorhandler(pymysql.err.OperationalError)
    def database_driver_unavailable(e):
        _app_logger.error(
            "Database driver operation unavailable (%s)",
            type(e).__name__,
        )
        if (
            request.path.startswith('/api/')
            or request.path == '/account/session-status'
            or request.is_json
            or request.accept_mimetypes.best == 'application/json'
        ):
            return {
                "success": False,
                "message": "The database is temporarily unavailable. Please try again later.",
            }, 503
        return (
            "<h1>Service temporarily unavailable</h1>"
            "<p>The database could not be reached. Please try again later.</p>",
            503,
        )

    @app.errorhandler(500)
    def server_error(e):
        if os.path.exists(os.path.join(app.static_folder, "500.html")):
            return app.send_static_file("500.html"), 500
        return "<h1>500 - Server Error</h1>", 500

    @app.template_filter("nl2br")
    def nl2br(value):
        if value is None:
            return ""
        return Markup(value.replace("\n", "<br>\n"))

    @app.template_filter("format_datetime")
    def format_datetime(value, fmt="%d %b %Y, %H:%M %p"):
        if not value:
            return "unknown"
        if isinstance(value, str):
            return value
        try:
            return value.strftime(fmt)
        except (AttributeError, ValueError):
            return str(value)

    @app.template_filter("filesize")
    def format_size_filter(value):
        from utils.helpers import format_file_size
        return format_file_size(value)

    app.wsgi_app = _ConditionalProxyFix(app.wsgi_app, app)
    return app


class _StripDefaultPortMiddleware:
    """Strip redundant :443 (https) and :80 (http) ports added by ProxyFix."""

    def __init__(self, wsgi_app):
        self._app = wsgi_app

    @staticmethod
    def _strip_default_port(host, scheme):
        if not host or not scheme:
            return host
        scheme = str(scheme).lower()
        if scheme == 'https' and host.endswith(':443'):
            return host[:-4]
        if scheme == 'http' and host.endswith(':80'):
            return host[:-3]
        return host

    def __call__(self, environ, start_response):
        scheme = environ.get('wsgi.url_scheme', '')
        host = environ.get('HTTP_HOST')
        if host:
            environ['HTTP_HOST'] = self._strip_default_port(host, scheme)
        fwd_host = environ.get('HTTP_X_FORWARDED_HOST')
        if fwd_host:
            environ['HTTP_X_FORWARDED_HOST'] = self._strip_default_port(
                fwd_host, environ.get('HTTP_X_FORWARDED_PROTO') or scheme
            )
        return self._app(environ, start_response)


class _ConditionalProxyFix:
    """Apply Werkzeug ProxyFix when running behind Render or trusted proxy headers."""

    def __init__(self, wsgi_app, flask_app):
        self._raw_app = wsgi_app
        self._flask_app = flask_app
        self._proxy_app = ProxyFix(
            _StripDefaultPortMiddleware(wsgi_app),
            x_for=1,
            x_proto=1,
            x_host=1,
            x_port=1,
            x_prefix=1,
        )

    def __call__(self, environ, start_response):
        if (
            self._flask_app.config.get('IS_RENDER')
            or self._flask_app.config.get('TRUST_PROXY_HEADERS')
        ):
            return self._proxy_app(environ, start_response)
        return self._raw_app(environ, start_response)


# ---------------------------------------------------------------------------
# Session helpers used by create_app()
# ---------------------------------------------------------------------------

def _now_helper():
    return datetime.now()


@lru_cache(maxsize=128)
def _static_asset_version(path, modified_ns, size):
    with open(path, 'rb') as asset_file:
        return hashlib.sha256(asset_file.read()).hexdigest()[:16]


def _static_asset_url(filename):
    static_root = os.path.realpath(current_app.static_folder)
    asset_path = os.path.realpath(
        os.path.join(static_root, filename.replace('/', os.sep))
    )
    if os.path.commonpath((static_root, asset_path)) != static_root:
        raise ValueError('Static asset path must remain inside the static folder.')
    stat = os.stat(asset_path)
    version = _static_asset_version(asset_path, stat.st_mtime_ns, stat.st_size)
    return url_for('static', filename=filename, v=version)


def _legacy_b2_profile_exists(storage, key):
    """Check whether a legacy ``profiles/...`` key exists in B2 with short TTL caching."""
    cache_key = (id(storage), getattr(storage, 'bucket_name', ''), key)
    now = time.monotonic()
    with _LEGACY_B2_PROFILE_CACHE_LOCK:
        cached = _LEGACY_B2_PROFILE_CACHE.get(cache_key)
        if cached is not None and (now - cached[1]) < _LEGACY_B2_PROFILE_CACHE_TTL:
            return cached[0]

    try:
        exists = bool(storage.object_exists(key))
    except B2StorageError:
        return False
    except Exception:
        return False

    with _LEGACY_B2_PROFILE_CACHE_LOCK:
        if len(_LEGACY_B2_PROFILE_CACHE) >= _LEGACY_B2_PROFILE_CACHE_MAX:
            _LEGACY_B2_PROFILE_CACHE.clear()
        _LEGACY_B2_PROFILE_CACHE[cache_key] = (exists, now)
    return exists


def _profile_image_url(profile_image):
    """Return a display URL for a stored profile image path or None for default."""
    if not profile_image or not isinstance(profile_image, str):
        return None
    cleaned = profile_image.strip()
    if not cleaned or cleaned == 'default.png':
        return None
    if is_b2_path(cleaned):
        try:
            key = b2_key(cleaned)
        except Exception:
            return None
        return url_for('main.serve_uploaded_file', filepath=key)

    parts, local_path = resolve_local_upload_path(cleaned)
    if not parts:
        return None
    normalized = '/'.join(parts)
    if normalized == 'default.png':
        return None
    if local_path:
        return url_for('static', filename='uploads/' + normalized)

    is_render = bool(
        current_app.config.get('IS_RENDER', Config.IS_RENDER)
        if current_app
        else Config.IS_RENDER
    )
    if not is_render:
        return url_for('static', filename='uploads/' + normalized)

    if parts[0].lower() != 'profiles':
        return None
    storage = utils.storage.get_storage()
    if not storage.is_configured:
        return None
    if _legacy_b2_profile_exists(storage, normalized):
        return url_for('static', filename='uploads/' + normalized)
    return None


def _is_admin_endpoint(endpoint):
    return endpoint.startswith('admin.')


def _parse_datetime(value):
    if not value:
        return None
    text = str(value).strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _resolve_session(token):
    """Return ``(session_row, user_row)`` for a raw session token, or ``(None, None)``.

    Both lifetime policies are enforced here: the absolute expiry
    (``expires_at``) and the idle timeout (``last_activity_at``).  A session
    that passes either limit is refused even if the cleanup sweep has not run
    yet, and the row is flipped to ``expired`` on the next request.
    """
    if not token:
        return None, None
    try:
        row, user_row = UserSession.get_session_with_user(hash_session_token(token))
    except Exception:
        return None, None
    if not row:
        return None, None
    if row.get('status') != UserSession.STATUS_ACTIVE:
        return row, user_row
    now = datetime.now()
    expires_at = _parse_datetime(row.get('expires_at'))
    if expires_at is not None and expires_at < now:
        return row, user_row
    idle = _parse_datetime(row.get('last_activity_at'))
    if idle is not None:
        idle_limit = now - timedelta(minutes=Config.SESSION_IDLE_TIMEOUT_MINUTES)
        if idle < idle_limit:
            return row, user_row
    return row, user_row


def _is_expired(row):
    expires_at = _parse_datetime(row.get('expires_at'))
    if expires_at is None:
        return False
    return expires_at < datetime.now()


def _status_of(token):
    """Return the stored status of a token, used to choose the logout reason."""
    if not token:
        return 'missing'
    try:
        row = UserSession.get_by_token_hash(hash_session_token(token))
    except Exception:
        return 'missing'
    if not row:
        return 'missing'
    return row.get('status')


def _touch_activity(row):
    """Throttle last_activity_at writes to once per minute per session."""
    last_activity = _parse_datetime(row.get('last_activity_at'))
    if last_activity is not None:
        if (datetime.now() - last_activity).total_seconds() < ACTIVITY_TOUCH_INTERVAL_SECONDS:
            return
    try:
        with immediate_transaction() as conn:
            UserSession.touch(conn, row['id'])
    except Exception:
        # A failed activity refresh must never break the request itself.
        pass


if __name__ == "__main__":
    app = create_app()
    from utils.realtime import socketio

    socketio.run(app, debug=Config.DEBUG, port=5000)
