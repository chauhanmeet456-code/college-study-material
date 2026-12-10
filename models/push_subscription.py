"""Database models and schema management for Web Push subscriptions and admin notifications."""

from datetime import datetime, timedelta
import hashlib

import utils.database as _db
from utils.database import (
    close_cursor,
    get_connection,
    get_cursor,
    get_readonly_connection,
)


def _dialect_name():
    from config import Config

    if Config.USE_SQLITE:
        return 'sqlite'
    if Config.USE_POSTGRES:
        return 'postgres'
    return 'mysql'


def _has_table(conn, table_name):
    return _db._has_table(conn, table_name)


def ensure_push_tables(conn, dialect):
    """Create push_subscriptions, admin_notifications, and push_onboarding_state idempotently."""
    changed = False

    if not _has_table(conn, 'push_subscriptions'):
        if dialect == 'sqlite':
            conn.execute(
                "CREATE TABLE push_subscriptions ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "subscriber_type VARCHAR(16) NOT NULL, "
                "user_id INTEGER DEFAULT NULL, "
                "admin_id INTEGER DEFAULT NULL, "
                "guest_token_hash VARCHAR(64) DEFAULT NULL, "
                "endpoint TEXT NOT NULL, "
                "endpoint_hash VARCHAR(64) NOT NULL, "
                "p256dh VARCHAR(255) NOT NULL, "
                "auth VARCHAR(255) NOT NULL, "
                "device_name VARCHAR(255) DEFAULT 'Unknown Device', "
                "user_agent VARCHAR(512) DEFAULT '', "
                "is_active INTEGER NOT NULL DEFAULT 1, "
                "failure_count INTEGER NOT NULL DEFAULT 0, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "last_used_at DATETIME DEFAULT NULL, "
                "UNIQUE(subscriber_type, endpoint_hash), "
                "FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)"
            )
        elif dialect == 'postgres':
            user_fk = (
                " REFERENCES users(id) ON DELETE CASCADE"
                if _has_table(conn, 'users') else ""
            )
            admin_fk = (
                " REFERENCES admins(id) ON DELETE CASCADE"
                if _has_table(conn, 'admins') else ""
            )
            conn.execute(
                "CREATE TABLE push_subscriptions ("
                "id SERIAL PRIMARY KEY, "
                "subscriber_type VARCHAR(16) NOT NULL, "
                f"user_id INTEGER DEFAULT NULL{user_fk}, "
                f"admin_id INTEGER DEFAULT NULL{admin_fk}, "
                "guest_token_hash VARCHAR(64) DEFAULT NULL, "
                "endpoint TEXT NOT NULL, "
                "endpoint_hash VARCHAR(64) NOT NULL, "
                "p256dh VARCHAR(255) NOT NULL, "
                "auth VARCHAR(255) NOT NULL, "
                "device_name VARCHAR(255) DEFAULT 'Unknown Device', "
                "user_agent VARCHAR(512) DEFAULT '', "
                "is_active INTEGER NOT NULL DEFAULT 1, "
                "failure_count INTEGER NOT NULL DEFAULT 0, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "last_used_at TIMESTAMP DEFAULT NULL, "
                "UNIQUE(subscriber_type, endpoint_hash))"
            )
        else:
            conn.execute(
                "CREATE TABLE push_subscriptions ("
                "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
                "subscriber_type VARCHAR(16) NOT NULL, "
                "user_id BIGINT DEFAULT NULL, "
                "admin_id BIGINT DEFAULT NULL, "
                "guest_token_hash VARCHAR(64) DEFAULT NULL, "
                "endpoint TEXT NOT NULL, "
                "endpoint_hash VARCHAR(64) NOT NULL, "
                "p256dh VARCHAR(255) NOT NULL, "
                "auth VARCHAR(255) NOT NULL, "
                "device_name VARCHAR(255) DEFAULT 'Unknown Device', "
                "user_agent VARCHAR(512) DEFAULT '', "
                "is_active INTEGER NOT NULL DEFAULT 1, "
                "failure_count INTEGER NOT NULL DEFAULT 0, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "last_used_at TIMESTAMP DEFAULT NULL, "
                "UNIQUE KEY uq_push_sub_type_endpoint(subscriber_type, endpoint_hash))"
            )
        for idx_stmt in (
            "CREATE INDEX IF NOT EXISTS idx_push_subs_user_active ON push_subscriptions(subscriber_type, user_id, is_active)",
            "CREATE INDEX IF NOT EXISTS idx_push_subs_admin_active ON push_subscriptions(subscriber_type, admin_id, is_active)",
            "CREATE INDEX IF NOT EXISTS idx_push_subs_guest_active ON push_subscriptions(subscriber_type, guest_token_hash, is_active)",
        ):
            try:
                conn.execute(idx_stmt)
            except Exception:
                pass
        changed = True

    if _has_table(conn, 'admins') and not _has_table(conn, 'admin_notifications'):
        if dialect == 'sqlite':
            conn.execute(
                "CREATE TABLE admin_notifications ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "admin_id INTEGER NOT NULL, "
                "title VARCHAR(255) NOT NULL, "
                "message TEXT NOT NULL, "
                "link VARCHAR(500) DEFAULT NULL, "
                "dedupe_key VARCHAR(180) DEFAULT NULL, "
                "is_read INTEGER NOT NULL DEFAULT 0, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE, "
                "UNIQUE(admin_id, dedupe_key))"
            )
        elif dialect == 'postgres':
            conn.execute(
                "CREATE TABLE admin_notifications ("
                "id SERIAL PRIMARY KEY, "
                "admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE, "
                "title VARCHAR(255) NOT NULL, "
                "message TEXT NOT NULL, "
                "link VARCHAR(500) DEFAULT NULL, "
                "dedupe_key VARCHAR(180) DEFAULT NULL, "
                "is_read INTEGER NOT NULL DEFAULT 0, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "UNIQUE(admin_id, dedupe_key))"
            )
        else:
            conn.execute(
                "CREATE TABLE admin_notifications ("
                "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
                "admin_id BIGINT NOT NULL, "
                "title VARCHAR(255) NOT NULL, "
                "message TEXT NOT NULL, "
                "link VARCHAR(500) DEFAULT NULL, "
                "dedupe_key VARCHAR(180) DEFAULT NULL, "
                "is_read INTEGER NOT NULL DEFAULT 0, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "UNIQUE KEY uq_admin_notification_dedupe(admin_id, dedupe_key), "
                "FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE)"
            )
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_admin_notifications_admin_read_created "
                "ON admin_notifications(admin_id, is_read, created_at DESC)"
            )
        except Exception:
            pass
        changed = True

    if not _has_table(conn, 'push_onboarding_state'):
        if dialect == 'sqlite':
            conn.execute(
                "CREATE TABLE push_onboarding_state ("
                "principal_key VARCHAR(96) PRIMARY KEY, "
                "dismissed_until DATETIME DEFAULT NULL, "
                "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
        else:
            conn.execute(
                "CREATE TABLE push_onboarding_state ("
                "principal_key VARCHAR(96) PRIMARY KEY, "
                "dismissed_until TIMESTAMP DEFAULT NULL, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
        changed = True

    if _has_table(conn, 'admins') and not _has_table(conn, 'admin_push_preferences'):
        if dialect == 'sqlite':
            conn.execute(
                "CREATE TABLE admin_push_preferences ("
                "admin_id INTEGER PRIMARY KEY, "
                "notify_registrations INTEGER NOT NULL DEFAULT 1, "
                "notify_user_logins INTEGER NOT NULL DEFAULT 1, "
                "notify_messages INTEGER NOT NULL DEFAULT 1, "
                "notify_b2_cleanup INTEGER NOT NULL DEFAULT 1, "
                "notify_content_updates INTEGER NOT NULL DEFAULT 1, "
                "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE)"
            )
        elif dialect == 'postgres':
            conn.execute(
                "CREATE TABLE admin_push_preferences ("
                "admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE, "
                "notify_registrations INTEGER NOT NULL DEFAULT 1, "
                "notify_user_logins INTEGER NOT NULL DEFAULT 1, "
                "notify_messages INTEGER NOT NULL DEFAULT 1, "
                "notify_b2_cleanup INTEGER NOT NULL DEFAULT 1, "
                "notify_content_updates INTEGER NOT NULL DEFAULT 1, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
        else:
            conn.execute(
                "CREATE TABLE admin_push_preferences ("
                "admin_id BIGINT PRIMARY KEY, "
                "notify_registrations TINYINT NOT NULL DEFAULT 1, "
                "notify_user_logins TINYINT NOT NULL DEFAULT 1, "
                "notify_messages TINYINT NOT NULL DEFAULT 1, "
                "notify_b2_cleanup TINYINT NOT NULL DEFAULT 1, "
                "notify_content_updates TINYINT NOT NULL DEFAULT 1, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
        changed = True

    return changed


class PushSubscription:
    """Data access helpers for user, admin, and guest Web Push subscriptions."""

    TYPE_USER = 'user'
    TYPE_ADMIN = 'admin'
    TYPE_GUEST = 'guest'
    VALID_TYPES = frozenset({TYPE_USER, TYPE_ADMIN, TYPE_GUEST})

    @staticmethod
    def hash_value(raw):
        return hashlib.sha256(str(raw or '').encode('utf-8')).hexdigest()

    @classmethod
    def _ensure_tables(cls):
        conn = get_connection()
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
        finally:
            conn.close()

    @classmethod
    def upsert(
        cls,
        subscriber_type,
        endpoint,
        p256dh,
        auth,
        *,
        user_id=None,
        admin_id=None,
        guest_token=None,
        device_name='Unknown Device',
        user_agent='',
    ):
        """Create or update a subscription, scoping ownership strictly by subscriber_type."""
        if subscriber_type not in cls.VALID_TYPES:
            raise ValueError('Invalid subscriber_type')
        if subscriber_type == cls.TYPE_USER and not user_id:
            raise ValueError('user_id is required for user push subscription')
        if subscriber_type == cls.TYPE_ADMIN and not admin_id:
            raise ValueError('admin_id is required for admin push subscription')
        if subscriber_type == cls.TYPE_GUEST and not guest_token:
            raise ValueError('guest_token is required for guest push subscription')

        cls._ensure_tables()
        endpoint_hash = cls.hash_value(endpoint)
        guest_hash = cls.hash_value(guest_token) if subscriber_type == cls.TYPE_GUEST else None
        now = datetime.now()
        clean_device = str(device_name or 'Unknown Device').strip()[:255] or 'Unknown Device'
        clean_ua = str(user_agent or '').strip()[:512]

        owner_user_id = int(user_id) if subscriber_type == cls.TYPE_USER else None
        owner_admin_id = int(admin_id) if subscriber_type == cls.TYPE_ADMIN else None

        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            if subscriber_type == cls.TYPE_USER:
                cursor.execute(
                    "DELETE FROM push_subscriptions "
                    "WHERE subscriber_type = ? AND endpoint_hash = ?",
                    (cls.TYPE_GUEST, endpoint_hash),
                )

            cursor.execute(
                "SELECT id FROM push_subscriptions "
                "WHERE subscriber_type = ? AND endpoint_hash = ?",
                (subscriber_type, endpoint_hash),
            )
            existing = cursor.fetchone()
            if existing:
                cursor.execute(
                    "UPDATE push_subscriptions "
                    "SET user_id = ?, admin_id = ?, guest_token_hash = ?, "
                    "endpoint = ?, p256dh = ?, auth = ?, device_name = ?, "
                    "user_agent = ?, is_active = 1, failure_count = 0, updated_at = ? "
                    "WHERE id = ?",
                    (
                        owner_user_id,
                        owner_admin_id,
                        guest_hash,
                        endpoint,
                        p256dh,
                        auth,
                        clean_device,
                        clean_ua,
                        now,
                        existing['id'],
                    ),
                )
                conn.commit()
                return int(existing['id'])

            dialect = _dialect_name()
            if dialect == 'postgres':
                cursor.execute(
                    "INSERT INTO push_subscriptions "
                    "(subscriber_type, user_id, admin_id, guest_token_hash, "
                    "endpoint, endpoint_hash, p256dh, auth, device_name, "
                    "user_agent, is_active, failure_count, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?) "
                    "ON CONFLICT (subscriber_type, endpoint_hash) DO UPDATE SET "
                    "user_id = EXCLUDED.user_id, admin_id = EXCLUDED.admin_id, "
                    "guest_token_hash = EXCLUDED.guest_token_hash, "
                    "endpoint = EXCLUDED.endpoint, p256dh = EXCLUDED.p256dh, "
                    "auth = EXCLUDED.auth, device_name = EXCLUDED.device_name, "
                    "user_agent = EXCLUDED.user_agent, is_active = 1, "
                    "failure_count = 0, updated_at = EXCLUDED.updated_at "
                    "RETURNING id",
                    (
                        subscriber_type,
                        owner_user_id,
                        owner_admin_id,
                        guest_hash,
                        endpoint,
                        endpoint_hash,
                        p256dh,
                        auth,
                        clean_device,
                        clean_ua,
                        now,
                        now,
                    ),
                )
                row = cursor.fetchone()
                conn.commit()
                return int(row['id'])

            cursor.execute(
                "INSERT INTO push_subscriptions "
                "(subscriber_type, user_id, admin_id, guest_token_hash, "
                "endpoint, endpoint_hash, p256dh, auth, device_name, "
                "user_agent, is_active, failure_count, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)",
                (
                    subscriber_type,
                    owner_user_id,
                    owner_admin_id,
                    guest_hash,
                    endpoint,
                    endpoint_hash,
                    p256dh,
                    auth,
                    clean_device,
                    clean_ua,
                    now,
                    now,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def list_for_owner(cls, subscriber_type, *, user_id=None, admin_id=None, guest_token=None, active_only=False):
        """List push subscription device rows belonging to the given principal."""
        cls._ensure_tables()
        where = ["subscriber_type = ?"]
        params = [subscriber_type]
        if subscriber_type == cls.TYPE_USER:
            if not user_id:
                return []
            where.append("user_id = ?")
            params.append(int(user_id))
        elif subscriber_type == cls.TYPE_ADMIN:
            if not admin_id:
                return []
            where.append("admin_id = ?")
            params.append(int(admin_id))
        elif subscriber_type == cls.TYPE_GUEST:
            if not guest_token:
                return []
            where.append("guest_token_hash = ?")
            params.append(cls.hash_value(guest_token))
        else:
            return []

        if active_only:
            where.append("is_active = 1")

        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                f"SELECT id, subscriber_type, device_name, endpoint_hash, is_active, "
                f"created_at, updated_at, last_used_at "
                f"FROM push_subscriptions WHERE {' AND '.join(where)} "
                f"ORDER BY updated_at DESC, id DESC",
                params,
            )
            return [dict(r) for r in cursor.fetchall()]
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def get_active_targets(cls, subscriber_types):
        """Return active push delivery targets for the requested subscriber types."""
        types = [t for t in subscriber_types if t in cls.VALID_TYPES]
        if not types:
            return []
        cls._ensure_tables()
        placeholders = ', '.join('?' for _ in types)
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                f"SELECT ps.id, ps.subscriber_type, ps.user_id, ps.admin_id, "
                f"ps.endpoint, ps.endpoint_hash, ps.p256dh, ps.auth "
                f"FROM push_subscriptions ps "
                f"LEFT JOIN users u ON ps.subscriber_type = 'user' AND ps.user_id = u.id "
                f"WHERE ps.is_active = 1 AND ps.subscriber_type IN ({placeholders}) "
                f"AND ("
                f"  ps.subscriber_type != 'user' "
                f"  OR (u.is_active = 1 AND COALESCE(u.deleted_by_user, 0) = 0)"
                f")",
                types,
            )
            return [dict(r) for r in cursor.fetchall()]
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def remove_for_owner(cls, subscriber_type, subscription_id, *, user_id=None, admin_id=None, guest_token=None):
        """Delete a single subscription only if owned by the requesting principal."""
        cls._ensure_tables()
        where = ["id = ?", "subscriber_type = ?"]
        params = [int(subscription_id), subscriber_type]
        if subscriber_type == cls.TYPE_USER and user_id:
            where.append("user_id = ?")
            params.append(int(user_id))
        elif subscriber_type == cls.TYPE_ADMIN and admin_id:
            where.append("admin_id = ?")
            params.append(int(admin_id))
        elif subscriber_type == cls.TYPE_GUEST and guest_token:
            where.append("guest_token_hash = ?")
            params.append(cls.hash_value(guest_token))
        else:
            return False

        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                f"DELETE FROM push_subscriptions WHERE {' AND '.join(where)}",
                params,
            )
            removed = cursor.rowcount > 0
            conn.commit()
            return removed
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def disable_for_owner_endpoint(
        cls,
        subscriber_type,
        endpoint=None,
        *,
        user_id=None,
        admin_id=None,
        guest_token=None,
    ):
        """Disable matching endpoint for the owner, or all owner endpoints if omitted."""
        cls._ensure_tables()
        where = ["subscriber_type = ?"]
        params = [subscriber_type]
        if subscriber_type == cls.TYPE_USER and user_id:
            where.append("user_id = ?")
            params.append(int(user_id))
        elif subscriber_type == cls.TYPE_ADMIN and admin_id:
            where.append("admin_id = ?")
            params.append(int(admin_id))
        elif subscriber_type == cls.TYPE_GUEST and guest_token:
            where.append("guest_token_hash = ?")
            params.append(cls.hash_value(guest_token))
        else:
            return 0

        if endpoint:
            where.append("endpoint_hash = ?")
            params.append(cls.hash_value(endpoint))

        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                f"UPDATE push_subscriptions SET is_active = 0, updated_at = ? "
                f"WHERE {' AND '.join(where)}",
                [datetime.now()] + params,
            )
            changed = cursor.rowcount
            conn.commit()
            return changed
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def delete_by_id(cls, subscription_id):
        """Remove an expired or revoked subscription endpoint after push service 404/410."""
        cls._ensure_tables()
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "DELETE FROM push_subscriptions WHERE id = ?",
                (int(subscription_id),),
            )
            deleted = cursor.rowcount > 0
            conn.commit()
            return deleted
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def mark_delivery_success(cls, subscription_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            now = datetime.now()
            cursor.execute(
                "UPDATE push_subscriptions "
                "SET last_used_at = ?, updated_at = ?, failure_count = 0 "
                "WHERE id = ?",
                (now, now, int(subscription_id)),
            )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def record_delivery_failure(cls, subscription_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE push_subscriptions "
                "SET failure_count = failure_count + 1, updated_at = ? "
                "WHERE id = ?",
                (datetime.now(), int(subscription_id)),
            )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()


class AdminNotification:
    """In-app notification history strictly for StudyHub admin accounts."""

    @staticmethod
    def create_for_all_admins(title, message, link=None, dedupe_key=None):
        conn = get_connection()
        cursor = None
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
            cursor = get_cursor(conn)
            if not _has_table(conn, 'admin_notifications'):
                return 0
            cursor.execute("SELECT id FROM admins")
            admin_ids = [row['id'] for row in cursor.fetchall()]
            if not admin_ids:
                return 0
            now = datetime.now()
            dialect = _dialect_name()
            inserted = 0
            for admin_id in admin_ids:
                if dedupe_key:
                    if dialect == 'sqlite':
                        cursor.execute(
                            "INSERT OR IGNORE INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (admin_id, title, message, link, dedupe_key, now),
                        )
                    elif dialect == 'postgres':
                        cursor.execute(
                            "INSERT INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT (admin_id, dedupe_key) DO NOTHING",
                            (admin_id, title, message, link, dedupe_key, now),
                        )
                    else:
                        cursor.execute(
                            "INSERT IGNORE INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (admin_id, title, message, link, dedupe_key, now),
                        )
                else:
                    cursor.execute(
                        "INSERT INTO admin_notifications "
                        "(admin_id, title, message, link, dedupe_key, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (admin_id, title, message, link, dedupe_key, now),
                    )
                if cursor.rowcount:
                    inserted += 1
            conn.commit()
            return inserted
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_for_admin(admin_id, limit=30):
        conn = get_connection()
        cursor = None
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
            if not _has_table(conn, 'admin_notifications'):
                return [], 0
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT id, title, message, link, is_read, created_at "
                "FROM admin_notifications WHERE admin_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (int(admin_id), int(limit)),
            )
            items = [dict(r) for r in cursor.fetchall()]
            cursor.execute(
                "SELECT COUNT(*) AS count FROM admin_notifications "
                "WHERE admin_id = ? AND is_read = 0",
                (int(admin_id),),
            )
            unread_row = cursor.fetchone()
            unread = int(unread_row['count']) if unread_row else 0
            return items, unread
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def mark_read(admin_id, notification_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE admin_notifications SET is_read = 1 "
                "WHERE id = ? AND admin_id = ?",
                (int(notification_id), int(admin_id)),
            )
            updated = cursor.rowcount > 0
            conn.commit()
            return updated
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def mark_all_read(admin_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE admin_notifications SET is_read = 1 "
                "WHERE admin_id = ? AND is_read = 0",
                (int(admin_id),),
            )
            changed = cursor.rowcount
            conn.commit()
            return changed
        finally:
            close_cursor(cursor)
            conn.close()


class PushOnboardingState:
    """Server-persisted onboarding snooze state keyed per account or visitor."""

    DEFAULT_SNOOZE_DAYS = 7

    @staticmethod
    def _ensure_tables():
        conn = get_connection()
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _parse_dt(value):
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        text = str(value).strip().replace('T', ' ')
        for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        return None

    @classmethod
    def is_dismissed(cls, principal_key):
        """Return (is_dismissed_bool, dismissed_until_iso_or_none)."""
        if not principal_key:
            return False, None
        cls._ensure_tables()
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT dismissed_until FROM push_onboarding_state WHERE principal_key = ?",
                (str(principal_key)[:96],),
            )
            row = cursor.fetchone()
            if not row or not row.get('dismissed_until'):
                return False, None
            until = cls._parse_dt(row['dismissed_until'])
            if until is None:
                return False, None
            if until > datetime.now():
                return True, until.isoformat()
            return False, None
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def dismiss(cls, principal_key, days=DEFAULT_SNOOZE_DAYS):
        """Persist a multi-day onboarding snooze for this exact principal."""
        if not principal_key:
            return None
        cls._ensure_tables()
        key = str(principal_key)[:96]
        now = datetime.now()
        until = now + timedelta(days=max(1, int(days)))
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            dialect = _dialect_name()
            if dialect == 'postgres':
                cursor.execute(
                    "INSERT INTO push_onboarding_state (principal_key, dismissed_until, updated_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT (principal_key) DO UPDATE SET "
                    "dismissed_until = EXCLUDED.dismissed_until, updated_at = EXCLUDED.updated_at",
                    (key, until, now),
                )
            else:
                cursor.execute(
                    "SELECT 1 FROM push_onboarding_state WHERE principal_key = ?",
                    (key,),
                )
                if cursor.fetchone():
                    cursor.execute(
                        "UPDATE push_onboarding_state SET dismissed_until = ?, updated_at = ? "
                        "WHERE principal_key = ?",
                        (until, now, key),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO push_onboarding_state (principal_key, dismissed_until, updated_at) "
                        "VALUES (?, ?, ?)",
                        (key, until, now),
                    )
            conn.commit()
            return until.isoformat()
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def clear(cls, principal_key):
        if not principal_key:
            return
        cls._ensure_tables()
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "DELETE FROM push_onboarding_state WHERE principal_key = ?",
                (str(principal_key)[:96],),
            )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()


