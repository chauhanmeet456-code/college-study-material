import os
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.parse import parse_qs
from dotenv import dotenv_values


def _load_project_env(env_file=None, environ=None):
    """Load project-root .env values without overriding configured environment values."""
    env_file = Path(env_file or Path(__file__).resolve().with_name('.env'))
    environ = os.environ if environ is None else environ
    is_render = (
        str(environ.get('RENDER', '')).strip().lower() in {'1', 'true', 'yes', 'on'}
        or bool(environ.get('RENDER_SERVICE_ID'))
    )
    if is_render:
        return
    for key, value in dotenv_values(env_file).items():
        if value is not None and not environ.get(key):
            environ[key] = value


_load_project_env()


def _is_truthy(value):
    return str(value or '').strip().lower() in {'1', 'true', 'yes', 'on'}


def _is_loopback_database_host(host):
    return (host or '').lower() in {'localhost', '127.0.0.1', '::1'}


def _remote_database_target_error(host, environ):
    if _is_loopback_database_host(host):
        return None
    if not _is_truthy(environ.get('ALLOW_REMOTE_DATABASE')):
        return (
            'Remote PostgreSQL is disabled by default. Set '
            'ALLOW_REMOTE_DATABASE=true and APPROVED_REMOTE_DATABASE_HOST '
            'to the exact host to authorize it.'
        )
    approved_host = str(
        environ.get('APPROVED_REMOTE_DATABASE_HOST', '')
    ).strip().lower().rstrip('.')
    selected_host = str(host or '').strip().lower().rstrip('.')
    if not approved_host or approved_host != selected_host:
        return (
            'The selected remote PostgreSQL host does not match the explicitly '
            'approved APPROVED_REMOTE_DATABASE_HOST.'
        )
    return None


def _normalize_postgres_url(value):
    """Return a normalized PostgreSQL URL or a safe, non-secret error."""
    if not isinstance(value, str) or not value.strip():
        return None, 'PostgreSQL URL is empty.'

    url = value.strip()
    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None, 'PostgreSQL URL is malformed.'

    if (
        parsed.scheme not in {'postgres', 'postgresql'}
        or not parsed.hostname
        or not parsed.path.strip('/')
        or parsed.fragment
    ):
        return None, 'PostgreSQL URL must include a valid host and database name.'
    if port is not None and not 1 <= port <= 65535:
        return None, 'PostgreSQL URL contains an invalid port.'
    sslmodes = parse_qs(parsed.query).get('sslmode', [])
    if any(mode not in {
        'disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full',
    } for mode in sslmodes):
        return None, 'PostgreSQL URL contains an invalid SSL mode.'
    return url, None


