"""Database models and schema management for Web Push subscriptions and admin notifications."""

from datetime import datetime, timedelta
import hashlib
import json

import utils.database as _db
from utils.database import (
    close_cursor,
    get_connection,
    get_cursor,
    get_readonly_connection,
    immediate_transaction,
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


def _has_column(conn, table_name, column_name):
    return _db._has_column(conn, table_name, column_name)


def _safe_add_column(conn, table_name, column_name, definition):
    if _has_table(conn, table_name) and not _has_column(conn, table_name, column_name):
        try:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")
            return True
        except Exception as exc:
            if 'duplicate column' not in str(exc).lower() and 'already exists' not in str(exc).lower():
                raise
    return False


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

    if _safe_add_column(conn, 'admin_notifications', 'category', "VARCHAR(40) NOT NULL DEFAULT 'system'"):
        changed = True
    if _safe_add_column(conn, 'admin_notifications', 'priority', "VARCHAR(16) NOT NULL DEFAULT 'normal'"):
        changed = True
    if _safe_add_column(conn, 'admin_notifications', 'push_event_id', 'INTEGER DEFAULT NULL'):
        changed = True

    if _safe_add_column(conn, 'users', 'preferred_language', "VARCHAR(8) DEFAULT 'en'"):
        changed = True
    if _has_table(conn, 'user_notifications'):
        added_inbox_ext = False
        for col, defn in (
            ('category', "VARCHAR(40) DEFAULT 'system'"),
            ('image_url', 'VARCHAR(300) DEFAULT NULL'),
            ('read_at', 'TIMESTAMP DEFAULT NULL'),
            ('is_deleted', 'INTEGER DEFAULT 0'),
            ('deleted_at', 'TIMESTAMP DEFAULT NULL'),
        ):
            if _safe_add_column(conn, 'user_notifications', col, defn):
                added_inbox_ext = True
                changed = True
        if added_inbox_ext:
            try:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_user_notifications_inbox "
                    "ON user_notifications(user_id, is_deleted, is_read, created_at DESC)"
                )
                changed = True
            except Exception:
                pass

    if _safe_add_column(conn, 'admin_push_preferences', 'notify_subject_published', 'INTEGER NOT NULL DEFAULT 1'):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'notify_material_published', 'INTEGER NOT NULL DEFAULT 1'):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'notify_b2_cleanup_failure', 'INTEGER NOT NULL DEFAULT 1'):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'notify_b2_cleanup_success', 'INTEGER NOT NULL DEFAULT 1'):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'quiet_hours_enabled', 'INTEGER NOT NULL DEFAULT 0'):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'quiet_start', "VARCHAR(5) DEFAULT '22:00'"):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'quiet_end', "VARCHAR(5) DEFAULT '07:00'"):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'timezone', "VARCHAR(64) DEFAULT 'Asia/Kolkata'"):
        changed = True
    if _safe_add_column(conn, 'admin_push_preferences', 'language', "VARCHAR(8) DEFAULT 'en'"):
        changed = True

    created_events_table = False
    if not _has_table(conn, 'push_notification_events'):
        created_events_table = True
        id_col = (
            'id INTEGER PRIMARY KEY AUTOINCREMENT'
            if dialect == 'sqlite'
            else 'id SERIAL PRIMARY KEY'
            if dialect == 'postgres'
            else 'id BIGINT AUTO_INCREMENT PRIMARY KEY'
        )
        ts_type = 'DATETIME' if dialect == 'sqlite' else 'TIMESTAMP'
        conn.execute(
            f"CREATE TABLE push_notification_events ("
            f"{id_col}, "
            "event_key VARCHAR(180) UNIQUE, "
            "audience_type VARCHAR(32) NOT NULL DEFAULT 'user', "
            "category VARCHAR(40) NOT NULL DEFAULT 'system', "
            "priority VARCHAR(16) NOT NULL DEFAULT 'normal', "
            "language VARCHAR(8) NOT NULL DEFAULT 'en', "
            "title VARCHAR(255) NOT NULL, "
            "body TEXT NOT NULL, "
            "url VARCHAR(500) NOT NULL DEFAULT '/', "
            "tag VARCHAR(80) DEFAULT NULL, "
            "icon VARCHAR(300) DEFAULT NULL, "
            "badge VARCHAR(300) DEFAULT NULL, "
            "image VARCHAR(300) DEFAULT NULL, "
            "actions_json TEXT DEFAULT NULL, "
            "admin_event_type VARCHAR(40) DEFAULT NULL, "
            "target_user_id INTEGER DEFAULT NULL, "
            "status VARCHAR(32) NOT NULL DEFAULT 'pending', "
            f"scheduled_for {ts_type} DEFAULT NULL, "
            "timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata', "
            f"next_attempt_at {ts_type} DEFAULT NULL, "
            f"claimed_at {ts_type} DEFAULT NULL, "
            "attempt INTEGER NOT NULL DEFAULT 0, "
            "max_attempts INTEGER NOT NULL DEFAULT 4, "
            "accepted_count INTEGER NOT NULL DEFAULT 0, "
            "failed_count INTEGER NOT NULL DEFAULT 0, "
            "expired_removed_count INTEGER NOT NULL DEFAULT 0, "
            "last_error VARCHAR(255) DEFAULT NULL, "
            "created_by_admin_id INTEGER DEFAULT NULL, "
            f"created_at {ts_type} DEFAULT CURRENT_TIMESTAMP, "
            f"updated_at {ts_type} DEFAULT CURRENT_TIMESTAMP, "
            f"sent_at {ts_type} DEFAULT NULL)"
        )
        for idx_stmt in (
            "CREATE INDEX IF NOT EXISTS idx_push_events_status_next ON push_notification_events(status, next_attempt_at, scheduled_for)",
            "CREATE INDEX IF NOT EXISTS idx_push_events_created ON push_notification_events(created_at DESC)",
        ):
            try:
                conn.execute(idx_stmt)
            except Exception:
                pass
        changed = True

    if (created_events_table or _has_table(conn, 'push_notification_events')) and not _has_table(conn, 'push_delivery_attempts'):
        id_col = (
            'id INTEGER PRIMARY KEY AUTOINCREMENT'
            if dialect == 'sqlite'
            else 'id SERIAL PRIMARY KEY'
            if dialect == 'postgres'
            else 'id BIGINT AUTO_INCREMENT PRIMARY KEY'
        )
        ts_type = 'DATETIME' if dialect == 'sqlite' else 'TIMESTAMP'
        conn.execute(
            f"CREATE TABLE push_delivery_attempts ("
            f"{id_col}, "
            "event_id INTEGER NOT NULL REFERENCES push_notification_events(id) ON DELETE CASCADE, "
            "subscription_id INTEGER DEFAULT NULL, "
            "device_name VARCHAR(255) DEFAULT 'Unknown Device', "
            "attempt_no INTEGER NOT NULL DEFAULT 1, "
            "status VARCHAR(32) NOT NULL, "
            "http_status INTEGER DEFAULT NULL, "
            "error_summary VARCHAR(255) DEFAULT NULL, "
            f"attempted_at {ts_type} DEFAULT CURRENT_TIMESTAMP)"
        )
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_push_attempts_event ON push_delivery_attempts(event_id, attempted_at DESC)"
            )
        except Exception:
            pass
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
    def create_for_all_admins(
        title,
        message,
        link=None,
        dedupe_key=None,
        category='system',
        priority='normal',
        push_event_id=None,
    ):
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
            clean_cat = str(category or 'system')[:40]
            clean_prio = str(priority or 'normal')[:16]
            dialect = _dialect_name()
            inserted = 0
            for admin_id in admin_ids:
                if dedupe_key:
                    if dialect == 'sqlite':
                        cursor.execute(
                            "INSERT OR IGNORE INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, category, priority, push_event_id, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (admin_id, title, message, link, dedupe_key, clean_cat, clean_prio, push_event_id, now),
                        )
                    elif dialect == 'postgres':
                        cursor.execute(
                            "INSERT INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, category, priority, push_event_id, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT (admin_id, dedupe_key) DO NOTHING",
                            (admin_id, title, message, link, dedupe_key, clean_cat, clean_prio, push_event_id, now),
                        )
                    else:
                        cursor.execute(
                            "INSERT IGNORE INTO admin_notifications "
                            "(admin_id, title, message, link, dedupe_key, category, priority, push_event_id, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (admin_id, title, message, link, dedupe_key, clean_cat, clean_prio, push_event_id, now),
                        )
                else:
                    cursor.execute(
                        "INSERT INTO admin_notifications "
                        "(admin_id, title, message, link, dedupe_key, category, priority, push_event_id, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (admin_id, title, message, link, dedupe_key, clean_cat, clean_prio, push_event_id, now),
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

    @classmethod
    def _device_state_key(cls, principal_key, device_token):
        """Return a deterministic, bounded key scoped strictly to (principal, browser device)."""
        if not principal_key or not device_token:
            return None
        dev_hash = hashlib.sha256(str(device_token).encode('utf-8')).hexdigest()[:16]
        return f"done:{str(principal_key)[:70]}:{dev_hash}"[:96]

    @classmethod
    def mark_device_completed(cls, principal_key, device_token):
        """Persist device-scoped onboarding completion without modifying other devices."""
        key = cls._device_state_key(principal_key, device_token)
        if not key:
            return None
        cls._ensure_tables()
        now = datetime.now()
        until = datetime(2099, 12, 31, 23, 59, 59)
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
    def is_device_completed(cls, principal_key, device_token):
        """Return True when this exact browser/device completed push subscription."""
        key = cls._device_state_key(principal_key, device_token)
        if not key:
            return False
        completed, _ = cls.is_dismissed(key)
        return completed

    @classmethod
    def clear_device_completed(cls, principal_key, device_token):
        """Clear device-scoped completion when the user manually disables or removes this device."""
        key = cls._device_state_key(principal_key, device_token)
        if not key:
            return
        cls.clear(key)


class AdminPushPreference:
    """Per-admin Web Push notification category, quiet hours, timezone, and language preferences."""

    TOGGLE_FIELDS = (
        'notify_registrations',
        'notify_user_logins',
        'notify_messages',
        'notify_subject_published',
        'notify_material_published',
        'notify_b2_cleanup_failure',
        'notify_b2_cleanup_success',
        'notify_b2_cleanup',
        'notify_content_updates',
    )
    FIELDS = TOGGLE_FIELDS
    EVENT_FIELD_MAP = {
        'registration': 'notify_registrations',
        'user_login': 'notify_user_logins',
        'message': 'notify_messages',
        'subject': 'notify_subject_published',
        'material': 'notify_material_published',
        'b2_failure': 'notify_b2_cleanup_failure',
        'b2_success': 'notify_b2_cleanup_success',
        'content': 'notify_content_updates',
    }

    @classmethod
    def _validate_hhmm(cls, raw, fallback):
        text = str(raw or '').strip()
        if len(text) == 5 and text[2] == ':':
            try:
                hh, mm = int(text[:2]), int(text[3:])
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    return f'{hh:02d}:{mm:02d}'
            except ValueError:
                pass
        return fallback

    @classmethod
    def _validate_timezone(cls, raw):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        candidate = str(raw or 'Asia/Kolkata').strip()[:64] or 'Asia/Kolkata'
        try:
            ZoneInfo(candidate)
            return candidate
        except (ZoneInfoNotFoundError, Exception):
            return 'Asia/Kolkata'

    @classmethod
    def defaults(cls):
        return {
            'notify_registrations': True,
            'notify_user_logins': True,
            'notify_messages': True,
            'notify_subject_published': True,
            'notify_material_published': True,
            'notify_b2_cleanup_failure': True,
            'notify_b2_cleanup_success': True,
            'notify_b2_cleanup': True,
            'notify_content_updates': True,
            'quiet_hours_enabled': False,
            'quiet_start': '22:00',
            'quiet_end': '07:00',
            'timezone': 'Asia/Kolkata',
            'language': 'en',
        }

    @classmethod
    def _row_to_dict(cls, row):
        base = cls.defaults()
        if not row:
            return base
        for field in cls.TOGGLE_FIELDS:
            if field in row and row[field] is not None:
                base[field] = bool(row[field])
        # Legacy compatibility sync if granular columns were never explicitly toggled off
        if row.get('notify_subject_published') is None:
            base['notify_subject_published'] = base['notify_content_updates']
        if row.get('notify_material_published') is None:
            base['notify_material_published'] = base['notify_content_updates']
        if row.get('notify_b2_cleanup_failure') is None:
            base['notify_b2_cleanup_failure'] = base['notify_b2_cleanup']
        if row.get('notify_b2_cleanup_success') is None:
            base['notify_b2_cleanup_success'] = base['notify_b2_cleanup']
        base['quiet_hours_enabled'] = bool(row.get('quiet_hours_enabled', 0))
        base['quiet_start'] = cls._validate_hhmm(row.get('quiet_start'), '22:00')
        base['quiet_end'] = cls._validate_hhmm(row.get('quiet_end'), '07:00')
        base['timezone'] = cls._validate_timezone(row.get('timezone'))
        lang = str(row.get('language') or 'en').strip().lower()
        base['language'] = lang if lang in ('en', 'gu') else 'en'
        return base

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
                "SELECT * FROM admin_push_preferences WHERE admin_id = ?",
                (int(admin_id),),
            )
            return cls._row_to_dict(cursor.fetchone())
        except Exception:
            return cls.defaults()
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def update_for_admin(cls, admin_id, values):
        prefs = cls.get_for_admin(admin_id)
        if isinstance(values, dict):
            for field in (
                'notify_registrations',
                'notify_user_logins',
                'notify_messages',
                'notify_subject_published',
                'notify_material_published',
                'notify_b2_cleanup_failure',
                'notify_b2_cleanup_success',
                'quiet_hours_enabled',
            ):
                if field in values:
                    prefs[field] = bool(values[field])
            # Legacy toggle fallback
            if 'notify_content_updates' in values and not (
                'notify_subject_published' in values or 'notify_material_published' in values
            ):
                val = bool(values['notify_content_updates'])
                prefs['notify_subject_published'] = val
                prefs['notify_material_published'] = val
            if 'notify_b2_cleanup' in values and not (
                'notify_b2_cleanup_failure' in values or 'notify_b2_cleanup_success' in values
            ):
                val = bool(values['notify_b2_cleanup'])
                prefs['notify_b2_cleanup_failure'] = val
                prefs['notify_b2_cleanup_success'] = val
            prefs['notify_content_updates'] = bool(
                prefs['notify_subject_published'] or prefs['notify_material_published']
            )
            prefs['notify_b2_cleanup'] = bool(
                prefs['notify_b2_cleanup_failure'] or prefs['notify_b2_cleanup_success']
            )
            if 'quiet_start' in values:
                prefs['quiet_start'] = cls._validate_hhmm(values['quiet_start'], prefs['quiet_start'])
            if 'quiet_end' in values:
                prefs['quiet_end'] = cls._validate_hhmm(values['quiet_end'], prefs['quiet_end'])
            if 'timezone' in values:
                prefs['timezone'] = cls._validate_timezone(values['timezone'])
            if 'language' in values:
                lang = str(values['language'] or 'en').strip().lower()
                prefs['language'] = lang if lang in ('en', 'gu') else prefs['language']

        now = datetime.now()
        conn = get_connection()
        cursor = None
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
            if not _has_table(conn, 'admin_push_preferences'):
                return prefs
            cursor = get_cursor(conn)
            cols = (
                'notify_registrations',
                'notify_user_logins',
                'notify_messages',
                'notify_b2_cleanup',
                'notify_content_updates',
                'notify_subject_published',
                'notify_material_published',
                'notify_b2_cleanup_failure',
                'notify_b2_cleanup_success',
                'quiet_hours_enabled',
                'quiet_start',
                'quiet_end',
                'timezone',
                'language',
            )
            vals = (
                int(prefs['notify_registrations']),
                int(prefs['notify_user_logins']),
                int(prefs['notify_messages']),
                int(prefs['notify_b2_cleanup']),
                int(prefs['notify_content_updates']),
                int(prefs['notify_subject_published']),
                int(prefs['notify_material_published']),
                int(prefs['notify_b2_cleanup_failure']),
                int(prefs['notify_b2_cleanup_success']),
                int(prefs['quiet_hours_enabled']),
                prefs['quiet_start'],
                prefs['quiet_end'],
                prefs['timezone'],
                prefs['language'],
            )
            dialect = _dialect_name()
            if dialect == 'postgres':
                set_clause = ', '.join(f'{c} = EXCLUDED.{c}' for c in cols)
                placeholders = ', '.join(['?'] * (len(cols) + 2))
                cursor.execute(
                    f"INSERT INTO admin_push_preferences (admin_id, {', '.join(cols)}, updated_at) "
                    f"VALUES ({placeholders}) "
                    f"ON CONFLICT (admin_id) DO UPDATE SET {set_clause}, updated_at = EXCLUDED.updated_at",
                    (int(admin_id), *vals, now),
                )
            else:
                cursor.execute(
                    "SELECT 1 FROM admin_push_preferences WHERE admin_id = ?",
                    (int(admin_id),),
                )
                if cursor.fetchone():
                    set_clause = ', '.join(f'{c} = ?' for c in cols)
                    cursor.execute(
                        f"UPDATE admin_push_preferences SET {set_clause}, updated_at = ? "
                        "WHERE admin_id = ?",
                        (*vals, now, int(admin_id)),
                    )
                else:
                    placeholders = ', '.join(['?'] * (len(cols) + 2))
                    cursor.execute(
                        f"INSERT INTO admin_push_preferences (admin_id, {', '.join(cols)}, updated_at) "
                        f"VALUES ({placeholders})",
                        (int(admin_id), *vals, now),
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
                f"SELECT * FROM admin_push_preferences WHERE admin_id IN ({placeholders})",
                clean_ids,
            )
            result = {aid: cls.defaults() for aid in clean_ids}
            for row in cursor.fetchall():
                aid = int(row['admin_id'])
                result[aid] = cls._row_to_dict(row)
            return result
        except Exception:
            return {aid: cls.defaults() for aid in clean_ids}
        finally:
            close_cursor(cursor)
            conn.close()


