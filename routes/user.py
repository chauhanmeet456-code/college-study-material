from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
    jsonify,
)

from config import Config
from models.session import (
    AdminAuditLog,
    LoginHistory,
    UserSession,
    hash_session_token,
)
from models.user import User
from utils.database import immediate_transaction, is_database_connection_error
from utils.decorators import user_required
from utils.auth import get_current_user
from utils.device import get_request_device_info, sanitize_device_hints
from utils.helpers import (
    allowed_image_file,
    generate_safe_filename,
    positive_query_int,
    validate_image_upload,
)
from utils.otp import OTPManager
from utils.security import csrf_protect
from utils.storage import (
    B2_PATH_PREFIX,
    B2StorageError,
    cleanup_profile_image,
    get_storage,
)
from models.notification import Notification
from models.push_subscription import PushOnboardingState, PushSubscription
from utils.web_push import (
    get_vapid_public_key,
    is_web_push_configured,
    serialize_push_devices,
    validate_subscription_payload,
)
import os
import secrets
import uuid

user_bp = Blueprint('user', __name__)


@user_bp.route('/notifications')
@user_required
def notifications_page():
    notifications, unread_count = Notification.get_for_user(session['user_id'], limit=100)
    return render_template(
        'user/notifications.html',
        notifications=notifications,
        unread_count=unread_count,
        current_user=get_current_user(),
    )


@user_bp.route('/api/notifications')
def notifications_api():
    user = get_current_user()
    if not user:
        return jsonify({'success': False, 'message': 'Authentication required.'}), 401
    notifications, unread_count = Notification.get_for_user(user['id'])
    return jsonify({
        'success': True,
        'notifications': notifications,
        'unread_count': unread_count,
    })


@user_bp.route('/api/notifications/<int:notification_id>/read', methods=['POST'])
@user_required
@csrf_protect
def mark_notification_read(notification_id):
    marked = Notification.mark_read(session['user_id'], notification_id)
    if not marked:
        return jsonify({'success': False, 'message': 'Notification not found.'}), 404
    _, unread_count = Notification.get_for_user(session['user_id'], limit=1)
    return jsonify({'success': True, 'unread_count': unread_count})


@user_bp.route('/api/notifications/read-all', methods=['POST'])
@user_required
@csrf_protect
def mark_all_notifications_read():
    Notification.mark_all_read(session['user_id'])
    return jsonify({'success': True, 'unread_count': 0})


@user_bp.route('/profile')
@user_required
def profile():
    user = get_current_user()
    from models.material import Favorite
    user['favorites_count'] = Favorite.count_by_user(session['user_id'])
    return render_template('user/profile.html', user=user, current_user=user)

@user_bp.route('/favorites')
@user_required
def favorites():
    from models.material import Favorite
    page = positive_query_int('page')
    materials, total = Favorite.get_by_user(session['user_id'], page=page, per_page=12)
    return render_template('user/favorites.html', materials=materials, total=total, page=page, current_user=get_current_user())

@user_bp.route('/profile/update', methods=['POST'])
@user_required
@csrf_protect
def update_profile():
    name = request.form.get('name', '').strip()
    if not name:
        flash('Name is required.', 'danger')
        return redirect(url_for('user.profile'))
    User.update(session['user_id'], name=name)
    session['user_name'] = name
    flash('Profile updated successfully!', 'success')
    return redirect(url_for('user.profile'))

@user_bp.route('/profile/change-password', methods=['POST'])
@user_required
@csrf_protect
def change_password():
    current_password = request.form.get('current_password', '')
    new_password = request.form.get('new_password', '')
    confirm_password = request.form.get('confirm_password', '')
    user = User.get_by_id(session['user_id'])
    if not User.verify_password(user, current_password):
        flash('Current password is incorrect.', 'danger')
    elif new_password != confirm_password:
        flash('New passwords do not match.', 'danger')
    elif len(new_password) < 6:
        flash('Password must be at least 6 characters.', 'danger')
    else:
        User.update_password(session['user_id'], new_password)
        flash('Password changed successfully!', 'success')
    return redirect(url_for('user.profile'))