def resolve_database_configuration(environ):
    """Select a DB URL without ever falling back from local to production."""
    is_render = (
        _is_truthy(environ.get('RENDER'))
        or bool(environ.get('RENDER_SERVICE_ID'))
    )
    use_sqlite = _is_truthy(environ.get('USE_SQLITE'))
    backend = str(environ.get('DATABASE_BACKEND', '')).strip().lower()

    if backend and backend not in {'postgresql', 'sqlite', 'mysql'}:
        return (
            None,
            'DATABASE_BACKEND must be postgresql, sqlite, or mysql.',
            'development',
        )

    if is_render:
        if backend == 'sqlite':
            return (
                None,
                'Render deployment markers conflict with DATABASE_BACKEND=sqlite. '
                'Remove inherited Render markers for local SQLite development.',
                'render',
            )
        if not _is_truthy(environ.get('ALLOW_RENDER_DATABASE')):
            return (
                None,
                'Render deployment markers are present but ALLOW_RENDER_DATABASE '
                'is not true. Refusing to select the remote database.',
                'render',
            )
        selected = (
            environ.get('DATABASE_URL')
            or environ.get('PRODUCTION_DATABASE_URL')
            or environ.get('PROD_DATABASE_URL')
        )
        if not selected:
            return None, 'Production PostgreSQL DATABASE_URL is not configured.', 'render'
        normalized, error = _normalize_postgres_url(selected)
        if error:
            return None, error, 'render'
        target_error = _remote_database_target_error(
            urlsplit(normalized).hostname, environ
        )
        if target_error:
            return None, target_error, 'render'
        return normalized, None, 'render'

    if backend == 'sqlite':
        return None, None, 'development'

    if backend == 'postgresql':
        selected = environ.get('DEV_DATABASE_URL') or environ.get('LOCAL_DATABASE_URL')
        if not selected:
            return (
                None,
                'PostgreSQL was explicitly selected, but DEV_DATABASE_URL (or '
                'LOCAL_DATABASE_URL) is not configured.',
                'development',
            )
        normalized, error = _normalize_postgres_url(selected)
        if error:
            return None, error, 'development'
        target_error = _remote_database_target_error(
            urlsplit(normalized).hostname, environ
        )
        if target_error:
            return None, target_error, 'development'
        return normalized, None, 'development'

    if backend == 'mysql':
        return None, None, 'development'

    if use_sqlite:
        return None, None, 'development'

    selected = environ.get('DEV_DATABASE_URL') or environ.get('LOCAL_DATABASE_URL')
    if selected:
        normalized, error = _normalize_postgres_url(selected)
        if error:
            return None, error, 'development'
        target_error = _remote_database_target_error(
            urlsplit(normalized).hostname, environ
        )
        if target_error:
            return None, target_error, 'development'
        return normalized, None, 'development'

    # Support standard libpq variables for explicit local PostgreSQL setups.
    host = environ.get('PGHOST')
    if host:
        if not _is_loopback_database_host(host):
            return (
                None,
                'Local PGHOST must point to localhost; configure DEV_DATABASE_URL '
                'for another development database.',
                'development',
            )
        user = environ.get('PGUSER', 'postgres')
        password = environ.get('PGPASSWORD', '')
        auth = quote(user, safe='') if user else ''
        if password:
            auth += ':' + quote(password, safe='')
        if auth:
            auth += '@'
        port = environ.get('PGPORT', '5432')
        database = quote(environ.get('PGDATABASE', 'college_study'), safe='')
        normalized, error = _normalize_postgres_url(
            'postgresql://{}{}:{}/{}'.format(auth, host, port, database)
        )
        if error:
            return None, error, 'development'
        return normalized, None, 'development'

    if any(environ.get(key) for key in ('DB_HOST', 'DB_NAME', 'DB_USER')):
        return None, None, 'development'
    if environ.get('DATABASE_URL'):
        return (
            None,
            'Local PostgreSQL is not configured. Set DEV_DATABASE_URL in .env; '
            'DATABASE_URL is reserved for production and is intentionally ignored.',
            'development',
        )
    return None, None, 'development'


def _positive_int(value, default):
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    return result if result > 0 else default


def normalize_vapid_private_key(value):
    """Normalize a VAPID private key, converting single-line literal \\n to real newlines."""
    raw = str(value or '').strip()
    if (
        len(raw) >= 2
        and ((raw[0] == '"' and raw[-1] == '"') or (raw[0] == "'" and raw[-1] == "'"))
    ):
        raw = raw[1:-1].strip()
    if '\\r\\n' in raw or '\\n' in raw:
        raw = raw.replace('\\r\\n', '\n').replace('\\n', '\n')
    if '\r\n' in raw:
        raw = raw.replace('\r\n', '\n')
    return raw


