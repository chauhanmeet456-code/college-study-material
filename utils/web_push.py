"""Free VAPID Web Push delivery, payload validation, and rate limiting via pywebpush."""

from collections import deque
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import Config, normalize_vapid_private_key
from models.push_subscription import (
    AdminNotification,
    AdminPushPreference,
    PushNotificationEvent,
    PushSubscription,
)
from utils.push_i18n import (
    format_announcement_copy,
    format_b2_failure_copy,
    format_b2_success_copy,
    format_contact_copy,
    format_login_copy,
    format_material_copy,
    format_registration_copy,
    format_subject_copy,
    get_quick_actions,
    normalize_language,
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

PUSH_DEVICE_COOKIE_NAME = 'studyhub_push_device'
PUSH_VISITOR_COOKIE_NAME = 'studyhub_push_visitor'
_PUSH_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{16,96}$')
_PUSH_COOKIE_MAX_AGE = 180 * 24 * 60 * 60


def read_push_token_cookie(req, cookie_name):
    """Safely read a persistent push device or visitor cookie token."""
    raw = req.cookies.get(cookie_name) if req and getattr(req, 'cookies', None) else None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if _PUSH_TOKEN_RE.match(cleaned):
            return cleaned
    return None


def set_push_token_cookie(response, cookie_name, token, *, secure=False):
    """Persist an HttpOnly device/visitor push token cookie across browser restarts."""
    cleaned = str(token or '').strip()
    if response is not None and _PUSH_TOKEN_RE.match(cleaned):
        response.set_cookie(
            cookie_name,
            cleaned,
            max_age=_PUSH_COOKIE_MAX_AGE,
            httponly=True,
            samesite='Lax',
            secure=bool(secure),
            path='/',
        )
    return response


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
    """Return safe, secret-free device summaries for the UI (never exposes endpoint/keys)."""
    devices = []
    for row in rows or []:
        failures = int(row.get('failure_count') or 0)
        is_active = bool(row.get('is_active'))
        if not is_active:
            health = 'Disabled'
        elif failures >= 2:
            health = f'Degraded ({failures} failures)'
        else:
            health = 'Active'
        devices.append({
            'id': int(row['id']),
            'device_name': row.get('device_name') or 'Unknown Device',
            'endpoint_hash': row.get('endpoint_hash') or '',
            'is_active': is_active,
            'failure_count': failures,
            'health_status': health,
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


def sanitize_notification_asset_url(raw_url, fallback=None):
    """Allow only public static image paths for push notification visuals.

    Rejects private Backblaze URLs (b2://, presigned backblazeb2.com links),
    uploaded user files (/static/uploads/), external origins, and traversal paths.
    """
    candidate = str(raw_url or '').strip()
    if not candidate:
        return fallback
    lowered = candidate.lower()
    if (
        not candidate.startswith('/static/')
        or candidate.startswith('//')
        or candidate.startswith('/static/uploads/')
        or '..' in candidate
        or 'b2://' in lowered
        or 'backblazeb2.com' in lowered
        or _CTRL_CHAR_RE.search(candidate)
    ):
        return fallback
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return fallback
    if not parsed.path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.svg')):
        return fallback
    return parsed.path[:300]


DEFAULT_PUSH_ICON = '/static/images/push/studyhub-icon-192.png'
DEFAULT_PUSH_BADGE = '/static/images/push/studyhub-badge-96.png'

PUSH_EVENT_VISUALS = {
    'registration': {
        'icon': '/static/images/push/icon-registration.png',
        'image': '/static/images/push/banner-registration.png',
        'actions': get_quick_actions('registration', 'en'),
    },
    'login': {
        'icon': '/static/images/push/icon-login.png',
        'image': '/static/images/push/banner-login.png',
        'actions': get_quick_actions('user_login', 'en'),
    },
    'contact': {
        'icon': '/static/images/push/icon-contact.png',
        'image': '/static/images/push/banner-contact.png',
        'actions': get_quick_actions('contact', 'en'),
    },
    'subject': {
        'icon': '/static/images/push/icon-subject.png',
        'image': '/static/images/push/banner-subject.png',
        'actions': get_quick_actions('subject', 'en'),
    },
    'notes': {
        'icon': '/static/images/push/icon-material.png',
        'image': '/static/images/push/banner-notes.png',
        'actions': get_quick_actions('notes', 'en'),
    },
    'book': {
        'icon': '/static/images/push/icon-subject.png',
        'image': '/static/images/push/banner-books.png',
        'actions': get_quick_actions('book', 'en'),
    },
    'material': {
        'icon': '/static/images/push/icon-material.png',
        'image': '/static/images/push/banner-material.png',
        'actions': get_quick_actions('material', 'en'),
    },
    'announcement': {
        'icon': '/static/images/push/icon-announcement.png',
        'image': '/static/images/push/banner-announcement.png',
        'actions': get_quick_actions('announcement', 'en'),
    },
    'b2_failure': {
        'icon': '/static/images/push/icon-b2-error.png',
        'image': '/static/images/push/banner-b2-error.png',
        'actions': get_quick_actions('b2_failure', 'en'),
    },
    'b2_success': {
        'icon': '/static/images/push/icon-b2-success.png',
        'image': '/static/images/push/banner-b2-success.png',
        'actions': get_quick_actions('b2_success', 'en'),
    },
}

BYPASS_QUIET_HOURS_EVENTS = frozenset({'b2_failure', 'user_login'})


def _parse_hhmm(value, default_hhmm='22:00'):
    text = str(value or default_hhmm).strip()
    if len(text) == 5 and text[2] == ':':
        try:
            hh, mm = int(text[:2]), int(text[3:])
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return hh, mm
        except ValueError:
            pass
    hh, mm = default_hhmm.split(':')
    return int(hh), int(mm)


def priority_bypasses_quiet_hours(priority='normal', event_type=None):
    """High-priority notifications and essential security/B2 failure alerts bypass quiet hours."""
    if str(priority or 'normal').strip().lower() == 'high':
        return True
    if event_type and str(event_type).strip().lower() in BYPASS_QUIET_HOURS_EVENTS:
        return True
    return False


def evaluate_quiet_hours(
    quiet_enabled,
    quiet_start='22:00',
    quiet_end='07:00',
    tz_name='Asia/Kolkata',
    *,
    priority='normal',
    event_type=None,
    now_dt=None,
):
    """Return (is_deferred_bool, next_release_server_naive_dt_or_none)."""
    if not quiet_enabled or priority_bypasses_quiet_hours(priority, event_type):
        return False, None
    try:
        tz = ZoneInfo(str(tz_name or 'Asia/Kolkata').strip() or 'Asia/Kolkata')
    except (ZoneInfoNotFoundError, Exception):
        tz = ZoneInfo('Asia/Kolkata')

    if now_dt is None:
        local_now = datetime.now(tz)
    elif now_dt.tzinfo is None:
        local_now = now_dt.replace(tzinfo=tz)
    else:
        local_now = now_dt.astimezone(tz)

    sh, sm = _parse_hhmm(quiet_start, '22:00')
    eh, em = _parse_hhmm(quiet_end, '07:00')
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    now_min = local_now.hour * 60 + local_now.minute

    if start_min == end_min:
        return False, None

    if start_min < end_min:
        in_quiet = start_min <= now_min < end_min
        end_date = local_now.date()
    else:
        in_quiet = now_min >= start_min or now_min < end_min
        end_date = (
            local_now.date() + timedelta(days=1)
            if now_min >= start_min
            else local_now.date()
        )

    if not in_quiet:
        return False, None

    end_local = datetime(end_date.year, end_date.month, end_date.day, eh, em, 0, tzinfo=tz)
    # Compare against server local naive time cleanly
    offset_delta = end_local.astimezone().replace(tzinfo=None)
    return True, offset_delta


def build_push_payload(
    title,
    body,
    url='/',
    tag=None,
    icon=None,
    badge=None,
    image=None,
    actions=None,
    timestamp_ms=None,
    renotify=None,
    extra_data=None,
):
    """Build and size-validate a UTF-8 JSON Web Push notification payload."""
    safe_title = _clean_text(title, 120) or 'StudyHub Update'
    safe_body = _clean_text(body, 220) or 'New activity on StudyHub.'
    safe_url = sanitize_target_url(url)
    safe_icon = sanitize_notification_asset_url(icon, fallback=DEFAULT_PUSH_ICON)
    safe_badge = sanitize_notification_asset_url(badge, fallback=DEFAULT_PUSH_BADGE)
    safe_image = sanitize_notification_asset_url(image, fallback=None)

    data_obj = {'url': safe_url}
    if isinstance(extra_data, dict):
        for k, v in extra_data.items():
            if isinstance(k, str) and len(k) <= 40 and isinstance(v, (str, int, float, bool)):
                data_obj[k] = v

    ts_value = int(timestamp_ms) if timestamp_ms else int(time.time() * 1000)
    payload = {
        'title': safe_title,
        'body': safe_body,
        'url': safe_url,
        'icon': safe_icon,
        'badge': safe_badge,
        'fallback_icon': DEFAULT_PUSH_ICON,
        'timestamp': ts_value,
        'data': data_obj,
    }
    if safe_image:
        payload['image'] = safe_image
    if tag:
        payload['tag'] = _clean_text(tag, 80)
        if renotify is not None:
            payload['renotify'] = bool(renotify)
    if isinstance(actions, list) and actions:
        safe_actions = []
        for item in actions[:2]:
            if not isinstance(item, dict):
                continue
            act_id = _clean_text(item.get('action'), 24)
            act_title = _clean_text(item.get('title'), 32)
            if act_id and act_title:
                safe_actions.append({'action': act_id, 'title': act_title})
        if safe_actions:
            payload['actions'] = safe_actions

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


def _load_target_languages(targets):
    """Look up preferred language ('en' or 'gu') for user targets safely."""
    user_ids = sorted({int(t['user_id']) for t in targets if t.get('user_id')})
    if not user_ids:
        return {}
    from utils.database import close_cursor, get_cursor, get_readonly_connection, _has_column
    conn = get_readonly_connection()
    cursor = None
    try:
        if not _has_column(conn, 'users', 'preferred_language'):
            return {}
        placeholders = ', '.join('?' for _ in user_ids)
        cursor = get_cursor(conn)
        cursor.execute(
            f"SELECT id, preferred_language FROM users WHERE id IN ({placeholders})",
            user_ids,
        )
        return {
            int(row['id']): normalize_language(row.get('preferred_language'))
            for row in cursor.fetchall()
        }
    except Exception:
        return {}
    finally:
        close_cursor(cursor)
        conn.close()


def _deliver_to_targets(
    event_id,
    attempt_no,
    max_attempts,
    subscriber_types,
    title,
    body,
    *,
    url='/',
    tag=None,
    icon=None,
    badge=None,
    image=None,
    actions=None,
    renotify=None,
    extra_data=None,
    admin_event_type=None,
    priority='normal',
    target_user_id=None,
    localized=None,
):
    """Execute one delivery attempt over active targets with monitoring + quiet hours."""
    summary = {'sent': 0, 'failed': 0, 'removed': 0, 'skipped': None, 'deferred': False, 'event_id': event_id}
    if not is_web_push_configured():
        summary['skipped'] = 'unconfigured'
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
        if event_id:
            PushNotificationEvent.finalize_delivery(
                event_id,
                attempt_no=attempt_no,
                max_attempts=max_attempts,
                accepted_count=0,
                failed_count=1,
                expired_count=0,
                last_error=f'DB error: {type(exc).__name__}',
            )
        summary['skipped'] = 'db_error'
        return summary

    if target_user_id:
        targets = [t for t in targets if int(t.get('user_id') or 0) == int(target_user_id)]

    pref_field = AdminPushPreference.EVENT_FIELD_MAP.get(admin_event_type) if admin_event_type else None
    admin_pref_map = {}
    if targets and any(t.get('subscriber_type') == PushSubscription.TYPE_ADMIN for t in targets):
        admin_ids = [t.get('admin_id') for t in targets if t.get('subscriber_type') == PushSubscription.TYPE_ADMIN]
        admin_pref_map = AdminPushPreference.get_map_for_admins(admin_ids)
        if pref_field:
            targets = [
                t for t in targets
                if t.get('subscriber_type') != PushSubscription.TYPE_ADMIN
                or admin_pref_map.get(int(t.get('admin_id') or 0), {}).get(pref_field, True)
            ]

    if not targets:
        if event_id:
            PushNotificationEvent.finalize_delivery(
                event_id,
                attempt_no=attempt_no,
                max_attempts=max_attempts,
                accepted_count=0,
                failed_count=0,
                expired_count=0,
                last_error=None,
            )
        summary['skipped'] = 'no_targets'
        return summary

    # Check quiet hours for admin targets (or default timezone for user targets when priority != high)
    deferred_until = None
    active_targets = []
    for target in targets:
        if target.get('subscriber_type') == PushSubscription.TYPE_ADMIN:
            prefs = admin_pref_map.get(int(target.get('admin_id') or 0), AdminPushPreference.defaults())
            is_q, next_end = evaluate_quiet_hours(
                prefs.get('quiet_hours_enabled', False),
                prefs.get('quiet_start', '22:00'),
                prefs.get('quiet_end', '07:00'),
                prefs.get('timezone', 'Asia/Kolkata'),
                priority=priority,
                event_type=admin_event_type,
            )
            if is_q:
                deferred_until = next_end if deferred_until is None else min(deferred_until, next_end)
                if event_id:
                    PushNotificationEvent.record_attempt(
                        event_id,
                        subscription_id=target.get('id'),
                        device_name=target.get('device_name'),
                        attempt_no=attempt_no,
                        status='skipped_quiet_hours',
                        error_summary='Deferred by quiet hours preference',
                    )
                continue
        active_targets.append(target)

    if not active_targets and deferred_until is not None:
        if event_id:
            PushNotificationEvent.finalize_delivery(
                event_id,
                attempt_no=attempt_no,
                max_attempts=max_attempts,
                accepted_count=0,
                failed_count=0,
                expired_count=0,
                deferred_until=deferred_until,
                last_error='Deferred until quiet hours end',
            )
        summary['skipped'] = 'quiet_hours'
        summary['deferred'] = True
        return summary

    user_langs = _load_target_languages(active_targets)
    payload_cache = {}
    vapid_private_key = _prepare_webpush_private_key(_get_vapid_private_key())
    vapid_claims = _get_vapid_claims()
    ttl = int(getattr(Config, 'PUSH_TTL_SECONDS', 86400) or 86400)

    seen_hashes = set()
    last_err_text = None
    for target in active_targets:
        endpoint_hash = target.get('endpoint_hash')
        if endpoint_hash and endpoint_hash in seen_hashes:
            continue
        if endpoint_hash:
            seen_hashes.add(endpoint_hash)

        if target.get('subscriber_type') == PushSubscription.TYPE_ADMIN:
            t_lang = normalize_language(
                admin_pref_map.get(int(target.get('admin_id') or 0), {}).get('language', 'en')
            )
        elif target.get('user_id'):
            t_lang = user_langs.get(int(target['user_id']), 'en')
        else:
            t_lang = 'en'

        if t_lang not in payload_cache:
            loc_cfg = localized.get(t_lang) if isinstance(localized, dict) else None
            use_title = (loc_cfg or {}).get('title') or title
            use_body = (loc_cfg or {}).get('body') or body
            use_actions = (loc_cfg or {}).get('actions') or actions
            payload_cache[t_lang] = build_push_payload(
                use_title,
                use_body,
                url=url,
                tag=tag,
                icon=icon,
                badge=badge,
                image=image,
                actions=use_actions,
                renotify=renotify,
                extra_data=extra_data,
            )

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
                data=payload_cache[t_lang],
                vapid_private_key=vapid_private_key,
                vapid_claims=vapid_claims,
                ttl=ttl,
            )
            summary['sent'] += 1
            try:
                PushSubscription.mark_delivery_success(target['id'])
            except Exception:
                pass
            if event_id:
                PushNotificationEvent.record_attempt(
                    event_id,
                    subscription_id=target['id'],
                    device_name=target.get('device_name'),
                    attempt_no=attempt_no,
                    status='provider_accepted',
                    http_status=201,
                )
        except WebPushException as exc:
            status_code = _extract_webpush_status(exc)
            if status_code in (404, 410):
                summary['removed'] += 1
                try:
                    PushSubscription.delete_by_id(target['id'])
                except Exception:
                    pass
                if event_id:
                    PushNotificationEvent.record_attempt(
                        event_id,
                        subscription_id=target['id'],
                        device_name=target.get('device_name'),
                        attempt_no=attempt_no,
                        status='expired_410',
                        http_status=status_code,
                        error_summary=f'Subscription expired HTTP {status_code}',
                    )
                _push_logger.info(
                    'Removed expired push subscription id=%s status=%s.',
                    target['id'],
                    status_code,
                )
            else:
                summary['failed'] += 1
                last_err_text = f'HTTP {status_code}' if status_code else type(exc).__name__
                try:
                    PushSubscription.record_delivery_failure(target['id'])
                except Exception:
                    pass
                if event_id:
                    PushNotificationEvent.record_attempt(
                        event_id,
                        subscription_id=target['id'],
                        device_name=target.get('device_name'),
                        attempt_no=attempt_no,
                        status='failed',
                        http_status=status_code,
                        error_summary=last_err_text,
                    )
                _push_logger.warning(
                    'Web Push delivery failed for subscription id=%s status=%s.',
                    target['id'],
                    status_code or 'unknown',
                )
        except Exception as exc:
            summary['failed'] += 1
            last_err_text = type(exc).__name__
            try:
                PushSubscription.record_delivery_failure(target['id'])
            except Exception:
                pass
            if event_id:
                PushNotificationEvent.record_attempt(
                    event_id,
                    subscription_id=target['id'],
                    device_name=target.get('device_name'),
                    attempt_no=attempt_no,
                    status='failed',
                    error_summary=last_err_text,
                )
            _push_logger.warning(
                'Web Push delivery error for subscription id=%s exc=%s.',
                target['id'],
                type(exc).__name__,
            )

    if event_id:
        PushNotificationEvent.finalize_delivery(
            event_id,
            attempt_no=attempt_no,
            max_attempts=max_attempts,
            accepted_count=summary['sent'],
            failed_count=summary['failed'],
            expired_count=summary['removed'],
            last_error=last_err_text,
        )
    return summary


def dispatch_claimed_push_event(event_row):
    """Process one already-claimed PushNotificationEvent row (scheduled, deferred, or retry)."""
    event_id = int(event_row['id'])
    attempt_no = int(event_row.get('attempt') or 0) + 1
    max_attempts = int(event_row.get('max_attempts') or 4)
    audience = str(event_row.get('audience_type') or 'user').strip().lower()
    if audience == 'admin':
        sub_types = [PushSubscription.TYPE_ADMIN]
    elif audience == 'all':
        sub_types = [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST, PushSubscription.TYPE_ADMIN]
    else:
        sub_types = [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST]

    actions = None
    if event_row.get('actions_json'):
        try:
            actions = json.loads(event_row['actions_json'])
        except Exception:
            actions = None

    # Create Inbox items when a scheduled user/all broadcast executes for the first time
    if audience in ('user', 'all') and event_row.get('scheduled_for') and attempt_no == 1:
        try:
            from models.notification import Notification
            Notification.create_for_users(
                event_row['title'],
                event_row['body'],
                link=event_row.get('url') or '/',
                dedupe_key=event_row.get('event_key') or f'scheduled:{event_id}',
                audience='active',
                category=event_row.get('category') or 'scheduled',
                image_url=event_row.get('image'),
            )
        except Exception as exc:
            _push_logger.warning('Scheduled user inbox creation failed (%s).', type(exc).__name__)

    return _deliver_to_targets(
        event_id,
        attempt_no,
        max_attempts,
        sub_types,
        event_row['title'],
        event_row['body'],
        url=event_row.get('url') or '/',
        tag=event_row.get('tag'),
        icon=event_row.get('icon'),
        badge=event_row.get('badge'),
        image=event_row.get('image'),
        actions=actions,
        admin_event_type=event_row.get('admin_event_type'),
        priority=event_row.get('priority') or 'normal',
        target_user_id=event_row.get('target_user_id'),
    )


def retry_push_event(event_id):
    """Safely retry a failed or deferred PushNotificationEvent, rejecting duplicates."""
    claimed = PushNotificationEvent.claim_event_by_id(event_id, allow_retry_statuses=True)
    if not claimed:
        return None
    return dispatch_claimed_push_event(claimed)


def send_push_to_subscribers(
    subscriber_types,
    title,
    body,
    *,
    url='/',
    tag=None,
    icon=None,
    badge=None,
    image=None,
    actions=None,
    renotify=None,
    extra_data=None,
    dedupe_key=None,
    scope_key='user',
    admin_event_type=None,
    priority='normal',
    category=None,
    localized=None,
):
    """Send a Web Push notification with idempotent DB event tracking & monitoring."""
    summary = {'sent': 0, 'failed': 0, 'removed': 0, 'skipped': None, 'deferred': False}
    if not is_web_push_configured():
        summary['skipped'] = 'unconfigured'
        return summary

    allowed, reason = _allow_dispatch(scope_key, dedupe_key=dedupe_key)
    if not allowed:
        summary['skipped'] = reason
        return summary

    audience_type = (
        'admin'
        if list(subscriber_types) == [PushSubscription.TYPE_ADMIN]
        else 'user'
    )
    resolved_cat = category or admin_event_type or (extra_data or {}).get('event_type') or 'system'
    max_attempts = int(getattr(Config, 'PUSH_EVENT_MAX_ATTEMPTS', 4) or 4)
    try:
        event_id, created = PushNotificationEvent.create_or_get(
            event_key=dedupe_key,
            audience_type=audience_type,
            category=resolved_cat,
            priority=priority,
            title=title,
            body=body,
            url=sanitize_target_url(url),
            tag=tag,
            icon=sanitize_notification_asset_url(icon, fallback=DEFAULT_PUSH_ICON),
            badge=sanitize_notification_asset_url(badge, fallback=DEFAULT_PUSH_BADGE),
            image=sanitize_notification_asset_url(image, fallback=None),
            actions=actions,
            admin_event_type=admin_event_type,
            max_attempts=max_attempts,
        )
    except Exception as exc:
        _push_logger.warning('Push event ledger unavailable (%s); delivering direct.', type(exc).__name__)
        event_id, created = None, True

    if dedupe_key and not created:
        summary['skipped'] = 'duplicate'
        summary['event_id'] = event_id
        return summary

    if event_id:
        claimed = PushNotificationEvent.claim_event_by_id(event_id)
        if not claimed:
            summary['skipped'] = 'duplicate'
            summary['event_id'] = event_id
            return summary

    return _deliver_to_targets(
        event_id,
        1,
        max_attempts,
        subscriber_types,
        title,
        body,
        url=url,
        tag=tag,
        icon=icon,
        badge=badge,
        image=image,
        actions=actions,
        renotify=renotify,
        extra_data=extra_data,
        admin_event_type=admin_event_type,
        priority=priority,
        localized=localized,
    )


def notify_subject_published(subject_id, subject_name, subject_code='', thumbnail_url=None):
    """Notify subscribed users (and admins) after a subject is published."""
    clean_name = _clean_text(subject_name, 100) or 'New Subject'
    clean_code = _clean_text(subject_code, 30)
    title_en, body_en = format_subject_copy(clean_name, clean_code, 'en', is_admin=False)
    adm_title_en, adm_body_en = format_subject_copy(clean_name, clean_code, 'en', is_admin=True)
    title_gu, body_gu = format_subject_copy(clean_name, clean_code, 'gu', is_admin=False)
    adm_title_gu, adm_body_gu = format_subject_copy(clean_name, clean_code, 'gu', is_admin=True)
    visuals = PUSH_EVENT_VISUALS['subject']
    image_url = sanitize_notification_asset_url(thumbnail_url, fallback=visuals['image'])

    try:
        from models.notification import Notification
        Notification.create_for_users(
            title_en,
            body_en,
            link=f'/subject/{int(subject_id)}',
            dedupe_key=f'subject:{int(subject_id)}',
            audience='active',
            category='subject',
            image_url=image_url,
            gu_title=title_gu,
            gu_message=body_gu,
        )
    except Exception as exc:
        _push_logger.warning('User in-app subject notification failed (%s).', type(exc).__name__)

    user_result = send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        title_en,
        body_en,
        url=f'/subject/{int(subject_id)}',
        tag=f'subject-{int(subject_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=image_url,
        actions=get_quick_actions('subject', 'en'),
        extra_data={'event_type': 'subject'},
        dedupe_key=f'push:user:subject:{int(subject_id)}',
        scope_key='user',
        category='subject',
        priority='normal',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('subject', 'gu')}},
    )

    try:
        AdminNotification.create_for_all_admins(
            adm_title_en,
            adm_body_en,
            link='/admin/subjects',
            dedupe_key=f'admin:subject:{int(subject_id)}',
            category='subject',
            priority='normal',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app subject notification failed (%s).', type(exc).__name__)

    send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        adm_title_en,
        adm_body_en,
        url='/admin/subjects',
        tag=f'admin-subject-{int(subject_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=image_url,
        actions=get_quick_actions('subject', 'en'),
        extra_data={'event_type': 'subject'},
        dedupe_key=f'push:admin:subject:{int(subject_id)}',
        scope_key='admin',
        admin_event_type='subject',
        category='subject',
        priority='normal',
        localized={'gu': {'title': adm_title_gu, 'body': adm_body_gu, 'actions': get_quick_actions('subject', 'gu')}},
    )
    return user_result


