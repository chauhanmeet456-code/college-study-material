"""Durable retry queue for private Backblaze B2 object deletion."""

from datetime import datetime, timedelta
import logging

from config import Config
import utils.database as _db
from utils.database import (
    close_cursor,
    get_connection,
    get_cursor,
    get_readonly_connection,
    immediate_transaction,
)
from utils.storage import B2_PATH_PREFIX, B2StorageError, b2_key, get_storage

_cleanup_logger = logging.getLogger('studyhub.storage_cleanup')


def ensure_storage_deletion_table(conn, dialect=None):
    """Create ``pending_storage_deletions`` idempotently without modifying existing tables."""
    if dialect is None:
        dialect = _db._dialect(conn)

    if _db._has_table(conn, 'pending_storage_deletions'):
        return False

    if dialect == 'sqlite':
        conn.execute(
            "CREATE TABLE pending_storage_deletions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "object_key VARCHAR(500) NOT NULL UNIQUE, "
            "file_path VARCHAR(500) NOT NULL, "
            "source_type VARCHAR(32) NOT NULL DEFAULT 'subject', "
            "source_id INTEGER DEFAULT NULL, "
            "status VARCHAR(20) NOT NULL DEFAULT 'pending', "
            "attempt INTEGER NOT NULL DEFAULT 0, "
            "max_attempts INTEGER NOT NULL DEFAULT 5, "
            "retryable INTEGER NOT NULL DEFAULT 1, "
            "next_attempt_at DATETIME DEFAULT NULL, "
            "claimed_at DATETIME DEFAULT NULL, "
            "last_attempt_at DATETIME DEFAULT NULL, "
            "last_error VARCHAR(255) DEFAULT NULL, "
            "failure_notified INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
        )
    elif dialect == 'postgres':
        conn.execute(
            "CREATE TABLE pending_storage_deletions ("
            "id SERIAL PRIMARY KEY, "
            "object_key VARCHAR(500) NOT NULL UNIQUE, "
            "file_path VARCHAR(500) NOT NULL, "
            "source_type VARCHAR(32) NOT NULL DEFAULT 'subject', "
            "source_id INTEGER DEFAULT NULL, "
            "status VARCHAR(20) NOT NULL DEFAULT 'pending', "
            "attempt INTEGER NOT NULL DEFAULT 0, "
            "max_attempts INTEGER NOT NULL DEFAULT 5, "
            "retryable INTEGER NOT NULL DEFAULT 1, "
            "next_attempt_at TIMESTAMP DEFAULT NULL, "
            "claimed_at TIMESTAMP DEFAULT NULL, "
            "last_attempt_at TIMESTAMP DEFAULT NULL, "
            "last_error VARCHAR(255) DEFAULT NULL, "
            "failure_notified INTEGER NOT NULL DEFAULT 0, "
            "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )
    else:
        conn.execute(
            "CREATE TABLE pending_storage_deletions ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
            "object_key VARCHAR(500) NOT NULL UNIQUE, "
            "file_path VARCHAR(500) NOT NULL, "
            "source_type VARCHAR(32) NOT NULL DEFAULT 'subject', "
            "source_id BIGINT DEFAULT NULL, "
            "status VARCHAR(20) NOT NULL DEFAULT 'pending', "
            "attempt INTEGER NOT NULL DEFAULT 0, "
            "max_attempts INTEGER NOT NULL DEFAULT 5, "
            "retryable TINYINT NOT NULL DEFAULT 1, "
            "next_attempt_at TIMESTAMP DEFAULT NULL, "
            "claimed_at TIMESTAMP DEFAULT NULL, "
            "last_attempt_at TIMESTAMP DEFAULT NULL, "
            "last_error VARCHAR(255) DEFAULT NULL, "
            "failure_notified TINYINT NOT NULL DEFAULT 0, "
            "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        )

    try:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_storage_deletions_status_next "
            "ON pending_storage_deletions(status, retryable, next_attempt_at)"
        )
    except Exception:
        pass
    return True


def _ensure_table():
    conn = get_connection()
    try:
        if ensure_storage_deletion_table(conn, _db._dialect(conn)):
            conn.commit()
    finally:
        conn.close()


def find_referenced_paths(conn, candidate_paths):
    """Return the subset of ``candidate_paths`` still referenced in ``materials`` in batches."""
    paths = sorted({p for p in (candidate_paths or []) if isinstance(p, str) and p})
    if not paths:
        return set()
    referenced = set()
    cursor = get_cursor(conn)
    try:
        for start in range(0, len(paths), 250):
            batch = paths[start:start + 250]
            placeholders = ', '.join('?' for _ in batch)
            cursor.execute(
                f"SELECT DISTINCT file_path FROM materials WHERE file_path IN ({placeholders})",
                batch,
            )
            for row in cursor.fetchall():
                if row.get('file_path'):
                    referenced.add(row['file_path'])
        return referenced
    finally:
        close_cursor(cursor)


def filter_unreferenced_b2_items(conn, candidate_paths):
    """Validate B2 paths and exclude any path still referenced by active/remaining materials."""
    b2_candidates = sorted({
        p for p in (candidate_paths or [])
        if isinstance(p, str) and p.startswith(B2_PATH_PREFIX)
    })
    if not b2_candidates:
        return [], []

    still_used = find_referenced_paths(conn, b2_candidates)
    eligible = []
    invalid_errors = []
    for path in b2_candidates:
        if path in still_used:
            continue
        try:
            key = b2_key(path)
        except B2StorageError as exc:
            _cleanup_logger.warning('Skipping invalid B2 path during cleanup queueing: %s', exc)
            invalid_errors.append(str(exc))
            continue
        if key:
            eligible.append((key, path))
    return eligible, invalid_errors


class StorageDeletionQueue:
    """Durable Backblaze B2 deletion queue with atomic claims and exponential backoff."""

    STATUS_PENDING = 'pending'
    STATUS_PROCESSING = 'processing'
    STATUS_FAILED = 'failed'
    STATUS_EXHAUSTED = 'exhausted'

    @staticmethod
    def _next_retry_at(attempt, now=None):
        base = max(1, int(getattr(Config, 'STORAGE_DELETE_RETRY_BASE_SECONDS', 60) or 60))
        maximum = max(base, int(getattr(Config, 'STORAGE_DELETE_RETRY_MAX_SECONDS', 3600) or 3600))
        delay = min(maximum, base * (2 ** max(0, int(attempt) - 1)))
        ref = now or datetime.now()
        return ref + timedelta(seconds=delay)

    @staticmethod
    def _release_stale_claims(conn, now=None):
        lease = max(30, int(getattr(Config, 'STORAGE_DELETE_LEASE_SECONDS', 300) or 300))
        cutoff = (now or datetime.now()) - timedelta(seconds=lease)
        cur = get_cursor(conn)
        try:
            cur.execute(
                "UPDATE pending_storage_deletions "
                "SET status = ?, claimed_at = NULL, updated_at = ? "
                "WHERE status = ? AND claimed_at IS NOT NULL AND claimed_at < ?",
                (
                    StorageDeletionQueue.STATUS_FAILED,
                    now or datetime.now(),
                    StorageDeletionQueue.STATUS_PROCESSING,
                    cutoff,
                ),
            )
            return cur.rowcount
        finally:
            close_cursor(cur)

    @classmethod
    def enqueue_items(cls, conn, items, source_type='subject', source_id=None, max_attempts=None):
        """Durably insert unique B2 deletion jobs on an existing transaction connection."""
        if not items:
            return []
        ensure_storage_deletion_table(conn, _db._dialect(conn))
        attempts_cap = max(
            1,
            int(max_attempts or getattr(Config, 'STORAGE_DELETE_MAX_ATTEMPTS', 5) or 5),
        )
        dialect = _db._dialect(conn)
        now = datetime.now()
        cur = get_cursor(conn)
        queued_keys = []
        try:
            for key, file_path in items:
                if not key:
                    continue
                if dialect == 'postgres':
                    cur.execute(
                        "INSERT INTO pending_storage_deletions "
                        "(object_key, file_path, source_type, source_id, status, attempt, "
                        "max_attempts, retryable, next_attempt_at, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 0, ?, 1, NULL, ?, ?) "
                        "ON CONFLICT (object_key) DO NOTHING",
                        (
                            key[:500],
                            file_path[:500],
                            source_type[:32],
                            int(source_id) if source_id is not None else None,
                            cls.STATUS_PENDING,
                            attempts_cap,
                            now,
                            now,
                        ),
                    )
                elif dialect == 'sqlite':
                    cur.execute(
                        "INSERT OR IGNORE INTO pending_storage_deletions "
                        "(object_key, file_path, source_type, source_id, status, attempt, "
                        "max_attempts, retryable, next_attempt_at, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 0, ?, 1, NULL, ?, ?)",
                        (
                            key[:500],
                            file_path[:500],
                            source_type[:32],
                            int(source_id) if source_id is not None else None,
                            cls.STATUS_PENDING,
                            attempts_cap,
                            now,
                            now,
                        ),
                    )
                else:
                    cur.execute(
                        "INSERT IGNORE INTO pending_storage_deletions "
                        "(object_key, file_path, source_type, source_id, status, attempt, "
                        "max_attempts, retryable, next_attempt_at, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 0, ?, 1, NULL, ?, ?)",
                        (
                            key[:500],
                            file_path[:500],
                            source_type[:32],
                            int(source_id) if source_id is not None else None,
                            cls.STATUS_PENDING,
                            attempts_cap,
                            now,
                            now,
                        ),
                    )
                queued_keys.append(key)
        finally:
            close_cursor(cur)
        return queued_keys

    @classmethod
    def _claim_next(cls, object_keys=None, force_due=False):
        now = datetime.now()
        with immediate_transaction() as conn:
            if ensure_storage_deletion_table(conn, _db._dialect(conn)):
                pass
            cls._release_stale_claims(conn, now=now)
            dialect = _db._dialect(conn)
            where = [
                "status IN (?, ?)",
                "retryable = 1",
                "attempt < max_attempts",
            ]
            params = [cls.STATUS_PENDING, cls.STATUS_FAILED]
            if not force_due:
                where.append("(next_attempt_at IS NULL OR next_attempt_at <= ?)")
                params.append(now)

            if object_keys:
                keys = [k for k in object_keys if k]
                if not keys:
                    return None
                placeholders = ', '.join('?' for _ in keys)
                where.append(f"object_key IN ({placeholders})")
                params.extend(keys)

            query = (
                "SELECT id, object_key, file_path, source_type, source_id, "
                "attempt, max_attempts, failure_notified "
                f"FROM pending_storage_deletions WHERE {' AND '.join(where)} "
                "ORDER BY created_at ASC, id ASC LIMIT 1"
            )
            if dialect == 'postgres':
                query += " FOR UPDATE SKIP LOCKED"
            elif dialect == 'mysql':
                query += " FOR UPDATE"

            cur = get_cursor(conn)
            try:
                cur.execute(query, params)
                row = cur.fetchone()
                if not row:
                    return None
                row = dict(row)
                cur.execute(
                    "UPDATE pending_storage_deletions "
                    "SET status = ?, claimed_at = ?, last_attempt_at = ?, "
                    "attempt = attempt + 1, updated_at = ? "
                    "WHERE id = ?",
                    (cls.STATUS_PROCESSING, now, now, now, row['id']),
                )
                row['attempt'] = int(row.get('attempt') or 0) + 1
                return row
            finally:
                close_cursor(cur)

    @classmethod
    def _is_still_referenced(cls, file_path):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT COUNT(*) AS count FROM materials WHERE file_path = ?",
                (file_path,),
            )
            row = cursor.fetchone()
            return bool(row and row.get('count'))
        finally:
            close_cursor(cursor)
            conn.close()

    @classmethod
    def _delete_queue_row(cls, job_id):
        with immediate_transaction() as conn:
            cur = get_cursor(conn)
            try:
                cur.execute(
                    "DELETE FROM pending_storage_deletions WHERE id = ? AND status = ?",
                    (int(job_id), cls.STATUS_PROCESSING),
                )
            finally:
                close_cursor(cur)

    @classmethod
    def _record_failure(cls, row, error_message):
        now = datetime.now()
        attempt = int(row.get('attempt') or 1)
        max_attempts = int(row.get('max_attempts') or 5)
        retryable = attempt < max_attempts
        status = cls.STATUS_FAILED if retryable else cls.STATUS_EXHAUSTED
        next_attempt = cls._next_retry_at(attempt, now=now) if retryable else None
        already_notified = bool(row.get('failure_notified'))
        should_notify_admin = (not already_notified) and (attempt >= 2 or not retryable)
        clean_error = str(error_message or 'B2 deletion failed')[:255]

        with immediate_transaction() as conn:
            cur = get_cursor(conn)
            try:
                cur.execute(
                    "UPDATE pending_storage_deletions "
                    "SET status = ?, retryable = ?, next_attempt_at = ?, "
                    "claimed_at = NULL, last_error = ?, failure_notified = ?, "
                    "updated_at = ? "
                    "WHERE id = ? AND status = ?",
                    (
                        status,
                        int(retryable),
                        next_attempt,
                        clean_error,
                        int(already_notified or should_notify_admin),
                        now,
                        int(row['id']),
                        cls.STATUS_PROCESSING,
                    ),
                )
            finally:
                close_cursor(cur)

        if should_notify_admin:
            try:
                from utils.web_push import notify_admin_b2_cleanup_failure
                notify_admin_b2_cleanup_failure(
                    row['id'], row['object_key'], attempt, retryable=retryable
                )
            except Exception:
                pass
        return retryable

    @classmethod
    def reset_for_manual_retry(cls):
        """Make failed/exhausted rows immediately eligible when an Admin triggers manual retry."""
        _ensure_table()
        now = datetime.now()
        with immediate_transaction() as conn:
            cur = get_cursor(conn)
            try:
                cur.execute(
                    "UPDATE pending_storage_deletions "
                    "SET status = ?, retryable = 1, "
                    "max_attempts = CASE WHEN attempt >= max_attempts THEN attempt + 2 ELSE max_attempts END, "
                    "next_attempt_at = NULL, updated_at = ? "
                    "WHERE status IN (?, ?)",
                    (
                        cls.STATUS_PENDING,
                        now,
                        cls.STATUS_FAILED,
                        cls.STATUS_EXHAUSTED,
                    ),
                )
                return cur.rowcount
            finally:
                close_cursor(cur)

    @classmethod
    def process_pending(cls, limit=50, object_keys=None, force_due=False):
        """Claim and execute eligible B2 deletion jobs safely across concurrent workers."""
        _ensure_table()
        summary = {
            'processed': 0,
            'deleted': 0,
            'retried_deleted': 0,
            'failed': 0,
            'exhausted': 0,
            'skipped_referenced': 0,
            'errors': [],
        }

        storage = get_storage()
        batch_limit = max(1, int(limit or 50))
        while summary['processed'] < batch_limit:
            job = cls._claim_next(object_keys=object_keys, force_due=force_due)
            if not job:
                break

            summary['processed'] += 1
            if cls._is_still_referenced(job['file_path']):
                cls._delete_queue_row(job['id'])
                summary['skipped_referenced'] += 1
                _cleanup_logger.info(
                    'Skipped queued B2 delete for still-referenced file key=%s.',
                    job['object_key'],
                )
                continue

            try:
                storage.delete_object_versions(job['object_key'])
                cls._delete_queue_row(job['id'])
                summary['deleted'] += 1
                if int(job.get('attempt') or 1) > 1 or force_due:
                    summary['retried_deleted'] += 1
                _cleanup_logger.info(
                    'Deleted B2 object versions cleanly key=%s attempt=%s.',
                    job['object_key'],
                    job['attempt'],
                )
            except Exception as exc:
                _cleanup_logger.warning(
                    'B2 deletion failed for key=%s attempt=%s err=%s',
                    job['object_key'],
                    job['attempt'],
                    str(exc),
                )
                retryable = cls._record_failure(job, str(exc))
                if retryable:
                    summary['failed'] += 1
                else:
                    summary['exhausted'] += 1
                summary['errors'].append(str(exc))

        if summary['retried_deleted'] > 0:
            try:
                from utils.web_push import notify_admin_b2_cleanup_success
                notify_admin_b2_cleanup_success(summary['retried_deleted'])
            except Exception:
                pass
        return summary

    @classmethod
    def get_status_summary(cls, limit=25):
        """Return read-only summary counts and recent unresolved cleanup jobs for Admin UI."""
        empty = {
            'pending_count': 0,
            'processing_count': 0,
            'failed_count': 0,
            'exhausted_count': 0,
            'total_unresolved': 0,
            'jobs': [],
        }
        conn = get_readonly_connection()
        cursor = None
        try:
            if not _db._has_table(conn, 'pending_storage_deletions'):
                return empty
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT status, COUNT(*) AS total "
                "FROM pending_storage_deletions GROUP BY status"
            )
            counts = {row['status']: int(row['total']) for row in cursor.fetchall()}
            cursor.execute(
                "SELECT id, object_key, source_type, source_id, status, attempt, "
                "max_attempts, next_attempt_at, last_error, created_at, updated_at "
                "FROM pending_storage_deletions "
                "ORDER BY updated_at DESC, id DESC LIMIT ?",
                (int(limit),),
            )
            jobs = [dict(r) for r in cursor.fetchall()]
            pending = counts.get(cls.STATUS_PENDING, 0)
            processing = counts.get(cls.STATUS_PROCESSING, 0)
            failed = counts.get(cls.STATUS_FAILED, 0)
            exhausted = counts.get(cls.STATUS_EXHAUSTED, 0)
            return {
                'pending_count': pending,
                'processing_count': processing,
                'failed_count': failed,
                'exhausted_count': exhausted,
                'total_unresolved': pending + processing + failed + exhausted,
                'jobs': jobs,
            }
        except Exception:
            return empty
        finally:
            close_cursor(cursor)
            conn.close()