@user_bp.route('/profile/upload-image', methods=['POST'])
@user_required
@csrf_protect
def upload_profile_image():
    if 'profile_image' not in request.files:
        flash('No file selected.', 'danger')
        return redirect(url_for('user.profile'))
    file = request.files['profile_image']
    if not file or file.filename == '':
        flash('No file selected.', 'danger')
        return redirect(url_for('user.profile'))

    try:
        safe_filename, content_type, _ = validate_image_upload(
            file, max_bytes=Config.PROFILE_IMAGE_MAX_BYTES
        )
    except ValueError as exc:
        flash(str(exc), 'danger')
        return redirect(url_for('user.profile'))

    user_id = session['user_id']
    user = User.get_by_id(user_id)
    if not user:
        flash('User account not found.', 'danger')
        return redirect(url_for('auth.login'))
    old_profile_image = user.get('profile_image')

    object_key = f"profiles/{user_id}/{uuid.uuid4().hex}_{safe_filename}"
    storage = get_storage()
    if storage.is_configured:
        try:
            storage.upload_fileobj(file.stream, object_key, content_type=content_type)
        except B2StorageError:
            current_app.logger.exception('Failed to upload profile image to Backblaze B2.')
            flash('Could not store profile photo right now. Please try again.', 'danger')
            return redirect(url_for('user.profile'))
        stored_value = f"{B2_PATH_PREFIX}{object_key}"
    elif Config.IS_RENDER:
        current_app.logger.error(
            'Profile photo upload rejected on Render because Backblaze B2 is not configured.'
        )
        flash('Profile photo cloud storage is temporarily unavailable.', 'danger')
        return redirect(url_for('user.profile'))
    else:
        upload_dir = os.path.join(Config.UPLOAD_FOLDER, 'profiles', str(user_id))
        os.makedirs(upload_dir, exist_ok=True)
        local_name = os.path.basename(object_key)
        file.save(os.path.join(upload_dir, local_name))
        stored_value = object_key

    User.update(user_id, profile_image=stored_value)
    if old_profile_image and old_profile_image != stored_value:
        cleanup_profile_image(old_profile_image)
    flash('Profile image updated!', 'success')
    return redirect(url_for('user.profile'))


@user_bp.route('/profile/delete-image', methods=['POST'])
@user_required
@csrf_protect
def delete_profile_image():
    user_id = session['user_id']
    user = User.get_by_id(user_id)
    if not user:
        flash('User account not found.', 'danger')
        return redirect(url_for('auth.login'))
    old_profile_image = user.get('profile_image')
    User.update(user_id, profile_image=None)
    if old_profile_image:
        cleanup_profile_image(old_profile_image)
    flash('Profile image removed.', 'info')
    return redirect(url_for('user.profile'))

@user_bp.route('/profile/delete-account', methods=['POST'])
@user_required
@csrf_protect
def delete_account():
    password = request.form.get('password', '')
    user = User.get_by_id(session['user_id'])
    
    if not user or not User.verify_password(user, password):
        flash('Incorrect password. Please try again.', 'danger')
        return redirect(url_for('user.profile'))
    
    if not OTPManager.is_configured():
        flash(
            "We couldn't send the verification code. Please try again later.",
            'danger',
        )
        return redirect(url_for('user.profile'))

    otp_code = OTPManager.generate_otp()
    OTPManager.store_otp(user['email'], otp_code, 'delete_account')
    delivery = OTPManager.send_otp_email(
        user['email'], otp_code, 'delete_account',
    )
    if delivery.is_failure:
        session.pop('otp_delete_account_%s' % user['email'], None)
        flash(
            "We couldn't send the verification code. Please try again later.",
            'danger',
        )
        return redirect(url_for('user.profile'))

    session['delete_account_email'] = user['email']
    session.pop('user_id', None)
    session.pop('user_name', None)
    session.permanent = True
    if delivery.is_ambiguous:
        flash(
            'The verification code may have been sent. Check your inbox before '
            'continuing to confirm account deletion.',
            'warning',
        )
    else:
        flash(
            'OTP sent to your email. Please verify to confirm account deletion.',
            'warning',
        )
    return redirect(url_for('user.confirm_delete_account'))