def notify_material_published_push(
    material_id,
    title,
    category_name='',
    subject_name='',
    thumbnail_url=None,
):
    """Notify subscribed users (and admins) after study material/notes/book publication."""
    cat_lower = str(category_name or '').strip().lower()
    visual_key = 'notes' if cat_lower == 'notes' else ('book' if cat_lower == 'book' else 'material')
    clean_title = _clean_text(title, 140) or 'New study material'
    clean_subject = _clean_text(subject_name, 60)
    push_title, body = format_material_copy(clean_title, category_name, clean_subject, 'en')
    push_title_gu, body_gu = format_material_copy(clean_title, category_name, clean_subject, 'gu')
    visuals = PUSH_EVENT_VISUALS[visual_key]
    image_url = sanitize_notification_asset_url(thumbnail_url, fallback=visuals['image'])

    user_result = send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        push_title,
        body,
        url=f'/material/{int(material_id)}',
        tag=f'material-{int(material_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=image_url,
        actions=get_quick_actions('material', 'en'),
        extra_data={'event_type': 'material'},
        dedupe_key=f'push:user:material:{int(material_id)}',
        scope_key='user',
        category=cat_lower or 'material',
        priority='normal',
        localized={'gu': {'title': push_title_gu, 'body': body_gu, 'actions': get_quick_actions('material', 'gu')}},
    )

    try:
        AdminNotification.create_for_all_admins(
            push_title,
            body,
            link='/admin/materials',
            dedupe_key=f'admin:material:{int(material_id)}',
            category='material',
            priority='normal',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app material notification failed (%s).', type(exc).__name__)

    send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        push_title,
        body,
        url='/admin/materials',
        tag=f'admin-material-{int(material_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=image_url,
        actions=get_quick_actions('material', 'en'),
        extra_data={'event_type': 'material'},
        dedupe_key=f'push:admin:material:{int(material_id)}',
        scope_key='admin',
        admin_event_type='material',
        category='material',
        priority='normal',
        localized={'gu': {'title': push_title_gu, 'body': body_gu, 'actions': get_quick_actions('material', 'gu')}},
    )
    return user_result