class AdminPushPreference:
    """Per-admin Web Push notification category preferences."""

    FIELDS = (
        'notify_registrations',
        'notify_user_logins',
        'notify_messages',
        'notify_b2_cleanup',
        'notify_content_updates',
    )
    EVENT_FIELD_MAP = {
        'registration': 'notify_registrations',
        'user_login': 'notify_user_logins',
        'message': 'notify_messages',
        'b2_failure': 'notify_b2_cleanup',
        'b2_success': 'notify_b2_cleanup',
        'content': 'notify_content_updates',
    }

    @classmethod
    def defaults(cls):
        return {field: True for field in cls.FIELDS}

    @classmethod
    def get_for_admin(cls, admin_id):
        if not admin_id:
            return cls.defaults()
        conn = get_connection()
        cursor = None
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
            if not _has_table(conn, 'admin_push_preferences'):
                return cls.defaults()
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT notify_registrations, notify_user_logins, notify_messages, "
                "notify_b2_cleanup, notify_content_updates "
                "FROM admin_push_preferences WHERE admin_id = ?",
                (int(admin_id),),
            )
            row = cursor.fetchone()
            if not row:
                return cls.defaults()
            return {field: bool(row.get(field, 1)) for field in cls.FIELDS}
        except Exception:
            return cls.defaults()
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def update_for_admin(cls, admin_id, values):
        prefs = cls.defaults()
        if isinstance(values, dict):
            for field in cls.FIELDS:
                if field in values:
                    prefs[field] = bool(values[field])
        now = datetime.now()
        conn = get_connection()
        cursor = None
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
            if not _has_table(conn, 'admin_push_preferences'):
                return prefs
            cursor = get_cursor(conn)
            dialect = _dialect_name()
            if dialect == 'postgres':
                cursor.execute(
                    "INSERT INTO admin_push_preferences "
                    "(admin_id, notify_registrations, notify_user_logins, "
                    "notify_messages, notify_b2_cleanup, notify_content_updates, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (admin_id) DO UPDATE SET "
                    "notify_registrations = EXCLUDED.notify_registrations, "
                    "notify_user_logins = EXCLUDED.notify_user_logins, "
                    "notify_messages = EXCLUDED.notify_messages, "
                    "notify_b2_cleanup = EXCLUDED.notify_b2_cleanup, "
                    "notify_content_updates = EXCLUDED.notify_content_updates, "
                    "updated_at = EXCLUDED.updated_at",
                    (
                        int(admin_id),
                        int(prefs['notify_registrations']),
                        int(prefs['notify_user_logins']),
                        int(prefs['notify_messages']),
                        int(prefs['notify_b2_cleanup']),
                        int(prefs['notify_content_updates']),
                        now,
                    ),
                )
            else:
                cursor.execute(
                    "SELECT 1 FROM admin_push_preferences WHERE admin_id = ?",
                    (int(admin_id),),
                )
                if cursor.fetchone():
                    cursor.execute(
                        "UPDATE admin_push_preferences SET "
                        "notify_registrations = ?, notify_user_logins = ?, "
                        "notify_messages = ?, notify_b2_cleanup = ?, "
                        "notify_content_updates = ?, updated_at = ? "
                        "WHERE admin_id = ?",
                        (
                            int(prefs['notify_registrations']),
                            int(prefs['notify_user_logins']),
                            int(prefs['notify_messages']),
                            int(prefs['notify_b2_cleanup']),
                            int(prefs['notify_content_updates']),
                            now,
                            int(admin_id),
                        ),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO admin_push_preferences "
                        "(admin_id, notify_registrations, notify_user_logins, "
                        "notify_messages, notify_b2_cleanup, notify_content_updates, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            int(admin_id),
                            int(prefs['notify_registrations']),
                            int(prefs['notify_user_logins']),
                            int(prefs['notify_messages']),
                            int(prefs['notify_b2_cleanup']),
                            int(prefs['notify_content_updates']),
                            now,
                        ),
                    )
            conn.commit()
            return prefs
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def get_map_for_admins(cls, admin_ids):
        clean_ids = sorted({int(aid) for aid in (admin_ids or []) if aid})
        if not clean_ids:
            return {}
        conn = get_readonly_connection()
        cursor = None
        try:
            if not _has_table(conn, 'admin_push_preferences'):
                return {aid: cls.defaults() for aid in clean_ids}
            placeholders = ', '.join('?' for _ in clean_ids)
            cursor = get_cursor(conn)
            cursor.execute(
                f"SELECT admin_id, notify_registrations, notify_user_logins, "
                f"notify_messages, notify_b2_cleanup, notify_content_updates "
                f"FROM admin_push_preferences WHERE admin_id IN ({placeholders})",
                clean_ids,
            )
            result = {aid: cls.defaults() for aid in clean_ids}
            for row in cursor.fetchall():
                aid = int(row['admin_id'])
                result[aid] = {field: bool(row.get(field, 1)) for field in cls.FIELDS}
            return result
        except Exception:
            return {aid: cls.defaults() for aid in clean_ids}
        finally:
            close_cursor(cursor)
            conn.close()
