from functools import wraps
from flask import current_app, flash, g, jsonify, redirect, request, session, url_for


def _clear_admin_session_keys():
    for key in (
        'admin_id',
        'admin_name',
        'admin_session_token',
        'admin_session_id',
        '_pending_admin_login',
    ):
        session.pop(key, None)


def _wants_json_response():
    return (
        request.is_json
        or request.headers.get('Accept') == 'application/json'
        or request.path.startswith('/admin/session/')
        or request.path.startswith('/admin/api/')
    )


def _admin_denied_response(message, reason='unauthenticated', category='warning'):
    login_url = url_for('admin.admin_login')
    if _wants_json_response():
        return jsonify({
            'valid': False,
            'success': False,
            'reason': reason,
            'message': message,
            'login_url': login_url,
        }), 401
    flash(message, category)
    return redirect(login_url)


def is_admin_background_request():
    """Return True for polling/background checks that must not extend inactivity."""
    if request.endpoint in (
        'admin.admin_session_status',
        'admin.admin_push_config',
        'admin.admin_notifications_api',
    ):
        return True
    header = str(request.headers.get('X-Admin-Background', '')).strip().lower()
    return header in ('1', 'true', 'yes')


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        admin_id = session.get('admin_id')
        if not admin_id:
            return _admin_denied_response(
                'Please login as admin to access this page.',
                reason='unauthenticated',
            )

        from models.admin_session import AdminSession

        admin_token = session.get('admin_session_token')
        if not admin_token:
            if (
                current_app.config.get('TESTING')
                and not AdminSession.has_any_session_history(admin_id)
            ):
                return f(*args, **kwargs)
            _clear_admin_session_keys()
            return _admin_denied_response(
                'Please login as admin to access this page.',
                reason='missing',
            )

        background = is_admin_background_request()
        row, reason = AdminSession.validate_session(
            admin_id,
            admin_token,
            touch_activity=not background,
        )
        if reason != 'active':
            _clear_admin_session_keys()
            if reason == 'replaced':
                message = (
                    'Your admin session was ended because your account was '
                    'logged in on another device.'
                )
            elif reason == 'expired':
                message = (
                    'Your admin session expired due to 3 minutes of inactivity. '
                    'Please log in again.'
                )
            elif reason == 'logged_out':
                message = 'Your admin session was logged out. Please log in again.'
            else:
                message = 'Your admin session is no longer valid. Please log in again.'
            return _admin_denied_response(message, reason=reason)

        g.current_admin_session = row
        return f(*args, **kwargs)

    return decorated_function


def user_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please login to access this page.', 'warning')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function
