"""Server-side session management and login history strictly for Admin accounts.

This module is intentionally isolated from student/user session handling
(``models/session.py:UserSession`` and ``LoginHistory``) so normal user login,
timeouts, device restrictions, and revocation popups remain completely unchanged.

Guarantees:
- Only a SHA-256 hash of each random admin session token is persisted.
- At most one active session per admin account is permitted at a time, enforced
  transactional/atomically and backed by a partial unique index on SQLite and
  PostgreSQL.
- Inactivity expiration (180 seconds / 3 minutes) is enforced server-side.
- Genuine admin activity updates ``last_activity_at`` while background polling
  and passive requests do not extend the inactivity window.
"""

from datetime import datetime, timedelta

from models.session import generate_session_token, hash_session_token
import utils.database as _db
from utils.database import (
    close_cursor,
    get_connection,
    get_cursor,
    get_readonly_connection,
    immediate_transaction,
)
from utils.device import get_request_device_info


ADMIN_IDLE_TIMEOUT_SECONDS = 180
ADMIN_WARNING_SECONDS = 150
ADMIN_TOUCH_THROTTLE_SECONDS = 15
ADMIN_PENDING_CONFLICT_TTL_SECONDS = 300

STATUS_LABEL_ACTIVE = 'Currently Active'
STATUS_LABEL_LOGGED_OUT = 'Logged Out'
STATUS_LABEL_EXPIRED = 'Session Expired'
STATUS_LABEL_REPLACED = 'Replaced by Another Device'

_LAPTOP_MODEL_MARKERS = (
    'macbook',
    'thinkpad',
    'ideapad',
    'zenbook',
    'vivobook',
    'probook',
    'elitebook',
    'latitude',
    'inspiron',
    'xps',
    'pavilion',
    'spectre',
    'envy',
    'chromebook',
    'laptop',
    'notebook',
    'surface laptop',
    'surface book',
)


