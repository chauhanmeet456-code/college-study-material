"""Free VAPID Web Push delivery, payload validation, and rate limiting via pywebpush."""

from collections import deque
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit

from config import Config, normalize_vapid_private_key
from models.push_subscription import (
    AdminNotification,
    AdminPushPreference,
    PushSubscription,
)

_push_logger = logging.getLogger('studyhub.webpush')

_SAFE_B64_RE = re.compile(r'^[A-Za-z0-9+/_-]+=*$')
_CTRL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')

_RATE_LOCK = threading.Lock()
_SENT_EVENTS_BY_SCOPE = {}
_DEDUPE_CACHE = {}
_LOGIN_COOLDOWN_BY_USER = {}
_DEDUPE_TTL_SECONDS = 3600.0
_MAX_PAYLOAD_BYTES = 3500


def _clean_text(value, max_len):
    text = _CTRL_CHAR_RE.sub(' ', str(value or '')).strip()
    text = re.sub(r'\s+', ' ', text)
    if len(text) > max_len:
        return text[: max(1, max_len - 1)].rstrip() + '...'
    return text


def get_vapid_public_key():
    """Return the configured VAPID public key safe for frontend subscription calls."""
    return str(
        getattr(Config, 'VAPID_PUBLIC_KEY', '') or os.getenv('VAPID_PUBLIC_KEY', '')
    ).strip()


def _get_vapid_private_key():
    raw = getattr(Config, 'VAPID_PRIVATE_KEY', '') or os.getenv('VAPID_PRIVATE_KEY', '')
    return normalize_vapid_private_key(raw)


def _prepare_webpush_private_key(normalized_key):
    """Convert normalized PEM strings to a Vapid object so pywebpush can sign them."""
    if normalized_key and '-----BEGIN ' in normalized_key:
        try:
            from py_vapid import Vapid
            return Vapid.from_pem(normalized_key.encode('utf-8'))
        except Exception:
            return normalized_key
    return normalized_key


def _get_vapid_claims():
    raw_email = str(
        getattr(Config, 'VAPID_CLAIM_EMAIL', '')
        or os.getenv('VAPID_CLAIM_EMAIL', '')
        or getattr(Config, 'GMAIL_SENDER_EMAIL', '')
        or 'support@studyhub.edu'
    ).strip()
    if raw_email.lower().startswith('mailto:'):
        sub = raw_email
    elif raw_email.lower().startswith('https://'):
        sub = raw_email
    else:
        sub = f'mailto:{raw_email}'
    return {'sub': sub}


def is_web_push_configured():
    """Return True when both VAPID public and private keys are configured."""
    return bool(get_vapid_public_key() and _get_vapid_private_key())


def validate_subscription_payload(raw):
    """Validate and normalize a Web Push PushSubscription JSON payload."""
    if not isinstance(raw, dict):
        return None, 'Subscription payload must be a JSON object.'

    endpoint = str(raw.get('endpoint') or '').strip()
    if not endpoint or len(endpoint) > 2048 or _CTRL_CHAR_RE.search(endpoint) or any(c.isspace() for c in endpoint):
        return None, 'Invalid push subscription endpoint.'

    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return None, 'Malformed push subscription endpoint.'

    if parsed.scheme.lower() != 'https' or not parsed.netloc:
        return None, 'Push subscription endpoint must use HTTPS.'

    keys = raw.get('keys')
    if not isinstance(keys, dict):
        return None, 'Push subscription encryption keys are missing.'

    p256dh = str(keys.get('p256dh') or '').strip()
    auth = str(keys.get('auth') or '').strip()
    if not p256dh or len(p256dh) > 255 or not _SAFE_B64_RE.fullmatch(p256dh):
        return None, 'Invalid push p256dh public key.'
    if not auth or len(auth) > 255 or not _SAFE_B64_RE.fullmatch(auth):
        return None, 'Invalid push auth secret.'

    return {
        'endpoint': endpoint,
        'p256dh': p256dh,
        'auth': auth,
    }, None


def _iso_or_str(value):
    if value is None:
        return None
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def serialize_push_devices(rows):
    """Return safe, secret-free device summaries for the UI."""
    devices = []
    for row in rows or []:
        devices.append({
            'id': int(row['id']),
            'device_name': row.get('device_name') or 'Unknown Device',
            'endpoint_hash': row.get('endpoint_hash') or '',
            'is_active': bool(row.get('is_active')),
            'created_at': _iso_or_str(row.get('created_at')),
            'last_used_at': _iso_or_str(row.get('last_used_at')),
        })
    return devices


def sanitize_target_url(raw_url):
    """Allow only safe relative same-origin navigation paths for notification clicks."""
    candidate = str(raw_url or '/').strip()
    if (
        not candidate
        or not candidate.startswith('/')
        or candidate.startswith('//')
        or _CTRL_CHAR_RE.search(candidate)
    ):
        return '/'
    return candidate[:500]