def notify_announcement_published_push(announcement_id, title, link='/notifications'):
    """Notify subscribed users when an important StudyHub announcement is published."""
    clean_title = _clean_text(title, 180) or 'Important StudyHub Update'
    title_en, body_en = format_announcement_copy(clean_title, 'en')
    title_gu, body_gu = format_announcement_copy(clean_title, 'gu')
    visuals = PUSH_EVENT_VISUALS['announcement']
    return send_push_to_subscribers(
        [PushSubscription.TYPE_USER, PushSubscription.TYPE_GUEST],
        title_en,
        body_en,
        url=sanitize_target_url(link or '/'),
        tag=f'announcement-{int(announcement_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('announcement', 'en'),
        extra_data={'event_type': 'announcement'},
        dedupe_key=f'push:user:announcement:{int(announcement_id)}',
        scope_key='user',
        category='announcement',
        priority='normal',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('announcement', 'gu')}},
    )


def notify_admin_user_registered(user_id, name):
    """Notify subscribed admins after a new user account is committed."""
    clean_name = _clean_text(name, 100) or 'A new student'
    title, body = format_registration_copy(clean_name, 'en')
    title_gu, body_gu = format_registration_copy(clean_name, 'gu')
    visuals = PUSH_EVENT_VISUALS['registration']

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/users',
            dedupe_key=f'admin:user_registered:{int(user_id)}',
            category='registration',
            priority='normal',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app registration notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/users',
        tag=f'admin-user-{int(user_id)}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('registration', 'en'),
        extra_data={'event_type': 'registration'},
        dedupe_key=f'push:admin:user_registered:{int(user_id)}',
        scope_key='admin',
        admin_event_type='registration',
        category='registration',
        priority='normal',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('registration', 'gu')}},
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
    clean_device = _clean_text(device_name, 80) or 'Web Browser'
    title, body = format_login_copy(clean_name, login_method, clean_device, 'en')
    title_gu, body_gu = format_login_copy(clean_name, login_method, clean_device, 'gu')
    dedupe = (
        f'admin:user_login:{uid}:{int(session_id)}'
        if session_id else f'admin:user_login:{uid}:{int(now)}'
    )
    visuals = PUSH_EVENT_VISUALS['login']

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/user-security',
            dedupe_key=dedupe,
            category='user_login',
            priority='high',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app login notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/user-security',
        tag=f'admin-login-{uid}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('user_login', 'en'),
        renotify=True,
        extra_data={'event_type': 'login'},
        dedupe_key=f'push:{dedupe}',
        scope_key='admin',
        admin_event_type='user_login',
        priority='high',
        category='user_login',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('user_login', 'gu')}},
    )