def _normalize_dt(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    text = str(value).strip().replace('T', ' ')
    if not text:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed
        except ValueError:
            continue
    return None


def classify_admin_device(request_obj, client_hints=None):
    """Collect verified admin device details without guessing unavailable models."""
    info = get_request_device_info(request_obj, client_hints=client_hints)
    device_type = info.get('device_type') or 'Unknown Device'
    device_model = info.get('device_model')
    ua_lower = (info.get('original_user_agent') or '').lower()

    # Classify as Laptop only when an explicit hardware model/hint identifies a
    # portable computer; otherwise keep truthful Desktop/Tablet/Mobile classes.
    if device_type == 'Desktop':
        model_lower = (device_model or '').lower()
        if any(marker in model_lower for marker in _LAPTOP_MODEL_MARKERS) or (
            'cros' in ua_lower and 'chromebook' in (info.get('device_name') or '').lower()
        ):
            device_type = 'Laptop'

    browser_name = info.get('browser_name') or 'Unknown Browser'
    browser_version = info.get('browser_version')
    os_label = info.get('operating_system') or 'Unknown OS'
    os_version = info.get('os_version')
    if os_version and os_version not in os_label:
        os_display = f'{os_label} ({os_version})'
    else:
        os_display = os_label

    return {
        'device_name': info.get('device_name') or 'Unknown Device',
        'device_model': device_model,
        'device_type': device_type,
        'operating_system': os_display,
        'browser_name': browser_name,
        'browser_version': browser_version,
        'original_user_agent': info.get('original_user_agent') or '',
        'hint_source': info.get('hint_source') or 'none',
    }


def ensure_admin_security_tables(conn, dialect=None):
    """Create ``admin_sessions`` and ``admin_login_history`` tables if absent."""
    if dialect is None:
        dialect = _db._dialect(conn)

    changed = False
    if not _db._has_table(conn, 'admin_sessions'):
        id_col = (
            'id INTEGER PRIMARY KEY AUTOINCREMENT'
            if dialect == 'sqlite'
            else 'id SERIAL PRIMARY KEY'
            if dialect == 'postgres'
            else 'id BIGINT AUTO_INCREMENT PRIMARY KEY'
        )
        dt_type = 'DATETIME' if dialect == 'sqlite' else 'TIMESTAMP'
        conn.execute(
            f"""CREATE TABLE admin_sessions (
                {id_col},
                admin_id INTEGER NOT NULL,
                session_token_hash VARCHAR(128) NOT NULL UNIQUE,
                device_name VARCHAR(255) DEFAULT NULL,
                device_model VARCHAR(120) DEFAULT NULL,
                device_type VARCHAR(40) DEFAULT NULL,
                operating_system VARCHAR(100) DEFAULT NULL,
                browser_name VARCHAR(80) DEFAULT NULL,
                browser_version VARCHAR(64) DEFAULT NULL,
                ip_address VARCHAR(64) DEFAULT NULL,
                created_at {dt_type} DEFAULT CURRENT_TIMESTAMP,
                last_activity_at {dt_type} DEFAULT CURRENT_TIMESTAMP,
                expires_at {dt_type} DEFAULT NULL,
                ended_at {dt_type} DEFAULT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'active',
                termination_reason VARCHAR(255) DEFAULT NULL,
                FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
            )"""
        )
        changed = True

    if not _db._has_table(conn, 'admin_login_history'):
        id_col = (
            'id INTEGER PRIMARY KEY AUTOINCREMENT'
            if dialect == 'sqlite'
            else 'id SERIAL PRIMARY KEY'
            if dialect == 'postgres'
            else 'id BIGINT AUTO_INCREMENT PRIMARY KEY'
        )
        dt_type = 'DATETIME' if dialect == 'sqlite' else 'TIMESTAMP'
        conn.execute(
            f"""CREATE TABLE admin_login_history (
                {id_col},
                admin_id INTEGER NOT NULL,
                session_id INTEGER DEFAULT NULL,
                device_name VARCHAR(255) DEFAULT NULL,
                device_model VARCHAR(120) DEFAULT NULL,
                device_type VARCHAR(40) DEFAULT NULL,
                operating_system VARCHAR(100) DEFAULT NULL,
                browser_name VARCHAR(80) DEFAULT NULL,
                browser_version VARCHAR(64) DEFAULT NULL,
                ip_address VARCHAR(64) DEFAULT NULL,
                login_at {dt_type} DEFAULT CURRENT_TIMESTAMP,
                last_activity_at {dt_type} DEFAULT CURRENT_TIMESTAMP,
                logout_at {dt_type} DEFAULT NULL,
                session_status VARCHAR(64) NOT NULL DEFAULT 'Currently Active',
                status_code VARCHAR(32) NOT NULL DEFAULT 'active',
                status_reason VARCHAR(255) DEFAULT NULL,
                FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
            )"""
        )
        changed = True

    if changed:
        for stmt in (
            'CREATE INDEX IF NOT EXISTS idx_admin_sessions_admin_status ON admin_sessions(admin_id, status)',
            'CREATE INDEX IF NOT EXISTS idx_admin_sessions_token ON admin_sessions(session_token_hash)',
            'CREATE INDEX IF NOT EXISTS idx_admin_login_history_admin_login ON admin_login_history(admin_id, login_at DESC)',
            'CREATE INDEX IF NOT EXISTS idx_admin_login_history_session ON admin_login_history(session_id)',
        ):
            try:
                conn.execute(stmt)
            except Exception:
                pass

        if dialect in ('sqlite', 'postgres'):
            try:
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_sessions_one_active "
                    "ON admin_sessions(admin_id) WHERE status = 'active'"
                )
            except Exception:
                pass

    return changed


def _ensure_tables_on_conn(conn):
    if not _db._has_table(conn, 'admin_sessions') or not _db._has_table(conn, 'admin_login_history'):
        ensure_admin_security_tables(conn)