def build_push_payload(title, body, url='/', tag=None, icon=None, extra_data=None):
    """Build and size-validate a UTF-8 JSON Web Push notification payload."""
    safe_title = _clean_text(title, 120) or 'StudyHub Update'
    safe_body = _clean_text(body, 220) or 'New activity on StudyHub.'
    safe_url = sanitize_target_url(url)
    safe_icon = sanitize_target_url(icon or '/static/images/og-studyhub.png')
    safe_badge = '/static/favicons/favicon.svg'

    data_obj = {'url': safe_url}
    if isinstance(extra_data, dict):
        for k, v in extra_data.items():
            if isinstance(k, str) and len(k) <= 40 and isinstance(v, (str, int, float, bool)):
                data_obj[k] = v

    payload = {
        'title': safe_title,
        'body': safe_body,
        'url': safe_url,
        'icon': safe_icon,
        'badge': safe_badge,
        'timestamp': int(time.time() * 1000),
        'data': data_obj,
    }
    if tag:
        payload['tag'] = _clean_text(tag, 80)

    encoded = json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
    while len(encoded.encode('utf-8')) > _MAX_PAYLOAD_BYTES and len(payload['body']) > 40:
        payload['body'] = payload['body'][: max(30, len(payload['body']) - 30)].rstrip() + '...'
        encoded = json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
    return encoded


def reset_rate_limiter():
    """Clear in-memory push rate-limit, login cooldown, and dedupe state (for tests)."""
    with _RATE_LOCK:
        _SENT_EVENTS_BY_SCOPE.clear()
        _DEDUPE_CACHE.clear()
        _LOGIN_COOLDOWN_BY_USER.clear()


def _allow_dispatch(scope_key, dedupe_key=None):
    now = time.monotonic()
    limit = int(getattr(Config, 'PUSH_RATE_LIMIT_PER_HOUR', 30) or 30)
    with _RATE_LOCK:
        if dedupe_key:
            expired_keys = [
                k for k, ts in _DEDUPE_CACHE.items()
                if now - ts > _DEDUPE_TTL_SECONDS
            ]
            for k in expired_keys:
                _DEDUPE_CACHE.pop(k, None)
            if dedupe_key in _DEDUPE_CACHE:
                return False, 'duplicate'

        window = _SENT_EVENTS_BY_SCOPE.setdefault(scope_key, deque())
        while window and now - window[0] > 3600.0:
            window.popleft()
        if len(window) >= limit:
            return False, 'rate_limited'

        window.append(now)
        if dedupe_key:
            _DEDUPE_CACHE[dedupe_key] = now
    return True, None


def _extract_webpush_status(exc):
    response = getattr(exc, 'response', None)
    if response is not None:
        status = getattr(response, 'status_code', None)
        if isinstance(status, int):
            return status
    return None


def send_push_to_subscribers(
    subscriber_types,
    title,
    body,
    *,
    url='/',
    tag=None,
    dedupe_key=None,
    scope_key='user',
    admin_event_type=None,
):
    """Send a Web Push notification to all active subscribers in subscriber_types.

    Failures never raise back to application routes or transactions. Expired or
    invalid subscriptions (HTTP 404/410) are pruned automatically.
    """
    summary = {'sent': 0, 'failed': 0, 'removed': 0, 'skipped': None}
    if not is_web_push_configured():
        summary['skipped'] = 'unconfigured'
        return summary

    allowed, reason = _allow_dispatch(scope_key, dedupe_key=dedupe_key)
    if not allowed:
        summary['skipped'] = reason
        return summary

    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        _push_logger.warning('pywebpush is not installed; skipping Web Push dispatch.')
        summary['skipped'] = 'missing_dependency'
        return summary

    try:
        targets = PushSubscription.get_active_targets(subscriber_types)
    except Exception as exc:
        _push_logger.warning('Failed to load push subscriptions (%s).', type(exc).__name__)
        summary['skipped'] = 'db_error'
        return summary

    pref_field = AdminPushPreference.EVENT_FIELD_MAP.get(admin_event_type) if admin_event_type else None
    if pref_field and targets:
        admin_ids = [t.get('admin_id') for t in targets if t.get('subscriber_type') == PushSubscription.TYPE_ADMIN]
        pref_map = AdminPushPreference.get_map_for_admins(admin_ids)
        targets = [
            t for t in targets
            if t.get('subscriber_type') != PushSubscription.TYPE_ADMIN
            or pref_map.get(int(t.get('admin_id') or 0), {}).get(pref_field, True)
        ]

    if not targets:
        summary['skipped'] = 'no_targets'
        return summary

    payload_json = build_push_payload(title, body, url=url, tag=tag)
    vapid_private_key = _prepare_webpush_private_key(_get_vapid_private_key())
    vapid_claims = _get_vapid_claims()
    ttl = int(getattr(Config, 'PUSH_TTL_SECONDS', 86400) or 86400)

    seen_hashes = set()
    for target in targets:
        endpoint_hash = target.get('endpoint_hash')
        if endpoint_hash and endpoint_hash in seen_hashes:
            continue
        if endpoint_hash:
            seen_hashes.add(endpoint_hash)

        subscription_info = {
            'endpoint': target['endpoint'],
            'keys': {
                'p256dh': target['p256dh'],
                'auth': target['auth'],
            },
        }
        try:
            webpush(
                subscription_info=subscription_info,
                data=payload_json,
                vapid_private_key=vapid_private_key,
                vapid_claims=vapid_claims,
                ttl=ttl,
            )
            summary['sent'] += 1
            try:
                PushSubscription.mark_delivery_success(target['id'])
            except Exception:
                pass
        except WebPushException as exc:
            status_code = _extract_webpush_status(exc)
            if status_code in (404, 410):
                summary['removed'] += 1
                try:
                    PushSubscription.delete_by_id(target['id'])
                except Exception:
                    pass
                _push_logger.info(
                    'Removed expired push subscription id=%s status=%s.',
                    target['id'],
                    status_code,
                )
            else:
                summary['failed'] += 1
                try:
                    PushSubscription.record_delivery_failure(target['id'])
                except Exception:
                    pass
                _push_logger.warning(
                    'Web Push delivery failed for subscription id=%s status=%s.',
                    target['id'],
                    status_code or 'unknown',
                )
        except Exception as exc:
            summary['failed'] += 1
            try:
                PushSubscription.record_delivery_failure(target['id'])
            except Exception:
                pass
            _push_logger.warning(
                'Web Push delivery error for subscription id=%s exc=%s.',
                target['id'],
                type(exc).__name__,
            )

    return summary


