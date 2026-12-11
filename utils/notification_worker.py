"""Background worker for the StudyHub notification queue.

The worker is a standalone process that polls the ``pending_notifications``
table for eligible jobs and calls :meth:`NotificationService.process_pending`
on each sweep.  It is **not** started automatically by the Flask application
import or by debug reloader — it must be launched as a separate process:

    Development / testing:
        python -m utils.notification_worker

    Production (recommended):
        Run in a systemd service or similar process manager:
        ExecStart=/path/to/python -m utils.notification_worker
        Restart=always

Key safety properties
---------------------
* **Safe claim**: jobs are atomically changed to ``processing`` before Gmail API delivery.
  SQLite serializes claims with ``BEGIN IMMEDIATE``; PostgreSQL uses
  ``FOR UPDATE SKIP LOCKED``.
* **Idempotent**: rows are identified by ``dedupe_key``; a duplicate attempt
  is detected by ``send_or_enqueue`` / ``_find_by_dedupe`` before delivery.
* **Bounded**: ``MAX_ATTEMPTS`` caps retries so permanently failing jobs do
  not loop forever.
* **Resilient**: a single failing job is caught inside ``process_pending``;
  the worker continues with the next batch.
* **Graceful shutdown**: ``SIGINT`` and ``SIGTERM`` cause the active sweep to
  finish, then the loop exits cleanly so the process manager can stop it.
* **No auto-start**: the worker is never imported or started by ``app.py``
  or the Flask debug reloader.
"""

import logging
import signal
import time
import threading

from config import Config
from models.push_subscription import PushNotificationEvent
from models.storage_deletion import StorageDeletionQueue
from utils import notifications as notif_mod
from utils.database import (
    _has_table,
    ensure_schema_extensions,
    get_connection,
    is_database_unavailable_error,
)
from utils.storage import get_storage
from utils.web_push import is_web_push_configured

log = logging.getLogger('studyhub.notification_worker')

# Allow graceful shutdown: when a termination signal is received, finish the
# current sweep then exit.
_shutdown = False


def _request_shutdown(signum, frame):
    """Signal handler that flips the shutdown flag."""
    global _shutdown
    _shutdown = True
    log.info('Worker shutdown requested (signal %d); will exit after current sweep.', signum)


def install_signal_handlers():
    """Attach SIGINT/SIGTERM handlers so the worker can drain gracefully."""
    signal.signal(signal.SIGINT, _request_shutdown)
    signal.signal(signal.SIGTERM, _request_shutdown)


def run_worker(poll_interval=None, max_attempts=None, once=False):
    """Run the notification worker loop.

    Args:
        poll_interval: Seconds between sweeps (default: ``Config.NOTIFICATION_POLL_INTERVAL``).
        max_attempts:  Override for ``MAX_ATTEMPTS`` passed to ``process_pending``.
        once:          When ``True``, perform exactly one sweep and exit.
                       Useful for testing and for cron-based deployment:
                       ``python -c "from utils.notification_worker import run_worker; run_worker(once=True)"``
    """
    global _shutdown
    _shutdown = False
    if poll_interval is None:
        poll_interval = Config.NOTIFICATION_POLL_INTERVAL
    poll_interval = max(1, int(poll_interval))
    if max_attempts is None:
        max_attempts = Config.NOTIFICATION_WORKER_MAX_ATTEMPTS
    max_attempts = max(1, int(max_attempts))

    queue_schema_available = True
    storage_schema_available = True
    push_schema_available = True
    has_real_conn = False
    if Config.RUN_SCHEMA_EXTENSIONS:
        if not ensure_schema_extensions():
            log.error('Notification queue schema is unavailable; worker will exit.')
            return (0, 0)
        has_real_conn = True
    else:
        conn = None
        try:
            conn = get_connection()
            queue_schema_available = _has_table(conn, 'pending_notifications')
            storage_schema_available = _has_table(conn, 'pending_storage_deletions')
            push_schema_available = _has_table(conn, 'push_notification_events')
            has_real_conn = hasattr(conn, 'cursor')
        except Exception as exc:
            if not is_database_unavailable_error(exc):
                raise
            log.error(
                'Notification queue schema is unavailable (%s); worker will exit.',
                type(exc).__name__,
            )
            return (0, 0)
        finally:
            if conn is not None:
                conn.close()

        if not (queue_schema_available or storage_schema_available or push_schema_available):
            log.error(
                'Notification queue schema is unavailable; startup schema '
                'extensions are disabled.'
            )
            return (0, 0)

    mail_configured = notif_mod.OTPManager.is_configured()
    b2_configured = get_storage().is_configured
    push_configured = is_web_push_configured()
    if (
        not mail_configured
        and not (b2_configured and storage_schema_available and has_real_conn)
        and not (push_configured and push_schema_available and has_real_conn)
    ):
        log.warning(
            'Gmail API is not configured (GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / '
            'GMAIL_REFRESH_TOKEN / GMAIL_SENDER_EMAIL missing). '
            'Worker will exit. Start with valid Gmail API credentials for delivery.',
        )
        return (0, 0)

    log.info('Notification worker started (poll_interval=%ds, max_attempts=%d).',
             poll_interval, max_attempts)

    if not once and threading.current_thread() is threading.main_thread():
        install_signal_handlers()

    processed = 0
    sent = 0
    while not _shutdown:
        try:
            if mail_configured and queue_schema_available:
                processed, sent = notif_mod.NotificationService.process_pending(
                    limit=100,
                    max_attempts=max_attempts,
                )
                if processed:
                    log.info('Worker sweep: processed=%d, sent=%d', processed, sent)
            if storage_schema_available and has_real_conn:
                b2_summary = StorageDeletionQueue.process_pending(limit=50)
                if b2_summary.get('processed'):
                    log.info(
                        'Storage cleanup sweep: processed=%d deleted=%d failed=%d exhausted=%d',
                        b2_summary['processed'],
                        b2_summary['deleted'],
                        b2_summary['failed'],
                        b2_summary['exhausted'],
                    )
            if push_configured and push_schema_available and has_real_conn:
                push_summary = PushNotificationEvent.process_due(limit=50)
                if push_summary.get('claimed'):
                    log.info(
                        'Push sweep: claimed=%d dispatched=%d failed=%d deferred=%d',
                        push_summary['claimed'],
                        push_summary['dispatched'],
                        push_summary['failed'],
                        push_summary['deferred'],
                    )
        except Exception as exc:
            # A single failed sweep must not kill the worker.
            log.error('Worker sweep encountered an error (%s); continuing.', type(exc).__name__)

        if once:
            break

        # Sleep in small increments so we can respond promptly to a
        # shutdown signal rather than blocking for the full interval.
        slept = 0
        while slept < poll_interval and not _shutdown:
            time.sleep(1)
            slept += 1

    log.info('Notification worker stopped.')
    return processed, sent


if __name__ == '__main__':
    run_worker()