class AdminSession:
    """Server-side single-device session manager for StudyHub administrators."""

    STATUS_ACTIVE = 'active'
    STATUS_LOGGED_OUT = 'logged_out'
    STATUS_EXPIRED = 'expired'
    STATUS_REPLACED = 'replaced'

    @staticmethod
    def _expire_stale_active_rows(conn, admin_id=None, now=None):
        """Expire any active admin session idle for >= ADMIN_IDLE_TIMEOUT_SECONDS."""
        now = now or datetime.now()
        cutoff = now - timedelta(seconds=ADMIN_IDLE_TIMEOUT_SECONDS)
        cursor = get_cursor(conn)
        if admin_id is not None:
            cursor.execute(
                "SELECT id, last_activity_at FROM admin_sessions "
                "WHERE admin_id = ? AND status = 'active'",
                (admin_id,),
            )
        else:
            cursor.execute(
                "SELECT id, last_activity_at FROM admin_sessions WHERE status = 'active'"
            )
        rows = cursor.fetchall()
        expired_ids = []
        for row in rows:
            last_act = _normalize_dt(row.get('last_activity_at'))
            if last_act is not None and last_act <= cutoff:
                expired_at = min(
                    now, last_act + timedelta(seconds=ADMIN_IDLE_TIMEOUT_SECONDS)
                )
                expired_ids.append((row['id'], expired_at))

        for sid, expired_at in expired_ids:
            cursor.execute(
                "UPDATE admin_sessions SET status = 'expired', ended_at = ?, "
                "termination_reason = COALESCE(termination_reason, 'Inactivity timeout (180s)') "
                "WHERE id = ? AND status = 'active'",
                (expired_at, sid),
            )
            cursor.execute(
                "UPDATE admin_login_history SET session_status = ?, status_code = 'expired', "
                "logout_at = COALESCE(logout_at, ?), "
                "status_reason = COALESCE(status_reason, 'Inactivity timeout (180s)') "
                "WHERE session_id = ? AND status_code = 'active'",
                (STATUS_LABEL_EXPIRED, expired_at, sid),
            )
        close_cursor(cursor)
        return len(expired_ids)

    @staticmethod
    def create_or_replace(
        admin_id,
        device_info,
        ip_address,
        *,
        replace_existing=False,
        now=None,
    ):
        """Atomically verify single-device policy and issue an admin session.

        Returns a dict containing:
        - ``conflict``: True if a non-expired active session already exists and
          ``replace_existing`` is False.
        - ``active_session``: Existing active session row when ``conflict`` is True.
        - ``session_token``: Raw random session token when login succeeds.
        - ``session_id``: Database ID of the created ``admin_sessions`` row.
        - ``history_id``: Database ID of the created ``admin_login_history`` row.
        - ``replaced_count``: Number of previous active sessions replaced.
        """
        now = now or datetime.now()
        info = device_info or {}

        with immediate_transaction() as conn:
            _ensure_tables_on_conn(conn)
            dialect = _db._dialect(conn)
            cursor = get_cursor(conn)

            if dialect in ('postgres', 'mysql'):
                cursor.execute(
                    'SELECT id FROM admins WHERE id = ? FOR UPDATE',
                    (admin_id,),
                )
                cursor.fetchone()

            AdminSession._expire_stale_active_rows(conn, admin_id=admin_id, now=now)

            cursor.execute(
                "SELECT * FROM admin_sessions WHERE admin_id = ? AND status = 'active' "
                'ORDER BY created_at DESC, id DESC',
                (admin_id,),
            )
            active_rows = cursor.fetchall()

            if active_rows and not replace_existing:
                close_cursor(cursor)
                return {
                    'conflict': True,
                    'active_session': dict(active_rows[0]),
                    'session_token': None,
                    'session_id': None,
                    'history_id': None,
                    'replaced_count': 0,
                }

            replaced_count = 0
            if active_rows and replace_existing:
                for old_row in active_rows:
                    cursor.execute(
                        "UPDATE admin_sessions SET status = 'replaced', ended_at = ?, "
                        "termination_reason = 'Replaced by Another Device' "
                        "WHERE id = ? AND status = 'active'",
                        (now, old_row['id']),
                    )
                    replaced_count += cursor.rowcount
                    cursor.execute(
                        'UPDATE admin_login_history SET session_status = ?, '
                        "status_code = 'replaced', logout_at = ?, "
                        "status_reason = 'Replaced by Another Device' "
                        "WHERE session_id = ? AND status_code = 'active'",
                        (STATUS_LABEL_REPLACED, now, old_row['id']),
                    )

            raw_token = generate_session_token()
            token_hash = hash_session_token(raw_token)
            cursor.execute(
                """INSERT INTO admin_sessions
                   (admin_id, session_token_hash, device_name, device_model,
                    device_type, operating_system, browser_name, browser_version,
                    ip_address, created_at, last_activity_at, expires_at, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'active')""",
                (
                    admin_id,
                    token_hash,
                    info.get('device_name') or 'Unknown Device',
                    info.get('device_model'),
                    info.get('device_type') or 'Unknown Device',
                    info.get('operating_system') or 'Unknown OS',
                    info.get('browser_name') or 'Unknown Browser',
                    info.get('browser_version'),
                    ip_address,
                    now,
                    now,
                ),
            )
            session_id = cursor.lastrowid

            cursor.execute(
                """INSERT INTO admin_login_history
                   (admin_id, session_id, device_name, device_model, device_type,
                    operating_system, browser_name, browser_version, ip_address,
                    login_at, last_activity_at, logout_at, session_status, status_code)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'active')""",
                (
                    admin_id,
                    session_id,
                    info.get('device_name') or 'Unknown Device',
                    info.get('device_model'),
                    info.get('device_type') or 'Unknown Device',
                    info.get('operating_system') or 'Unknown OS',
                    info.get('browser_name') or 'Unknown Browser',
                    info.get('browser_version'),
                    ip_address,
                    now,
                    now,
                    STATUS_LABEL_ACTIVE,
                ),
            )
            history_id = cursor.lastrowid

            cursor.execute(
                'UPDATE admins SET last_login = ? WHERE id = ?',
                (now, admin_id),
            )
            close_cursor(cursor)

            return {
                'conflict': False,
                'active_session': None,
                'session_token': raw_token,
                'session_id': session_id,
                'history_id': history_id,
                'replaced_count': replaced_count,
            }

    @staticmethod
    def validate_session(
        admin_id,
        raw_token,
        *,
        touch_activity=False,
        force_touch=False,
        now=None,
    ):
        """Validate the caller's admin session token server-side.

        Returns ``(session_row, status_reason)`` where ``status_reason`` is one of:
        ``'active'``, ``'expired'``, ``'replaced'``, ``'logged_out'``, ``'missing'``.
        """
        if not admin_id or not raw_token:
            return None, 'missing'

        now = now or datetime.now()
        token_hash = hash_session_token(raw_token)

        conn = get_readonly_connection()
        cursor = None
        row = None
        missing_table = False
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                'SELECT * FROM admin_sessions WHERE session_token_hash = ?',
                (token_hash,),
            )
            row = cursor.fetchone()
        except Exception:
            if not _db._has_table(conn, 'admin_sessions'):
                missing_table = True
            else:
                raise
        finally:
            if cursor is not None:
                close_cursor(cursor)
            conn.close()

        if missing_table:
            with immediate_transaction() as tx:
                _ensure_tables_on_conn(tx)
            return None, 'missing'

        if not row or row.get('admin_id') != admin_id:
            return None, 'missing'

        status = row.get('status')
        if status == AdminSession.STATUS_REPLACED:
            return dict(row), 'replaced'
        if status == AdminSession.STATUS_LOGGED_OUT:
            return dict(row), 'logged_out'
        if status == AdminSession.STATUS_EXPIRED:
            return dict(row), 'expired'
        if status != AdminSession.STATUS_ACTIVE:
            return dict(row), 'missing'

        last_activity = _normalize_dt(row.get('last_activity_at'))
        if last_activity is not None:
            idle_seconds = (now - last_activity).total_seconds()
            if idle_seconds >= ADMIN_IDLE_TIMEOUT_SECONDS:
                expired_at = min(
                    now,
                    last_activity + timedelta(seconds=ADMIN_IDLE_TIMEOUT_SECONDS),
                )
                with immediate_transaction() as tx:
                    cur = get_cursor(tx)
                    cur.execute(
                        "UPDATE admin_sessions SET status = 'expired', ended_at = ?, "
                        "termination_reason = COALESCE(termination_reason, 'Inactivity timeout (180s)') "
                        "WHERE id = ? AND status = 'active'",
                        (expired_at, row['id']),
                    )
                    cur.execute(
                        'UPDATE admin_login_history SET session_status = ?, '
                        "status_code = 'expired', logout_at = COALESCE(logout_at, ?), "
                        "status_reason = COALESCE(status_reason, 'Inactivity timeout (180s)') "
                        "WHERE session_id = ? AND status_code = 'active'",
                        (STATUS_LABEL_EXPIRED, expired_at, row['id']),
                    )
                    close_cursor(cur)
                updated = dict(row)
                updated['status'] = AdminSession.STATUS_EXPIRED
                updated['ended_at'] = expired_at
                return updated, 'expired'

            should_write = force_touch or (
                touch_activity and idle_seconds >= ADMIN_TOUCH_THROTTLE_SECONDS
            )
        else:
            should_write = bool(touch_activity or force_touch)

        if should_write:
            try:
                with immediate_transaction() as tx:
                    cur = get_cursor(tx)
                    cur.execute(
                        'UPDATE admin_sessions SET last_activity_at = ? '
                        "WHERE id = ? AND status = 'active'",
                        (now, row['id']),
                    )
                    cur.execute(
                        'UPDATE admin_login_history SET last_activity_at = ? '
                        "WHERE session_id = ? AND status_code = 'active'",
                        (now, row['id']),
                    )
                    close_cursor(cur)
                updated = dict(row)
                updated['last_activity_at'] = now
                return updated, 'active'
            except Exception:
                pass

        return dict(row), 'active'

    @staticmethod
    def mark_logged_out(admin_id, raw_token, now=None):
        """Mark the matching active admin session and its history row Logged Out."""
        if not admin_id or not raw_token:
            return False
        now = now or datetime.now()
        token_hash = hash_session_token(raw_token)
        with immediate_transaction() as conn:
            _ensure_tables_on_conn(conn)
            cur = get_cursor(conn)
            cur.execute(
                'SELECT id FROM admin_sessions '
                "WHERE admin_id = ? AND session_token_hash = ? AND status = 'active'",
                (admin_id, token_hash),
            )
            row = cur.fetchone()
            if not row:
                close_cursor(cur)
                return False
            cur.execute(
                "UPDATE admin_sessions SET status = 'logged_out', ended_at = ?, "
                "termination_reason = 'Logged out manually' WHERE id = ?",
                (now, row['id']),
            )
            cur.execute(
                'UPDATE admin_login_history SET session_status = ?, '
                "status_code = 'logged_out', logout_at = ?, "
                "status_reason = 'Logged out manually' WHERE session_id = ?",
                (STATUS_LABEL_LOGGED_OUT, now, row['id']),
            )
            close_cursor(cur)
            return True

    @staticmethod
    def has_any_session_history(admin_id):
        """Return True if the admin account has any recorded ``admin_sessions`` rows."""
        conn = get_connection()
        cursor = None
        try:
            if not _db._has_table(conn, 'admin_sessions'):
                return False
            cursor = get_cursor(conn)
            cursor.execute(
                'SELECT 1 FROM admin_sessions WHERE admin_id = ? LIMIT 1',
                (admin_id,),
            )
            return cursor.fetchone() is not None
        finally:
            if cursor is not None:
                close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_active_for_admin(admin_id):
        """Return the currently active session row (after expiring stale rows)."""
        now = datetime.now()
        with immediate_transaction() as conn:
            _ensure_tables_on_conn(conn)
            AdminSession._expire_stale_active_rows(conn, admin_id=admin_id, now=now)
            cur = get_cursor(conn)
            cur.execute(
                "SELECT * FROM admin_sessions WHERE admin_id = ? AND status = 'active' "
                'ORDER BY created_at DESC, id DESC LIMIT 1',
                (admin_id,),
            )
            row = cur.fetchone()
            close_cursor(cur)
            return dict(row) if row else None

    @staticmethod
    def count_active_for_admin(admin_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            if not _db._has_table(conn, 'admin_sessions'):
                return 0
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT COUNT(*) AS total FROM admin_sessions "
                "WHERE admin_id = ? AND status = 'active'",
                (admin_id,),
            )
            row = cursor.fetchone()
            return row['total'] if row else 0
        finally:
            if cursor is not None:
                close_cursor(cursor)
            conn.close()


class AdminLoginHistory:
    """Query helpers for the Admin Login History ledger."""

    @staticmethod
    def get_for_admin(admin_id, page=1, per_page=20, status_filter=None):
        now = datetime.now()
        with immediate_transaction() as conn:
            _ensure_tables_on_conn(conn)
            AdminSession._expire_stale_active_rows(conn, admin_id=admin_id, now=now)

        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = ['admin_id = ?']
            params = [admin_id]
            if status_filter:
                where.append('status_code = ?')
                params.append(status_filter)
            where_clause = 'WHERE ' + ' AND '.join(where)
            cursor = get_cursor(conn)
            cursor.execute(
                f'SELECT * FROM admin_login_history {where_clause} '
                'ORDER BY login_at DESC, id DESC LIMIT ? OFFSET ?',
                params + [per_page, offset],
            )
            rows = [dict(r) for r in cursor.fetchall()]
            cursor.execute(
                f'SELECT COUNT(*) AS total FROM admin_login_history {where_clause}',
                params,
            )
            total = cursor.fetchone()['total']
            return rows, total
        finally:
            if cursor is not None:
                close_cursor(cursor)
            conn.close()