@user_bp.route('/profile/confirm-delete-account', methods=['GET', 'POST'])
@csrf_protect
def confirm_delete_account():
    email = session.get('delete_account_email')
    if not email:
        flash('Please request account deletion first.', 'warning')
        return redirect(url_for('user.profile'))

    if request.method == 'POST':
        otp = request.form.get('otp', '').strip()

        if not otp:
            flash('Please enter the OTP.', 'danger')
            return redirect(url_for('user.confirm_delete_account'))

        if OTPManager.verify_otp(email, otp, 'delete_account'):
            user = User.get_by_email(email)
            if user:
                user_id = user['id']
                deleted = False
                notification_result = None
                # Transactional: delete user AND enqueue notification together.
                # Email delivery is deferred to the background worker, so the
                # HTTP response is not blocked by Gmail delays.
                with immediate_transaction() as conn:
                    deleted = User.delete(user_id, conn=conn)
                    if deleted:
                        from utils.notifications import (
                            NotificationService, queue_template_notification,
                        )
                        result = queue_template_notification(
                            'account_deleted_self',
                            user['email'],
                            related_id=user_id,
                            dedupe_key='account_deleted_self:%d' % user_id,
                            conn=conn,
                        )
                        notification_result = result
                if deleted:
                    session.clear()
                    if user.get('profile_image'):
                        cleanup_profile_image(user.get('profile_image'))
                if not deleted:
                    flash(
                        'Your account could not be deleted. Please contact support.',
                        'danger',
                    )
                elif notification_result == NotificationService.RESULT_QUEUED:
                    flash(
                        'Your account has been deleted successfully. '
                        'A confirmation email has been queued for delivery.',
                        'success',
                    )
                elif notification_result == NotificationService.RESULT_AMBIGUOUS:
                    flash(
                        'Your account has been deleted successfully. The '
                        'confirmation email may already have been delivered; '
                        'please check your inbox.',
                        'warning',
                    )
                elif notification_result == NotificationService.RESULT_SKIPPED:
                    flash(
                        'Your account has been deleted successfully. The '
                        'confirmation notification was already recorded.',
                        'success',
                    )
                else:
                    flash(
                        'Your account has been deleted successfully. '
                        'However, we could not queue the confirmation email to '
                        + user['email'] + '. '
                        'If you did not receive it within a few minutes, '
                        'please contact support.',
                        'warning',
                    )
                return redirect(url_for('main.index'))
            else:
                flash('User not found.', 'danger')
                session.pop('delete_account_email', None)
                return redirect(url_for('user.profile'))
        else:
            flash('Invalid or expired OTP.', 'danger')
            return redirect(url_for('user.confirm_delete_account'))

    return render_template('user/confirm_delete_account.html', current_user=get_current_user(), email=email)


# ---------------------------------------------------------------------------
# Login history and active sessions (student side)
# ---------------------------------------------------------------------------

def _current_session_row():
    """The row describing the session this request is using, if any."""
    token = session.get('session_token')
    if not token:
        return None
    try:
        return UserSession.get_by_token_hash(hash_session_token(token))
    except Exception:
        return None


@user_bp.route('/account/login-history')
@user_required
def login_history():
    """A user's own login history, active sessions and revocation controls."""
    user_id = session['user_id']
    page = positive_query_int('page')
    event_type = request.args.get('event_type') or None

    history, total = LoginHistory.get_for_user(
        user_id, page=page, per_page=15, event_type=event_type,
    )
    active_sessions = UserSession.get_active_sessions_for_user(user_id)
    current_session = _current_session_row()

    # Days covered by the events actually shown, so the retention promise in
    # the template stays truthful.
    oldest_shown = None
    if history:
        oldest_shown = history[-1].get('created_at')

    return render_template(
        'user/login_history.html',
        history=history,
        total=total,
        page=page,
        event_type=event_type,
        active_sessions=active_sessions,
        current_session=current_session,
        retention_days=Config.LOGIN_HISTORY_RETENTION_DAYS,
        current_user=get_current_user(),
    )


@user_bp.route('/account/login-history/revoke/<int:session_id>', methods=['POST'])
@user_required
@csrf_protect
def revoke_session(session_id):
    """Revoke one of this user's own sessions.

    The session in use right now is not revocable here, so a user cannot cut
    themselves off by accident.
    """
    user_id = session['user_id']
    current = _current_session_row()

    if current and current.get('id') == session_id:
        flash('You cannot end the session you are currently using.', 'warning')
        return redirect(url_for('user.login_history'))

    row = UserSession.get_by_id(session_id)
    if not row or row.get('user_id') != user_id:
        flash('Session not found.', 'danger')
        return redirect(url_for('user.login_history'))

    try:
        from utils.database import immediate_transaction

        now = None
        from datetime import datetime as _dt
        now = _dt.now()
        device = get_request_device_info(
            request,
            client_hints=session.get('_device_client_hints'),
        )
        with immediate_transaction() as conn:
            UserSession.revoke(
                conn, session_id,
                'Session ended by the user from the active sessions list', now,
            )
            LoginHistory.create(
                conn, user_id, LoginHistory.EVENT_SESSION_REVOKED,
                device_description=device['device_name'],
                ip_address=request.remote_addr,
                result=LoginHistory.RESULT_INFO,
                related_session_id=session_id,
            )
        flash('The selected session was ended.', 'success')
    except Exception:
        flash('Could not end that session. Please try again.', 'danger')

    return redirect(url_for('user.login_history'))