class Config:
    SECRET_KEY = os.getenv('SECRET_KEY') or None
    MYSQL_HOST = os.getenv('DB_HOST', 'localhost')
    MYSQL_PORT = int(os.getenv('DB_PORT', 3306))
    MYSQL_DB = os.getenv('DB_NAME', 'college_study')
    MYSQL_USER = os.getenv('DB_USER', 'root')
    MYSQL_PASSWORD = os.getenv('DB_PASSWORD', '')
    MYSQL_CURSORCLASS = 'DictCursor'

    # Environment detection
    IS_RENDER = (
        _is_truthy(os.getenv('RENDER'))
        or bool(os.getenv('RENDER_SERVICE_ID'))
    )

    # Database configuration
    # Render automatically provides DATABASE_URL in production.
    # For local development on Windows, DEV_DATABASE_URL or LOCAL_DATABASE_URL can be configured
    # in .env to target a local PostgreSQL database (e.g. postgresql://postgres:password@localhost:5432/college_study)
    # without modifying the production DATABASE_URL.
    DATABASE_URL, DATABASE_CONFIG_ERROR, DATABASE_ENVIRONMENT = (
        resolve_database_configuration(os.environ)
    )

    DATABASE_BACKEND = os.getenv('DATABASE_BACKEND', '').strip().lower()
    ALLOW_RENDER_DATABASE = _is_truthy(os.getenv('ALLOW_RENDER_DATABASE'))
    ALLOW_REMOTE_DATABASE = _is_truthy(os.getenv('ALLOW_REMOTE_DATABASE'))
    APPROVED_REMOTE_DATABASE_HOST = os.getenv(
        'APPROVED_REMOTE_DATABASE_HOST', ''
    ).strip().lower().rstrip('.')
    RUN_SCHEMA_EXTENSIONS = _is_truthy(os.getenv('RUN_SCHEMA_EXTENSIONS'))
    ALLOW_REMOTE_SCHEMA_EXTENSIONS = _is_truthy(
        os.getenv('ALLOW_REMOTE_SCHEMA_EXTENSIONS')
    )
    USE_SQLITE = (
        (not IS_RENDER)
        and DATABASE_URL is None
        and not DATABASE_CONFIG_ERROR
        and (
            DATABASE_BACKEND == 'sqlite'
            or (
                DATABASE_BACKEND not in {'postgresql', 'mysql'}
                and _is_truthy(os.getenv('USE_SQLITE'))
            )
        )
    )
    SQLITE_DB = os.path.abspath(os.getenv(
        'SQLITE_DB',
        os.getenv(
            'SQLITE_SOURCE_DB',
            os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                'instance',
                'college_study.sqlite',
            ),
        ),
    ))
    USE_POSTGRES = (not USE_SQLITE) and DATABASE_URL is not None and DATABASE_URL.strip() != ''

    DB_CONNECT_TIMEOUT = _positive_int(os.getenv('DB_CONNECT_TIMEOUT', '10'), 10)
    DB_STATEMENT_TIMEOUT_MS = _positive_int(
        os.getenv('DB_STATEMENT_TIMEOUT_MS', '15000'), 15000
    )
    DB_POOL_MAX_PER_THREAD = _positive_int(os.getenv('DB_POOL_MAX_PER_THREAD', '2'), 2)
    PROFILE_IMAGE_MAX_BYTES = _positive_int(
        os.getenv('PROFILE_IMAGE_MAX_BYTES', str(5 * 1024 * 1024)),
        5 * 1024 * 1024,
    )
    SOCKETIO_MESSAGE_QUEUE = os.getenv(
        'SOCKETIO_MESSAGE_QUEUE', os.getenv('REDIS_URL', '')
    ).strip()
    SOCKETIO_CORS_ORIGINS = os.getenv('SOCKETIO_CORS_ORIGINS', '').strip()
    CACHE_ENABLED = (
        _is_truthy(os.getenv('CACHE_ENABLED'))
        if os.getenv('CACHE_ENABLED') is not None
        else True
    )
    CACHE_DEFAULT_TTL = _positive_int(os.getenv('CACHE_DEFAULT_TTL', '60'), 60)
    CACHE_MAX_ITEMS = _positive_int(os.getenv('CACHE_MAX_ITEMS', '512'), 512)
    CACHE_REDIS_URL = os.getenv(
        'CACHE_REDIS_URL', os.getenv('REDIS_URL', '')
    ).strip()
    RENDER_EXTERNAL_URL = os.getenv('RENDER_EXTERNAL_URL', '').strip().rstrip('/')

    # Configurable upload storage directory (supports Render Persistent Disk, e.g. /var/data/uploads)
    UPLOAD_FOLDER = os.getenv(
        'UPLOAD_FOLDER',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    )
    B2_KEY_ID = os.getenv('B2_KEY_ID', '')
    B2_APPLICATION_KEY = os.getenv('B2_APPLICATION_KEY', '')
    B2_BUCKET_NAME = os.getenv('B2_BUCKET_NAME', '')
    B2_ENDPOINT_URL = os.getenv('B2_ENDPOINT_URL', '')
    B2_REGION = os.getenv('B2_REGION', '')
    B2_PRESIGNED_URL_EXPIRY = _positive_int(
        os.getenv('B2_PRESIGNED_URL_EXPIRY', '600'), 600
    )
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024 * 1024
    ALLOWED_EXTENSIONS = {'pdf', 'doc', 'docx', 'ppt', 'pptx', 'zip', 'txt', 'mp4', 'webm', 'ogg', 'avi', 'mov', 'wmv', 'flv', 'mkv', 'png', 'jpg', 'jpeg', 'gif', 'webp'}
    ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
    GUEST_VIEW_LIMIT = int(os.getenv('GUEST_VIEW_LIMIT', 4))
    GUEST_DOWNLOAD_LIMIT = int(os.getenv('GUEST_DOWNLOAD_LIMIT', 4))
    # Gmail API (HTTPS port 443) configuration for transactional emails & OTPs.
    # Uses separate OAuth 2.0 offline credentials from Continue with Google Sign-In.
    GMAIL_CLIENT_ID = os.getenv('GMAIL_CLIENT_ID', '').strip()
    GMAIL_CLIENT_SECRET = os.getenv('GMAIL_CLIENT_SECRET', '').strip()
    GMAIL_REFRESH_TOKEN = os.getenv('GMAIL_REFRESH_TOKEN', '').strip()
    GMAIL_SENDER_EMAIL = os.getenv('GMAIL_SENDER_EMAIL', '').strip()
    GMAIL_API_TIMEOUT = _positive_int(os.getenv('GMAIL_API_TIMEOUT', '15'), 15)
    APP_NAME = os.getenv('APP_NAME', 'StudyHub')
    PUBLIC_BASE_URL = os.getenv('PUBLIC_BASE_URL', '').strip().rstrip('/')
    # Continue with Google Sign-In OAuth 2.0 credentials (separate from Gmail API).
    GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '').strip()
    GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '').strip()
    DEBUG = (not IS_RENDER) and _is_truthy(os.getenv('FLASK_DEBUG'))
    SESSION_COOKIE_SECURE = IS_RENDER or _is_truthy(
        os.getenv('SESSION_COOKIE_SECURE')
    )
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'
    FORCE_HTTPS = (
        _is_truthy(os.getenv('FORCE_HTTPS'))
        if os.getenv('FORCE_HTTPS') is not None
        else IS_RENDER
    )
    PREFERRED_URL_SCHEME = (
        'https' if (IS_RENDER or SESSION_COOKIE_SECURE or FORCE_HTTPS) else 'http'
    )

    # Login session management.  A single active session per user is enforced by
    # default; raise MAX_ACTIVE_SESSIONS_PER_USER to allow several devices
    # without changing any other code.
    MAX_ACTIVE_SESSIONS_PER_USER = int(os.getenv('MAX_ACTIVE_SESSIONS_PER_USER', '1'))
    SESSION_LIFETIME_MINUTES = int(os.getenv('SESSION_LIFETIME_MINUTES', '720'))
    SESSION_IDLE_TIMEOUT_MINUTES = int(os.getenv('SESSION_IDLE_TIMEOUT_MINUTES', '60'))
    LOGIN_RATE_LIMIT_ATTEMPTS = int(os.getenv('LOGIN_RATE_LIMIT_ATTEMPTS', '5'))
    LOGIN_RATE_LIMIT_WINDOW = int(os.getenv('LOGIN_RATE_LIMIT_WINDOW', '900'))
    LOGIN_HISTORY_RETENTION_DAYS = int(os.getenv('LOGIN_HISTORY_RETENTION_DAYS', '180'))
    # Only enable behind a trusted reverse proxy; clients can otherwise forge
    # X-Forwarded-For and evade the login rate limit. Render always runs behind
    # its managed reverse proxy.
    TRUST_PROXY_HEADERS = IS_RENDER or (
        os.getenv('TRUST_PROXY_HEADERS', 'false').lower() == 'true'
    )

    # OTP configuration
    OTP_EXPIRY_SECONDS = int(os.getenv('OTP_EXPIRY_SECONDS', '300'))
    OTP_MAX_RESENDS = int(os.getenv('OTP_MAX_RESENDS', '3'))
    OTP_RESEND_COOLDOWN_SECONDS = int(os.getenv('OTP_RESEND_COOLDOWN_SECONDS', '60'))
    OTP_MAX_VERIFICATION_ATTEMPTS = int(os.getenv('OTP_MAX_VERIFICATION_ATTEMPTS', '5'))

    # Notification queue worker
    NOTIFICATION_POLL_INTERVAL = int(os.getenv('NOTIFICATION_POLL_INTERVAL', '15'))
    NOTIFICATION_WORKER_MAX_ATTEMPTS = int(os.getenv('NOTIFICATION_WORKER_MAX_ATTEMPTS', '5'))
    NOTIFICATION_RETRY_BASE_SECONDS = int(os.getenv('NOTIFICATION_RETRY_BASE_SECONDS', '60'))
    NOTIFICATION_RETRY_MAX_SECONDS = int(os.getenv('NOTIFICATION_RETRY_MAX_SECONDS', '3600'))
    NOTIFICATION_PROCESSING_LEASE_SECONDS = int(os.getenv('NOTIFICATION_PROCESSING_LEASE_SECONDS', '300'))

    # Web Push Notifications (VAPID via pywebpush — free, no third-party billing)
    VAPID_PUBLIC_KEY = os.getenv('VAPID_PUBLIC_KEY', '').strip()
    VAPID_PRIVATE_KEY = normalize_vapid_private_key(os.getenv('VAPID_PRIVATE_KEY', ''))
    VAPID_CLAIM_EMAIL = os.getenv('VAPID_CLAIM_EMAIL', '').strip()
    PUSH_TTL_SECONDS = _positive_int(os.getenv('PUSH_TTL_SECONDS', '86400'), 86400)
    PUSH_RATE_LIMIT_PER_HOUR = _positive_int(os.getenv('PUSH_RATE_LIMIT_PER_HOUR', '30'), 30)
    PUSH_EVENT_MAX_ATTEMPTS = _positive_int(os.getenv('PUSH_EVENT_MAX_ATTEMPTS', '4'), 4)
    PUSH_EVENT_LEASE_SECONDS = _positive_int(os.getenv('PUSH_EVENT_LEASE_SECONDS', '300'), 300)
    DEFAULT_NOTIFICATION_TIMEZONE = os.getenv(
        'DEFAULT_NOTIFICATION_TIMEZONE', 'Asia/Kolkata'
    ).strip() or 'Asia/Kolkata'
    ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS = _positive_int(
        os.getenv('ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS', '60'), 60
    )

    # Durable Backblaze B2 object deletion retry queue
    STORAGE_DELETE_MAX_ATTEMPTS = _positive_int(
        os.getenv('STORAGE_DELETE_MAX_ATTEMPTS', '5'), 5
    )
    STORAGE_DELETE_RETRY_BASE_SECONDS = _positive_int(
        os.getenv('STORAGE_DELETE_RETRY_BASE_SECONDS', '60'), 60
    )
    STORAGE_DELETE_RETRY_MAX_SECONDS = _positive_int(
        os.getenv('STORAGE_DELETE_RETRY_MAX_SECONDS', '3600'), 3600
    )
    STORAGE_DELETE_LEASE_SECONDS = _positive_int(
        os.getenv('STORAGE_DELETE_LEASE_SECONDS', '300'), 300
    )