def notify_subject_published(subject_id, subject_name, subject_code=''):
    """Notify subscribed users (and admins) after a subject is published."""
    clean_name = _clean_text(subject_name, 100) or 'New Subject'
    code_suffix = f' ({_clean_text(subject_code, 30)})' if subject_code else ''
    body = f'{clean_name}{code_suffix} is now available on StudyHub.'

    try:
        from models.notification import Notification
        Notification.create_for_users(
            'New Subject Published',
            body,
            link=f'/subject/{int(subject_id)}',
            dedupe_key=f'subject:{int(subject_id)}',
            audience='active',
        )
    except Exception as exc:
        _push_logger.warning('User in-app subject notification failed (%s).', type(exc).__name__)

    user_result = send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        'New Subject Published',
        body,
        url=f'/subject/{int(subject_id)}',
        tag=f'subject-{int(subject_id)}',
        dedupe_key=f'push:user:subject:{int(subject_id)}',
        scope_key='user',
    )

    try:
        AdminNotification.create_for_all_admins(
            'Subject Published',
            body,
            link='/admin/subjects',
            dedupe_key=f'admin:subject:{int(subject_id)}',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app subject notification failed (%s).', type(exc).__name__)

    send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        'Subject Published',
        body,
        url='/admin/subjects',
        tag=f'admin-subject-{int(subject_id)}',
        dedupe_key=f'push:admin:subject:{int(subject_id)}',
        scope_key='admin',
        admin_event_type='content',
    )
    return user_result


def notify_material_published_push(material_id, title, category_name=''):
    """Notify subscribed users (and admins) after study material/notes/book publication."""
    cat_lower = str(category_name or '').strip().lower()
    if cat_lower == 'notes':
        push_title = 'New Notes Published'
    elif cat_lower == 'book':
        push_title = 'New Book Published'
    elif cat_lower == 'assignment':
        push_title = 'New Assignment Published'
    elif cat_lower == 'practical':
        push_title = 'New Practical Published'
    else:
        push_title = 'New Study Material Published'

    clean_title = _clean_text(title, 180) or 'New study material'
    user_result = send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        push_title,
        clean_title,
        url=f'/material/{int(material_id)}',
        tag=f'material-{int(material_id)}',
        dedupe_key=f'push:user:material:{int(material_id)}',
        scope_key='user',
    )

    try:
        AdminNotification.create_for_all_admins(
            push_title,
            clean_title,
            link='/admin/materials',
            dedupe_key=f'admin:material:{int(material_id)}',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app material notification failed (%s).', type(exc).__name__)

    send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        push_title,
        clean_title,
        url='/admin/materials',
        tag=f'admin-material-{int(material_id)}',
        dedupe_key=f'push:admin:material:{int(material_id)}',
        scope_key='admin',
        admin_event_type='content',
    )
    return user_result


