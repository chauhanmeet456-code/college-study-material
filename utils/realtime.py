from datetime import datetime, timedelta
import logging
from urllib.parse import urlsplit

from flask import current_app, session
from flask_socketio import SocketIO, join_room

from models.session import UserSession, hash_session_token
from models.user import User

_realtime_logger = logging.getLogger('studyhub.realtime')

socketio = SocketIO()


def _normalize_origin(value):
    """Normalize an HTTP/HTTPS origin, stripping standard default ports (:80, :443)."""
    if not value or not isinstance(value, str):
        return ''
    text = value.strip()
    if not text:
        return ''
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ''
    scheme = (parsed.scheme or '').lower()
    hostname = (parsed.hostname or '').lower()
    if scheme not in {'http', 'https'} or not hostname:
        return ''
    try:
        port = parsed.port
    except ValueError:
        return ''
    host = f'[{hostname}]' if ':' in hostname else hostname
    if (scheme == 'https' and port in (None, 443)) or (
        scheme == 'http' and port in (None, 80)
    ):
        return f'{scheme}://{host}'
    return f'{scheme}://{host}:{port}'


def _split_origin_header(scheme, host_header):
    if not scheme or not host_header:
        return ''
    first_scheme = str(scheme).split(',')[0].strip().lower()
    first_host = str(host_header).split(',')[0].strip()
    return _normalize_origin(f'{first_scheme}://{first_host}')


def _allowed_origins_for_environ(app, environ):
    allowed = set()
    scheme = environ.get('wsgi.url_scheme')
    host = environ.get('HTTP_HOST')
    origin_from_host = _split_origin_header(scheme, host)
    if origin_from_host:
        allowed.add(origin_from_host)

    fwd_proto = environ.get('HTTP_X_FORWARDED_PROTO') or scheme
    fwd_host = environ.get('HTTP_X_FORWARDED_HOST') or host
    origin_from_forwarded = _split_origin_header(fwd_proto, fwd_host)
    if origin_from_forwarded:
        allowed.add(origin_from_forwarded)

    public_base = _normalize_origin(app.config.get('PUBLIC_BASE_URL', ''))
    if public_base:
        allowed.add(public_base)

    render_external = _normalize_origin(app.config.get('RENDER_EXTERNAL_URL', ''))
    if render_external:
        allowed.add(render_external)

    configured = app.config.get('SOCKETIO_CORS_ORIGINS', '')
    for item in str(configured or '').split(','):
        normalized = _normalize_origin(item)
        if normalized:
            allowed.add(normalized)
    return allowed


@socketio.on('connect')
def authenticate_socket(auth=None):
    user_id = session.get('user_id')
    token = session.get('session_token')
    if not user_id or not isinstance(token, str) or not token:
        return False

    try:
        session_row, user = UserSession.get_session_with_user(
            hash_session_token(token)
        )
        if not user or not user.get('is_active'):
            return False

        if (
            not session_row
            or session_row.get('status') != UserSession.STATUS_ACTIVE
            or session_row.get('user_id') != user_id
            or _session_expired(session_row)
        ):
            return False
    except Exception as exc:
        _realtime_logger.warning(
            'Socket.IO authentication check failed (%s)',
            type(exc).__name__,
        )
        return False

    join_room('user-notifications:{}'.format(user_id))
    return True


def _session_expired(session_row):
    now = datetime.now()
    expires_at = _parse_datetime(session_row.get('expires_at'))
    if expires_at and expires_at < now:
        return True
    last_activity = _parse_datetime(session_row.get('last_activity_at'))
    idle_timeout = current_app.config.get('SESSION_IDLE_TIMEOUT_MINUTES', 60)
    return bool(
        last_activity
        and last_activity < now - timedelta(minutes=idle_timeout)
    )


def _parse_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value).strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def emit_notification(user_id, payload):
    if socketio.server is None:
        return
    socketio.emit(
        'notification:new',
        payload,
        to='user-notifications:{}'.format(user_id),
    )


def emit_notification_sync(user_id, *, action, unread_count, notification_id=None):
    """Synchronize bell unread count and read/delete state across all user tabs/devices."""
    if socketio.server is None or not user_id:
        return
    socketio.emit(
        'notification:updated',
        {
            'action': str(action),
            'unread_count': max(0, int(unread_count or 0)),
            'notification_id': int(notification_id) if notification_id else None,
        },
        to='user-notifications:{}'.format(int(user_id)),
    )


def init_socketio(app):
    def _is_origin_allowed(origin, environ=None):
        if not origin:
            return True
        normalized = _normalize_origin(origin)
        if not normalized:
            return False
        if environ is None:
            fallback = set()
            for candidate in (
                app.config.get('PUBLIC_BASE_URL', ''),
                app.config.get('RENDER_EXTERNAL_URL', ''),
                *str(app.config.get('SOCKETIO_CORS_ORIGINS', '') or '').split(','),
            ):
                norm = _normalize_origin(candidate)
                if norm:
                    fallback.add(norm)
            return normalized in fallback
        return normalized in _allowed_origins_for_environ(app, environ)

    init_kwargs = {
        'async_mode': 'threading',
        'manage_session': False,
        'cors_allowed_origins': _is_origin_allowed,
        'ping_interval': 20,
        'ping_timeout': 25,
    }
    message_queue = str(app.config.get('SOCKETIO_MESSAGE_QUEUE', '') or '').strip()
    if message_queue:
        init_kwargs['message_queue'] = message_queue

    socketio.init_app(app, **init_kwargs)
    return socketio