@user_bp.route('/account/login-history/revoke-all', methods=['POST'])
@user_required
@csrf_protect
def revoke_all_sessions():
    """End every active session except the one being used now."""
    user_id = session['user_id']
    current = _current_session_row()

    try:
        from utils.database import immediate_transaction
        from datetime import datetime as _dt

        now = _dt.now()
        device = get_request_device_info(
            request,
            client_hints=session.get('_device_client_hints'),
        )
        with immediate_transaction() as conn:
            changed = UserSession.revoke_all_for_user(
                conn, user_id,
                'All other sessions ended by the user',
                exclude_id=current.get('id') if current else None,
                when=now,
            )
            LoginHistory.create(
                conn, user_id, LoginHistory.EVENT_SESSION_REVOKED,
                device_description=device['device_name'],
                ip_address=request.remote_addr,
                result=LoginHistory.RESULT_INFO,
                failure_reason='All other sessions ended by user',
            )
        if changed:
            flash('%d other session(s) ended.' % changed, 'success')
        else:
            flash('There were no other active sessions.', 'info')
    except Exception:
        flash('Could not end the other sessions. Please try again.', 'danger')

    return redirect(url_for('user.login_history'))


# ---------------------------------------------------------------------------
# Session-status polling endpoint (used by the browser-side popup mechanism)
# ---------------------------------------------------------------------------

@user_bp.route('/account/session-status')
def session_status():
    """Return JSON describing whether the current browser session is still valid.

    This endpoint is polled by client-side JavaScript (every few seconds) so
    that a browser tab detects, in near-real-time, when an administrator has
    revoked *this* user's session.  When that happens the frontend shows a
    modal popup with the message:

        "Admin has ended your session. Please log in again."

    Only the affected user (the one whose ``session_token`` was revoked)
    receives ``valid: false`` — every other browser either has a different
    token or no token at all and is unaffected.

    The check is server-side: it reads the signed Flask ``session_token``
    cookie and looks the corresponding row up in ``user_sessions``.  This
    satisfies the requirement not to rely solely on flash messages (the
    session is already invalidated server-side *before* the redirect, so a
    flash message may never be rendered).
    """
    token = session.get('session_token')
    if not token or not isinstance(token, str):
        # Not a logged-in user — nothing to poll.  Returning valid:true keeps
        # the JS idle; returning false would cause an infinite redirect loop
        # for anonymous visitors.
        return jsonify({'valid': True, 'reason': 'no_session'})

    try:
        row = UserSession.get_by_token_hash(hash_session_token(token))
    except Exception as exc:
        if is_database_connection_error(exc):
            current_app.logger.warning(
                'Session status database unavailable (%s)',
                type(exc).__name__,
            )
            return jsonify({'error': 'database_unavailable', 'reason': 'db_unavailable'}), 503
        current_app.logger.exception('Unexpected error checking session status')
        return jsonify({'error': 'internal_error', 'reason': 'server_error'}), 500

    if not row:
        return jsonify({'valid': False, 'reason': 'missing'})

    status = row.get('status')
    if status == UserSession.STATUS_ACTIVE:
        return jsonify({'valid': True, 'reason': 'active'})

    if status == UserSession.STATUS_REVOKED:
        ended_by_admin = row.get('ended_by_admin')
        if ended_by_admin == 1 or ended_by_admin is True:
            return jsonify({'valid': False, 'reason': 'revoked_by_admin'})
        return jsonify({'valid': False, 'reason': 'revoked'})

    if status == UserSession.STATUS_EXPIRED:
        return jsonify({'valid': False, 'reason': 'expired'})

    if status == UserSession.STATUS_LOGGED_OUT:
        return jsonify({'valid': False, 'reason': 'logged_out'})

    return jsonify({'valid': False, 'reason': status or 'unknown'})


def _resolve_push_principal(create_guest_token=False):
    user = get_current_user()
    if user:
        return (
            PushSubscription.TYPE_USER,
            int(user['id']),
            None,
            f"user:{int(user['id'])}",
        )
    visitor_token = session.get('push_visitor_id')
    if not isinstance(visitor_token, str) or not visitor_token.strip():
        if create_guest_token:
            visitor_token = secrets.token_urlsafe(24)
            session['push_visitor_id'] = visitor_token
        else:
            visitor_token = None
    if visitor_token:
        visitor_hash = PushSubscription.hash_value(visitor_token)[:32]
        return PushSubscription.TYPE_GUEST, None, visitor_token, f"guest:{visitor_hash}"
    return PushSubscription.TYPE_GUEST, None, None, 'guest:anonymous'