def notify_announcement_published_push(announcement_id, title, link='/notifications'):
    """Notify subscribed users when an important StudyHub announcement is published."""
    clean_title = _clean_text(title, 180) or 'Important StudyHub Update'
    return send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        'StudyHub Announcement',
        clean_title,
        url=sanitize_target_url(link or '/'),
        tag=f'announcement-{int(announcement_id)}',
        dedupe_key=f'push:user:announcement:{int(announcement_id)}',
        scope_key='user',
    )


def notify_admin_user_registered(user_id, name):
    """Notify subscribed admins after a new user account is committed."""
    clean_name = _clean_text(name, 100) or 'A new student'
    title = 'New Student Registered'
    body = f'{clean_name} created a StudyHub account.'

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/users',
            dedupe_key=f'admin:user_registered:{int(user_id)}',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app registration notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/users',
        tag=f'admin-user-{int(user_id)}',
        dedupe_key=f'push:admin:user_registered:{int(user_id)}',
        scope_key='admin',
        admin_event_type='registration',
    )


def notify_admin_user_login(
    user_id,
    name,
    *,
    session_id=None,
    login_method='password_otp',
    device_name='Unknown Device',
):
    """Notify subscribed admins of a successful student login without exposing secrets."""
    uid = int(user_id)
    now = time.monotonic()
    cooldown = max(
        0,
        int(getattr(Config, 'ADMIN_LOGIN_PUSH_COOLDOWN_SECONDS', 60) or 60),
    )
    with _RATE_LOCK:
        last_ts = _LOGIN_COOLDOWN_BY_USER.get(uid)
        if last_ts is not None and cooldown > 0 and (now - last_ts) < cooldown:
            return {'sent': 0, 'failed': 0, 'removed': 0, 'skipped': 'login_cooldown'}
        _LOGIN_COOLDOWN_BY_USER[uid] = now
        if len(_LOGIN_COOLDOWN_BY_USER) > 2048:
            cutoff = now - max(60, cooldown)
            for k in [k for k, ts in _LOGIN_COOLDOWN_BY_USER.items() if ts < cutoff]:
                _LOGIN_COOLDOWN_BY_USER.pop(k, None)

    clean_name = _clean_text(name, 80) or 'A student'
    method_label = 'Google Sign-In' if login_method == 'google' else 'OTP Verified'
    clean_device = _clean_text(device_name, 80) or 'Web Browser'
    title = 'Student Signed In'
    body = f'{clean_name} signed in ({method_label} - {clean_device}).'
    dedupe = (
        f'admin:user_login:{uid}:{int(session_id)}'
        if session_id else f'admin:user_login:{uid}:{int(now)}'
    )

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/user-security',
            dedupe_key=dedupe,
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app login notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/user-security',
        tag=f'admin-login-{uid}',
        dedupe_key=f'push:{dedupe}',
        scope_key='admin',
        admin_event_type='user_login',
    )


def notify_admin_new_message(message_id, sender_name, subject):
    """Notify subscribed admins when a visitor submits a contact message."""
    mid = int(message_id)
    clean_sender = _clean_text(sender_name, 70) or 'Visitor'
    clean_subject = _clean_text(subject, 120) or 'New contact inquiry'
    title = 'New Contact Message'
    body = f'{clean_sender}: {clean_subject}'
    link = f'/admin/messages/{mid}'

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link=link,
            dedupe_key=f'admin:contact_message:{mid}',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app contact message notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url=link,
        tag=f'admin-message-{mid}',
        dedupe_key=f'push:admin:contact_message:{mid}',
        scope_key='admin',
        admin_event_type='message',
    )


def notify_admin_b2_cleanup_failure(job_id, object_key, attempt, retryable=True):
    """Alert subscribed admins when a B2 deletion repeatedly fails and needs attention."""
    jid = int(job_id)
    att = int(attempt)
    title = 'B2 Storage Cleanup Failure'
    state_note = 'Automatic retry scheduled.' if retryable else 'Maximum retries reached; manual retry needed.'
    body = f'Cloud file cleanup failed (attempt {att}). {state_note}'
    dedupe = f'admin:b2_failure:{jid}:{att}'

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/subjects',
            dedupe_key=dedupe,
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app B2 failure notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/subjects',
        tag=f'admin-b2-failure-{jid}',
        dedupe_key=f'push:{dedupe}',
        scope_key='admin',
        admin_event_type='b2_failure',
    )


def notify_admin_b2_cleanup_success(deleted_count):
    """Notify subscribed admins when queued B2 deletion retries succeed."""
    count = max(1, int(deleted_count))
    title = 'B2 Storage Cleanup Completed'
    body = f'{count} queued cloud file deletion(s) completed cleanly.'

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/subjects',
            dedupe_key=None,
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app B2 cleanup success notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/subjects',
        tag='admin-b2-cleanup-success',
        dedupe_key=None,
        scope_key='admin',
        admin_event_type='b2_success',
    )