class PushNotificationEvent:
    """Durable, concurrency-safe ledger, delivery monitoring, retry, and scheduling model."""

    STATUS_SCHEDULED = 'scheduled'
    STATUS_PENDING = 'pending'
    STATUS_PROCESSING = 'processing'
    STATUS_PROVIDER_ACCEPTED = 'provider_accepted'
    STATUS_PARTIAL_FAILURE = 'partial_failure'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_DEFERRED_QUIET = 'deferred_quiet_hours'

    RETRY_BACKOFF_SECONDS = (30, 120, 600, 1800)

    @classmethod
    def _ensure_tables(cls):
        conn = get_connection()
        try:
            if ensure_push_tables(conn, _dialect_name()):
                conn.commit()
        finally:
            conn.close()

    @classmethod
    def create_or_get(
        cls,
        *,
        event_key=None,
        audience_type='user',
        category='system',
        priority='normal',
        language='en',
        title='StudyHub Update',
        body='New activity on StudyHub.',
        url='/',
        tag=None,
        icon=None,
        badge=None,
        image=None,
        actions=None,
        admin_event_type=None,
        target_user_id=None,
        status=STATUS_PENDING,
        scheduled_for=None,
        timezone_name='Asia/Kolkata',
        max_attempts=4,
        created_by_admin_id=None,
    ):
        cls._ensure_tables()
        now = datetime.now()
        clean_key = str(event_key)[:180] if event_key else None
        actions_json = json.dumps(actions[:2], ensure_ascii=False) if actions else None
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            dialect = _dialect_name()
            params = (
                clean_key,
                str(audience_type)[:32],
                str(category)[:40],
                str(priority)[:16],
                str(language)[:8],
                str(title)[:255],
                str(body),
                str(url)[:500],
                str(tag)[:80] if tag else None,
                str(icon)[:300] if icon else None,
                str(badge)[:300] if badge else None,
                str(image)[:300] if image else None,
                actions_json,
                str(admin_event_type)[:40] if admin_event_type else None,
                int(target_user_id) if target_user_id else None,
                str(status)[:32],
                scheduled_for,
                str(timezone_name or 'Asia/Kolkata')[:64],
                scheduled_for if status == cls.STATUS_SCHEDULED else now,
                int(max_attempts),
                int(created_by_admin_id) if created_by_admin_id else None,
                now,
                now,
            )
            cols_sql = (
                "event_key, audience_type, category, priority, language, title, body, "
                "url, tag, icon, badge, image, actions_json, admin_event_type, target_user_id, "
                "status, scheduled_for, timezone, next_attempt_at, max_attempts, "
                "created_by_admin_id, created_at, updated_at"
            )
            q_marks = ', '.join(['?'] * 23)
            if clean_key and dialect == 'postgres':
                cursor.execute(
                    f"INSERT INTO push_notification_events ({cols_sql}) VALUES ({q_marks}) "
                    "ON CONFLICT (event_key) DO NOTHING RETURNING id",
                    params,
                )
                row = cursor.fetchone()
                if row:
                    conn.commit()
                    return int(row['id']), True
                cursor.execute(
                    "SELECT id FROM push_notification_events WHERE event_key = ?",
                    (clean_key,),
                )
                existing = cursor.fetchone()
                conn.commit()
                return (int(existing['id']) if existing else None), False
            elif clean_key and dialect == 'sqlite':
                cursor.execute(
                    f"INSERT OR IGNORE INTO push_notification_events ({cols_sql}) VALUES ({q_marks})",
                    params,
                )
                created = cursor.rowcount > 0
                if created:
                    eid = int(cursor.lastrowid)
                    conn.commit()
                    return eid, True
                cursor.execute(
                    "SELECT id FROM push_notification_events WHERE event_key = ?",
                    (clean_key,),
                )
                existing = cursor.fetchone()
                conn.commit()
                return (int(existing['id']) if existing else None), False
            else:
                if dialect == 'postgres':
                    cursor.execute(
                        f"INSERT INTO push_notification_events ({cols_sql}) VALUES ({q_marks}) RETURNING id",
                        params,
                    )
                    eid = int(cursor.fetchone()['id'])
                else:
                    cursor.execute(
                        f"INSERT INTO push_notification_events ({cols_sql}) VALUES ({q_marks})",
                        params,
                    )
                    eid = int(cursor.lastrowid)
                conn.commit()
                return eid, True
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def claim_event_by_id(cls, event_id, lease_seconds=300, allow_retry_statuses=False):
        """Atomically claim one eligible push event so concurrent workers/retries never duplicate."""
        cls._ensure_tables()
        now = datetime.now()
        stale_before = now - timedelta(seconds=max(30, int(lease_seconds)))
        eligible = [cls.STATUS_PENDING, cls.STATUS_DEFERRED_QUIET, cls.STATUS_SCHEDULED]
        if allow_retry_statuses:
            eligible.extend([cls.STATUS_FAILED, cls.STATUS_PARTIAL_FAILURE])
        placeholders = ', '.join('?' for _ in eligible)

        with immediate_transaction() as conn:
            cursor = None
            try:
                cursor = get_cursor(conn)
                cursor.execute(
                    f"SELECT * FROM push_notification_events "
                    f"WHERE id = ? AND attempt < max_attempts "
                    f"AND (status IN ({placeholders}) "
                    f"OR (status = ? AND (claimed_at IS NULL OR claimed_at <= ?)))",
                    (int(event_id), *eligible, cls.STATUS_PROCESSING, stale_before),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                cursor.execute(
                    "UPDATE push_notification_events "
                    "SET status = ?, claimed_at = ?, updated_at = ? "
                    "WHERE id = ? AND status = ?",
                    (cls.STATUS_PROCESSING, now, now, int(event_id), row['status']),
                )
                if cursor.rowcount == 0:
                    return None
                claimed = dict(row)
                claimed['status'] = cls.STATUS_PROCESSING
                claimed['claimed_at'] = now
                return claimed
            finally:
                close_cursor(cursor)

    @classmethod
    def claim_due_batch(cls, limit=50, lease_seconds=300):
        """Claim due scheduled, quiet-hour-deferred, pending, or retryable events safely."""
        cls._ensure_tables()
        now = datetime.now()
        stale_before = now - timedelta(seconds=max(30, int(lease_seconds)))
        dialect = _dialect_name()
        claimed = []
        with immediate_transaction() as conn:
            cursor = None
            try:
                cursor = get_cursor(conn)
                skip_locked = ' FOR UPDATE SKIP LOCKED' if dialect == 'postgres' else ''
                cursor.execute(
                    "SELECT * FROM push_notification_events "
                    "WHERE attempt < max_attempts AND ("
                    "  (status = ? AND (scheduled_for IS NULL OR scheduled_for <= ?)) "
                    "  OR (status IN (?, ?, ?) AND (next_attempt_at IS NULL OR next_attempt_at <= ?)) "
                    "  OR (status = ? AND (claimed_at IS NULL OR claimed_at <= ?))"
                    ") ORDER BY created_at ASC, id ASC LIMIT ?" + skip_locked,
                    (
                        cls.STATUS_SCHEDULED, now,
                        cls.STATUS_PENDING, cls.STATUS_DEFERRED_QUIET, cls.STATUS_FAILED, now,
                        cls.STATUS_PROCESSING, stale_before,
                        int(limit),
                    ),
                )
                rows = [dict(r) for r in cursor.fetchall()]
                if len(rows) < int(limit):
                    remaining = int(limit) - len(rows)
                    existing_ids = {r['id'] for r in rows}
                    cursor.execute(
                        "SELECT * FROM push_notification_events "
                        "WHERE status = ? AND attempt < max_attempts "
                        "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                        "ORDER BY created_at ASC, id ASC LIMIT ?" + skip_locked,
                        (cls.STATUS_PARTIAL_FAILURE, now, remaining),
                    )
                    for r in cursor.fetchall():
                        if r['id'] not in existing_ids:
                            rows.append(dict(r))

                for row in rows:
                    cursor.execute(
                        "UPDATE push_notification_events "
                        "SET status = ?, claimed_at = ?, updated_at = ? "
                        "WHERE id = ?",
                        (cls.STATUS_PROCESSING, now, now, row['id']),
                    )
                    row['status'] = cls.STATUS_PROCESSING
                    row['claimed_at'] = now
                    claimed.append(row)
                return claimed
            finally:
                close_cursor(cursor)

    @classmethod
    def record_attempt(
        cls,
        event_id,
        *,
        subscription_id=None,
        device_name='Unknown Device',
        attempt_no=1,
        status='provider_accepted',
        http_status=None,
        error_summary=None,
    ):
        cls._ensure_tables()
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "INSERT INTO push_delivery_attempts "
                "(event_id, subscription_id, device_name, attempt_no, status, http_status, error_summary, attempted_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(event_id),
                    int(subscription_id) if subscription_id else None,
                    str(device_name or 'Unknown Device')[:255],
                    int(attempt_no),
                    str(status)[:32],
                    int(http_status) if http_status is not None else None,
                    str(error_summary)[:250] if error_summary else None,
                    datetime.now(),
                ),
            )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def finalize_delivery(
        cls,
        event_id,
        *,
        attempt_no,
        max_attempts,
        accepted_count,
        failed_count,
        expired_count,
        deferred_until=None,
        last_error=None,
    ):
        now = datetime.now()
        if deferred_until is not None and accepted_count == 0 and failed_count == 0:
            new_status = cls.STATUS_DEFERRED_QUIET
            next_at = deferred_until
            sent_at = None
        elif failed_count == 0:
            new_status = cls.STATUS_PROVIDER_ACCEPTED
            next_at = None
            sent_at = now
        else:
            new_status = cls.STATUS_PARTIAL_FAILURE if accepted_count > 0 else cls.STATUS_FAILED
            sent_at = now if accepted_count > 0 else None
            if attempt_no < max_attempts:
                delay = cls.RETRY_BACKOFF_SECONDS[
                    min(max(0, attempt_no - 1), len(cls.RETRY_BACKOFF_SECONDS) - 1)
                ]
                next_at = now + timedelta(seconds=delay)
            else:
                next_at = None

        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE push_notification_events "
                "SET status = ?, attempt = ?, accepted_count = accepted_count + ?, "
                "failed_count = failed_count + ?, expired_removed_count = expired_removed_count + ?, "
                "next_attempt_at = ?, claimed_at = NULL, last_error = ?, "
                "sent_at = COALESCE(sent_at, ?), updated_at = ? "
                "WHERE id = ?",
                (
                    new_status,
                    int(attempt_no),
                    int(accepted_count),
                    int(failed_count),
                    int(expired_count),
                    next_at,
                    str(last_error)[:250] if last_error else None,
                    sent_at,
                    now,
                    int(event_id),
                ),
            )
            conn.commit()
            return new_status
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def cancel_scheduled(cls, event_id):
        cls._ensure_tables()
        now = datetime.now()
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE push_notification_events "
                "SET status = ?, next_attempt_at = NULL, claimed_at = NULL, updated_at = ? "
                "WHERE id = ? AND status IN (?, ?, ?)",
                (
                    cls.STATUS_CANCELLED,
                    now,
                    int(event_id),
                    cls.STATUS_SCHEDULED,
                    cls.STATUS_DEFERRED_QUIET,
                    cls.STATUS_PENDING,
                ),
            )
            changed = cursor.rowcount > 0
            conn.commit()
            return changed
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def get_by_id(cls, event_id):
        cls._ensure_tables()
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT * FROM push_notification_events WHERE id = ?",
                (int(event_id),),
            )
            event = cursor.fetchone()
            if not event:
                return None, []
            cursor.execute(
                "SELECT id, subscription_id, device_name, attempt_no, status, http_status, error_summary, attempted_at "
                "FROM push_delivery_attempts WHERE event_id = ? ORDER BY attempted_at DESC, id DESC",
                (int(event_id),),
            )
            attempts = [dict(r) for r in cursor.fetchall()]
            return dict(event), attempts
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def list_events(
        cls,
        *,
        status='',
        category='',
        q='',
        date_from='',
        date_to='',
        page=1,
        per_page=15,
    ):
        cls._ensure_tables()
        conn = get_readonly_connection()
        cursor = None
        try:
            where = ['1 = 1']
            params = []
            if status and status != 'all':
                where.append('status = ?')
                params.append(str(status).strip())
            if category and category != 'all':
                where.append('category = ?')
                params.append(str(category).strip())
            if q and str(q).strip():
                term = f"%{str(q).strip()}%"
                where.append('(title LIKE ? OR body LIKE ? OR category LIKE ?)')
                params.extend([term, term, term])
            if date_from and str(date_from).strip():
                where.append('created_at >= ?')
                params.append(str(date_from).strip()[:10] + ' 00:00:00')
            if date_to and str(date_to).strip():
                where.append('created_at <= ?')
                params.append(str(date_to).strip()[:10] + ' 23:59:59')

            where_sql = 'WHERE ' + ' AND '.join(where)
            page = max(1, int(page))
            per_page = max(1, min(50, int(per_page)))
            offset = (page - 1) * per_page

            cursor = get_cursor(conn)
            cursor.execute(
                f"SELECT COUNT(*) AS total FROM push_notification_events {where_sql}",
                params,
            )
            total = int(cursor.fetchone()['total'])
            cursor.execute(
                f"SELECT * FROM push_notification_events {where_sql} "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            )
            items = [dict(r) for r in cursor.fetchall()]
            pages = max(1, (total + per_page - 1) // per_page)
            return {
                'items': items,
                'total': total,
                'page': page,
                'per_page': per_page,
                'pages': pages,
            }
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def get_monitoring_summary(cls):
        cls._ensure_tables()
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT "
                "COUNT(*) AS total_events, "
                "COALESCE(SUM(CASE WHEN status = 'provider_accepted' THEN 1 ELSE 0 END), 0) AS accepted_events, "
                "COALESCE(SUM(CASE WHEN status IN ('pending', 'scheduled', 'deferred_quiet_hours', 'processing') THEN 1 ELSE 0 END), 0) AS pending_events, "
                "COALESCE(SUM(CASE WHEN status IN ('failed', 'partial_failure') THEN 1 ELSE 0 END), 0) AS failed_events, "
                "COALESCE(SUM(CASE WHEN status IN ('failed', 'partial_failure') AND next_attempt_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS retry_pending, "
                "COALESCE(SUM(accepted_count), 0) AS total_accepted_deliveries, "
                "COALESCE(SUM(failed_count), 0) AS total_failed_deliveries, "
                "COALESCE(SUM(expired_removed_count), 0) AS expired_subscriptions "
                "FROM push_notification_events"
            )
            summary = dict(cursor.fetchone() or {})
            cursor.execute("SELECT COUNT(*) AS total_attempts FROM push_delivery_attempts")
            summary['total_attempts'] = int((cursor.fetchone() or {}).get('total_attempts') or 0)
            cursor.execute("SELECT COUNT(*) AS active_devices FROM push_subscriptions WHERE is_active = 1")
            summary['active_devices'] = int((cursor.fetchone() or {}).get('active_devices') or 0)
            return summary
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def process_due(cls, limit=50):
        """Dispatch all due scheduled, deferred, and retryable push events."""
        from utils.web_push import dispatch_claimed_push_event

        claimed = cls.claim_due_batch(limit=limit)
        summary = {'claimed': len(claimed), 'dispatched': 0, 'failed': 0, 'deferred': 0}
        for event_row in claimed:
            res = dispatch_claimed_push_event(event_row)
            if res.get('deferred'):
                summary['deferred'] += 1
            elif res.get('sent', 0) > 0:
                summary['dispatched'] += 1
            elif res.get('failed', 0) > 0:
                summary['failed'] += 1
        return summary