def notify_admin_new_message(message_id, sender_name, subject):
    """Notify subscribed admins when a visitor submits a contact message."""
    mid = int(message_id)
    clean_sender = _clean_text(sender_name, 70) or 'Visitor'
    clean_subject = _clean_text(subject, 120) or 'New contact inquiry'
    title, body = format_contact_copy(clean_sender, clean_subject, 'en')
    title_gu, body_gu = format_contact_copy(clean_sender, clean_subject, 'gu')
    link = f'/admin/messages/{mid}'
    visuals = PUSH_EVENT_VISUALS['contact']

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link=link,
            dedupe_key=f'admin:contact_message:{mid}',
            category='message',
            priority='normal',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app contact message notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url=link,
        tag=f'admin-message-{mid}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('contact', 'en'),
        extra_data={'event_type': 'contact'},
        dedupe_key=f'push:admin:contact_message:{mid}',
        scope_key='admin',
        admin_event_type='message',
        category='message',
        priority='normal',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('contact', 'gu')}},
    )


def notify_admin_b2_cleanup_failure(job_id, object_key, attempt, retryable=True):
    """Alert subscribed admins when a B2 deletion repeatedly fails and needs attention."""
    jid = int(job_id)
    att = int(attempt)
    title, body = format_b2_failure_copy(att, retryable=retryable, lang='en')
    title_gu, body_gu = format_b2_failure_copy(att, retryable=retryable, lang='gu')
    dedupe = f'admin:b2_failure:{jid}:{att}'
    visuals = PUSH_EVENT_VISUALS['b2_failure']

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/subjects',
            dedupe_key=dedupe,
            category='b2_failure',
            priority='high',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app B2 failure notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/subjects',
        tag=f'admin-b2-failure-{jid}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('b2_failure', 'en'),
        renotify=True,
        extra_data={'event_type': 'b2_failure'},
        dedupe_key=f'push:{dedupe}',
        scope_key='admin',
        admin_event_type='b2_failure',
        priority='high',
        category='b2_failure',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('b2_failure', 'gu')}},
    )


def notify_admin_b2_cleanup_success(deleted_count):
    """Notify subscribed admins when queued B2 deletion retries succeed."""
    count = max(1, int(deleted_count))
    title, body = format_b2_success_copy(count, 'en')
    title_gu, body_gu = format_b2_success_copy(count, 'gu')
    visuals = PUSH_EVENT_VISUALS['b2_success']

    try:
        AdminNotification.create_for_all_admins(
            title,
            body,
            link='/admin/subjects',
            dedupe_key=None,
            category='b2_success',
            priority='low',
        )
    except Exception as exc:
        _push_logger.warning('Admin in-app B2 cleanup success notification failed (%s).', type(exc).__name__)

    return send_push_to_subscribers(
        [PushSubscription.TYPE_ADMIN],
        title,
        body,
        url='/admin/subjects',
        tag='admin-b2-cleanup-success',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('b2_success', 'en'),
        extra_data={'event_type': 'b2_success'},
        dedupe_key=None,
        scope_key='admin',
        admin_event_type='b2_success',
        priority='low',
        category='b2_success',
        localized={'gu': {'title': title_gu, 'body': body_gu, 'actions': get_quick_actions('b2_success', 'gu')}},
    )