@user_bp.route('/api/push/config')
def push_config():
    """Return non-secret VAPID public key and current user/visitor subscription status."""
    subscriber_type, user_id, guest_token, principal_key = _resolve_push_principal(
        create_guest_token=False
    )
    if subscriber_type == PushSubscription.TYPE_USER:
        devices = PushSubscription.list_for_owner(
            PushSubscription.TYPE_USER, user_id=user_id, active_only=False
        )
    elif guest_token:
        devices = PushSubscription.list_for_owner(
            PushSubscription.TYPE_GUEST, guest_token=guest_token, active_only=True
        )
    else:
        devices = []

    is_dismissed, dismissed_until = PushOnboardingState.is_dismissed(principal_key)
    own_hashes = [
        row['endpoint_hash'] for row in devices
        if row.get('is_active') and row.get('endpoint_hash')
    ]
    response = jsonify({
        'success': True,
        'configured': is_web_push_configured(),
        'vapid_public_key': get_vapid_public_key(),
        'principal_type': subscriber_type,
        'principal_key': principal_key,
        'authenticated': subscriber_type == PushSubscription.TYPE_USER,
        'own_endpoint_hashes': own_hashes,
        'devices': serialize_push_devices(devices),
        'is_dismissed': is_dismissed,
        'dismissed_until': dismissed_until,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@user_bp.route('/api/push/subscribe', methods=['POST'])
@csrf_protect
def push_subscribe():
    """Register or update a Web Push subscription for the current user or visitor."""
    if not is_web_push_configured():
        return jsonify({
            'success': False,
            'message': 'Web push notifications are not configured yet.',
        }), 503

    payload = request.get_json(silent=True) or {}
    sub_data, error = validate_subscription_payload(payload.get('subscription'))
    if error:
        return jsonify({'success': False, 'message': error}), 400

    subscriber_type, user_id, guest_token, principal_key = _resolve_push_principal(
        create_guest_token=True
    )
    hints = sanitize_device_hints(payload.get('device_hints'))
    device_info = get_request_device_info(request, client_hints=hints or session.get('_device_client_hints'))
    device_name = device_info.get('device_name') or 'Unknown Device'

    sub_id = PushSubscription.upsert(
        subscriber_type,
        sub_data['endpoint'],
        sub_data['p256dh'],
        sub_data['auth'],
        user_id=user_id,
        guest_token=guest_token,
        device_name=device_name,
        user_agent=request.headers.get('User-Agent', ''),
    )
    PushOnboardingState.clear(principal_key)
    return jsonify({
        'success': True,
        'subscription_id': sub_id,
        'device_name': device_name,
        'endpoint_hash': PushSubscription.hash_value(sub_data['endpoint']),
        'message': 'Notifications enabled for this device.',
    })


@user_bp.route('/api/push/unsubscribe', methods=['POST'])
@csrf_protect
def push_unsubscribe():
    """Disable push notifications for this browser endpoint or current user."""
    payload = request.get_json(silent=True) or {}
    endpoint = str(payload.get('endpoint') or '').strip() or None
    subscriber_type, user_id, guest_token, _ = _resolve_push_principal(
        create_guest_token=False
    )
    if subscriber_type == PushSubscription.TYPE_GUEST and (not guest_token or not endpoint):
        return jsonify({'success': True, 'disabled': 0})

    changed = PushSubscription.disable_for_owner_endpoint(
        subscriber_type,
        endpoint=endpoint,
        user_id=user_id,
        guest_token=guest_token,
    )
    return jsonify({'success': True, 'disabled': changed})


@user_bp.route('/api/push/devices/<int:subscription_id>/remove', methods=['POST'])
@user_required
@csrf_protect
def push_remove_device(subscription_id):
    """Remove a specific push device owned by the logged-in user."""
    removed = PushSubscription.remove_for_owner(
        PushSubscription.TYPE_USER,
        subscription_id,
        user_id=session['user_id'],
    )
    if not removed:
        return jsonify({'success': False, 'message': 'Push device not found.'}), 404
    return jsonify({'success': True, 'message': 'Device notification subscription removed.'})


@user_bp.route('/api/push/dismiss', methods=['POST'])
@csrf_protect
def push_dismiss_onboarding():
    """Snooze the push notification onboarding popup for 7 days for this principal."""
    _, _, _, principal_key = _resolve_push_principal(create_guest_token=True)
    until = PushOnboardingState.dismiss(
        principal_key,
        days=PushOnboardingState.DEFAULT_SNOOZE_DAYS,
    )
    return jsonify({'success': True, 'dismissed_until': until})
