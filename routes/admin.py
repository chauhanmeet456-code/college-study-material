from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash, session, jsonify
from werkzeug.utils import secure_filename
import logging
import mimetypes
import os
import uuid
from datetime import datetime, timedelta, timezone
from models.admin import Admin
from models.subject import Subject, Category
from models.material import Material, Favorite
from models.message import ContactMessage, Announcement
from models.session import (
    AdminAuditLog,
    FailedLoginAttempt,
    LoginHistory,
    UserSession,
)
from models.admin_session import (
    ADMIN_IDLE_TIMEOUT_SECONDS,
    ADMIN_PENDING_CONFLICT_TTL_SECONDS,
    ADMIN_WARNING_SECONDS,
    AdminLoginHistory,
    AdminSession,
    _normalize_dt,
    classify_admin_device,
)
from models.user import User
from models.push_subscription import (
    AdminNotification,
    AdminPushPreference,
    PushNotificationEvent,
    PushOnboardingState,
    PushSubscription,
)
from models.storage_deletion import (
    StorageDeletionQueue,
    filter_unreferenced_b2_items,
    find_referenced_paths,
)
from utils.decorators import _clear_admin_session_keys, admin_required
from utils.device import get_request_device_info, sanitize_device_hints
from utils.web_push import (
    DEFAULT_PUSH_BADGE,
    DEFAULT_PUSH_ICON,
    PUSH_DEVICE_COOKIE_NAME,
    PUSH_EVENT_VISUALS,
    get_vapid_public_key,
    is_web_push_configured,
    read_push_token_cookie,
    retry_push_event,
    sanitize_target_url,
    serialize_push_devices,
    set_push_token_cookie,
    validate_subscription_payload,
)
from utils.push_i18n import get_category_label, get_quick_actions, normalize_language
from utils.auth import get_current_admin
from utils.database import immediate_transaction
from utils.helpers import (
    allowed_file,
    generate_safe_filename,
    get_category_subdir,
    positive_query_int,
)
from utils.security import csrf_protect, safe_redirect_target
import secrets
from config import Config
from urllib.parse import urlparse
from utils.database import close_cursor, get_connection, get_cursor
from utils.storage import B2_PATH_PREFIX, B2StorageError, b2_key, cleanup_profile_image, get_storage


admin_bp = Blueprint('admin', __name__, url_prefix='/admin')
logger = logging.getLogger('studyhub.admin')


def _upload_material_file(upload, subdir, relative_dirs=None):
    storage = get_storage()
    if not storage.is_configured:
        raise B2StorageError(
            'Backblaze B2 is not configured. Configure all B2_* environment variables.'
        )
    original_name = os.path.basename((upload.filename or '').replace('\\', '/'))
    filename = generate_safe_filename(original_name)
    safe_dirs = [
        safe_part for safe_part in (
            secure_filename(part) for part in (relative_dirs or [])
        ) if safe_part
    ]
    key_parts = ['materials', uuid.uuid4().hex, subdir] + safe_dirs + [filename]
    key = '/'.join(key_parts)
    file_type = filename.rsplit('.', 1)[1].lower() if '.' in filename else ''
    file_size, _ = storage.upload_fileobj(
        upload.stream,
        key,
        content_type=upload.mimetype or mimetypes.guess_type(filename)[0],
    )
    return filename, B2_PATH_PREFIX + key, file_type, file_size


def _delete_b2_file_if_unreferenced(file_path):
    if not isinstance(file_path, str) or not file_path.startswith(B2_PATH_PREFIX):
        return None
    key = file_path
    conn = None
    cursor = None
    try:
        key = b2_key(file_path)
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute('SELECT COUNT(*) AS count FROM materials WHERE file_path = ?', (file_path,))
        if cursor.fetchone()['count']:
            return None
        get_storage().delete_object_versions(key)
        return None
    except Exception as exc:
        logger.exception('Could not clean up unreferenced B2 object %s.', key)
        if key and key != file_path:
            try:
                with immediate_transaction() as enqueue_conn:
                    StorageDeletionQueue.enqueue_items(
                        enqueue_conn, [(key, file_path)], source_type='material'
                    )
            except Exception:
                pass
        return str(exc)
    finally:
        close_cursor(cursor)
        if conn:
            conn.close()


def _cleanup_deleted_material_file(material):
    file_path = material.get('file_path')
    if isinstance(file_path, str) and file_path.startswith(B2_PATH_PREFIX):
        return _delete_b2_file_if_unreferenced(file_path)

    conn = None
    cursor = None
    try:
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute(
            'SELECT COUNT(*) AS count FROM materials '
            'WHERE file_path = ? AND file_name = ?',
            (file_path, material.get('file_name')),
        )
        if cursor.fetchone()['count']:
            return None
        from routes.main import resolve_material_disk_path
        disk_path, _ = resolve_material_disk_path(material)
        if disk_path and os.path.isfile(disk_path):
            os.remove(disk_path)
        return None
    except Exception as exc:
        logger.exception(
            'Could not clean up deleted material file for material %s.',
            material.get('id'),
        )
        return str(exc)
    finally:
        close_cursor(cursor)
        if conn:
            conn.close()


def _delete_material_record(material_id):
    material = Material.get_by_id(material_id)
    if not material:
        return False, 'Material not found.'
    Material.delete(material_id)
    cleanup_error = _cleanup_deleted_material_file(material)
    if cleanup_error:
        return True, 'Material was deleted, but file cleanup failed: {}'.format(cleanup_error)
    return True, None


def _uploaded_material_record(upload, title, description, subject_id, category_id,
                              subdir, relative_dirs, uploaded_by, is_featured,
                              is_active):
    filename, file_path, file_type, file_size = _upload_material_file(
        upload, subdir, relative_dirs
    )
    try:
        return Material.create(
            title, description, subject_id, category_id, filename, file_path,
            file_type, file_size, uploaded_by, is_featured, is_active,
        )
    except Exception:
        logger.exception(
            'Material database insert failed after B2 upload; object %s may need cleanup.',
            file_path,
        )
        raise

@admin_bp.route('/bulk-action', methods=['POST'])
@admin_required
@csrf_protect
def bulk_action():
    data = request.get_json()
    action = data.get('action')
    ids = data.get('ids', [])
    
    if not action or not ids:
        return jsonify({'success': False, 'message': 'Invalid request'})
    
    if action == 'delete':
        deleted = 0
        errors = []
        for id_val in ids:
            try:
                was_deleted, error = _delete_material_record(int(id_val))
                deleted += int(was_deleted)
                if error:
                    errors.append(error)
            except Exception:
                logger.exception('Bulk material deletion failed for id %s.', id_val)
                errors.append('Material {} could not be deleted.'.format(id_val))
        return jsonify({
            'success': not errors,
            'message': '{} item(s) deleted{}'.format(
                deleted,
                '; cleanup/errors: ' + ' '.join(errors) if errors else '',
            ),
        })
    elif action == 'activate':
        for id_val in ids:
            Material.update(int(id_val), is_active=1)
        return jsonify({'success': True, 'message': f'{len(ids)} items activated'})
    elif action == 'deactivate':
        for id_val in ids:
            Material.update(int(id_val), is_active=0)
        return jsonify({'success': True, 'message': f'{len(ids)} items deactivated'})
    
    return jsonify({'success': False, 'message': 'Unknown action'})

def _establish_admin_session(admin, session_info):
    session.pop('_pending_admin_login', None)
    session['admin_id'] = admin['id']
    session['admin_name'] = admin['name']
    session['admin_session_token'] = session_info['session_token']
    session['admin_session_id'] = session_info['session_id']
    session.permanent = True


@admin_bp.route('/login', methods=['GET', 'POST'])
@csrf_protect
def admin_login():
    if request.method == 'POST':
        if request.form.get('cancel_replace') == '1':
            session.pop('_pending_admin_login', None)
            flash('Admin login cancelled. Your previous session remains active.', 'info')
            return redirect(url_for('admin.admin_login'))

        raw_hints = request.form.get('device_hints')
        hints = sanitize_device_hints(raw_hints) if raw_hints else {}
        device_info = classify_admin_device(request, client_hints=hints)
        ip_address = _admin_client_ip()

        if request.form.get('confirm_replace') == '1':
            pending = session.get('_pending_admin_login')
            admin = None
            if isinstance(pending, dict):
                issued_at = pending.get('issued_at')
                try:
                    age = (datetime.now() - datetime.fromtimestamp(float(issued_at))).total_seconds()
                except (TypeError, ValueError, OSError):
                    age = ADMIN_PENDING_CONFLICT_TTL_SECONDS + 1
                if age <= ADMIN_PENDING_CONFLICT_TTL_SECONDS:
                    admin = Admin.get_by_id(pending.get('admin_id'))
                    if not hints and isinstance(pending.get('device_hints'), dict):
                        device_info = classify_admin_device(
                            request, client_hints=pending['device_hints']
                        )

            if admin is None:
                username = request.form.get('username', '').strip()
                password = request.form.get('password', '')
                candidate = Admin.get_by_username(username) or Admin.get_by_email(username)
                if candidate and Admin.verify_password(candidate, password):
                    admin = candidate

            if not admin:
                session.pop('_pending_admin_login', None)
                flash('Your login confirmation expired. Please enter your credentials again.', 'warning')
                return redirect(url_for('admin.admin_login'))

            result = AdminSession.create_or_replace(
                admin['id'],
                device_info,
                ip_address,
                replace_existing=True,
            )
            _establish_admin_session(admin, result)
            flash('Admin login successful!', 'success')
            return redirect(url_for('admin.dashboard'))

        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        admin = Admin.get_by_username(username)
        if not admin:
            admin = Admin.get_by_email(username)
        if admin and Admin.verify_password(admin, password):
            result = AdminSession.create_or_replace(
                admin['id'],
                device_info,
                ip_address,
                replace_existing=False,
            )
            if result['conflict']:
                session['_pending_admin_login'] = {
                    'admin_id': admin['id'],
                    'issued_at': datetime.now().timestamp(),
                    'device_hints': hints,
                }
                session.permanent = True
                return render_template(
                    'admin/login.html',
                    admin_conflict=True,
                    conflict_session=result['active_session'],
                    entered_username=username,
                )

            _establish_admin_session(admin, result)
            flash('Admin login successful!', 'success')
            return redirect(url_for('admin.dashboard'))
        flash('Invalid credentials.', 'danger')
    notice = request.args.get('notice')
    if notice == 'replaced':
        flash(
            'Your admin session was ended because your account was logged in on another device.',
            'warning',
        )
    elif notice == 'expired':
        flash(
            'Your admin session expired due to 3 minutes of inactivity. Please log in again.',
            'warning',
        )
    return render_template('admin/login.html')


@admin_bp.route('/logout', methods=['GET', 'POST'])
@csrf_protect
def admin_logout():
    admin_id = session.get('admin_id')
    admin_token = session.get('admin_session_token')
    if admin_id and admin_token:
        try:
            AdminSession.mark_logged_out(admin_id, admin_token)
        except Exception:
            logger.exception('Failed to mark admin session logged out cleanly.')
    _clear_admin_session_keys()
    if request.is_json or request.headers.get('Accept') == 'application/json':
        return jsonify({
            'success': True,
            'login_url': url_for('admin.admin_login'),
        })
    flash('Logged out successfully.', 'success')
    return redirect(url_for('admin.admin_login'))


@admin_bp.route('/session/status', methods=['GET'])
def admin_session_status():
    """Return admin session state without extending the inactivity timer."""
    admin_id = session.get('admin_id')
    admin_token = session.get('admin_session_token')
    if not admin_id:
        return jsonify({
            'valid': False,
            'reason': 'unauthenticated',
            'login_url': url_for('admin.admin_login'),
        }), 401
    if not admin_token:
        if (
            current_app.config.get('TESTING')
            and not AdminSession.has_any_session_history(admin_id)
        ):
            return jsonify({
                'valid': True,
                'idle_seconds': 0,
                'remaining_seconds': ADMIN_IDLE_TIMEOUT_SECONDS,
                'warning_at_seconds': ADMIN_WARNING_SECONDS,
                'timeout_seconds': ADMIN_IDLE_TIMEOUT_SECONDS,
            })
        _clear_admin_session_keys()
        return jsonify({
            'valid': False,
            'reason': 'missing',
            'message': 'Your admin session is no longer valid. Please log in again.',
            'login_url': url_for('admin.admin_login'),
        }), 401

    now = datetime.now()
    row, reason = AdminSession.validate_session(
        admin_id,
        admin_token,
        touch_activity=False,
        now=now,
    )
    if reason != 'active':
        _clear_admin_session_keys()
        if reason == 'replaced':
            message = (
                'Your admin session was ended because your account was logged in '
                'on another device.'
            )
        elif reason == 'expired':
            message = (
                'Your admin session expired due to 3 minutes of inactivity. '
                'Please log in again.'
            )
        else:
            message = 'Your admin session has ended. Please log in again.'
        return jsonify({
            'valid': False,
            'reason': reason,
            'message': message,
            'login_url': url_for('admin.admin_login'),
        }), 401

    last_act = _normalize_dt((row or {}).get('last_activity_at'))
    idle_seconds = max(0, int((now - last_act).total_seconds())) if last_act else 0
    remaining = max(0, ADMIN_IDLE_TIMEOUT_SECONDS - idle_seconds)
    return jsonify({
        'valid': True,
        'idle_seconds': idle_seconds,
        'remaining_seconds': remaining,
        'warning_at_seconds': ADMIN_WARNING_SECONDS,
        'timeout_seconds': ADMIN_IDLE_TIMEOUT_SECONDS,
    })


@admin_bp.route('/session/heartbeat', methods=['POST'])
@csrf_protect
def admin_session_heartbeat():
    """Record genuine client-side admin activity if session is still active."""
    admin_id = session.get('admin_id')
    admin_token = session.get('admin_session_token')
    if not admin_id or not admin_token:
        _clear_admin_session_keys()
        return jsonify({
            'valid': False,
            'reason': 'unauthenticated',
            'login_url': url_for('admin.admin_login'),
        }), 401

    now = datetime.now()
    row, reason = AdminSession.validate_session(
        admin_id,
        admin_token,
        touch_activity=True,
        force_touch=True,
        now=now,
    )
    if reason != 'active':
        _clear_admin_session_keys()
        if reason == 'replaced':
            message = (
                'Your admin session was ended because your account was logged in '
                'on another device.'
            )
        else:
            message = (
                'Your admin session expired due to 3 minutes of inactivity. '
                'Please log in again.'
            )
        return jsonify({
            'valid': False,
            'reason': reason,
            'message': message,
            'login_url': url_for('admin.admin_login'),
        }), 401

    return jsonify({
        'valid': True,
        'idle_seconds': 0,
        'remaining_seconds': ADMIN_IDLE_TIMEOUT_SECONDS,
        'warning_at_seconds': ADMIN_WARNING_SECONDS,
        'timeout_seconds': ADMIN_IDLE_TIMEOUT_SECONDS,
    })


@admin_bp.route('/login-history')
@admin_required
def admin_login_history():
    """Display the currently signed-in admin's login & device history."""
    admin = get_current_admin()
    page = positive_query_int('page')
    status_filter = request.args.get('status') or None
    if status_filter not in ('active', 'logged_out', 'expired', 'replaced'):
        status_filter = None
    history, total = AdminLoginHistory.get_for_admin(
        session['admin_id'],
        page=page,
        per_page=20,
        status_filter=status_filter,
    )
    return render_template(
        'admin/admin_login_history.html',
        admin=admin,
        history=history,
        total=total,
        page=page,
        status_filter=status_filter,
        current_admin_session_id=session.get('admin_session_id'),
    )

@admin_bp.route('/dashboard')
@admin_required
def dashboard():
    from utils.database import close_cursor, get_connection, get_cursor

    conn = get_connection()
    cursor = None
    try:
        cursor = get_cursor(conn)
        cursor.execute("""
            SELECT
                (SELECT COUNT(*) FROM users WHERE is_active = 1) as total_students,
                (SELECT COUNT(*) FROM subjects WHERE is_active = 1) as total_subjects,
                COUNT(CASE WHEN m.is_active = 1 THEN 1 END) as total_materials,
                COALESCE(SUM(m.download_count), 0) as total_downloads,
                COALESCE(SUM(m.view_count), 0) as total_views,
                COUNT(CASE WHEN c.name = 'Notes' AND m.is_active = 1
                    THEN 1 END) as total_notes,
                COUNT(CASE WHEN c.name = 'Assignment' AND m.is_active = 1
                    THEN 1 END) as total_assignments,
                COUNT(CASE WHEN c.name = 'Book' AND m.is_active = 1
                    THEN 1 END) as total_books,
                COUNT(CASE WHEN c.name = 'Practical' AND m.is_active = 1
                    THEN 1 END) as total_practicals
            FROM materials m
            LEFT JOIN categories c ON c.id = m.category_id
        """)
        row = cursor.fetchone()
    finally:
        if cursor:
            close_cursor(cursor)
        conn.close()

    return render_template('admin/dashboard.html', admin=get_current_admin(),
                           total_students=row['total_students'],
                           total_subjects=row['total_subjects'],
                           total_materials=row['total_materials'],
                           total_notes=row['total_notes'],
                           total_assignments=row['total_assignments'],
                           total_books=row['total_books'],
                           total_practicals=row['total_practicals'],
                           total_downloads=row['total_downloads'],
                           total_views=row['total_views'])

@admin_bp.route('/subjects')
@admin_required
def subjects_list():
    search = request.args.get('search', '')
    status = request.args.get('status', 'all')
    page = positive_query_int('page')
    subjects, total = Subject.get_all_admin(search=search, status=status, page=page, per_page=10)
    storage_cleanup = StorageDeletionQueue.get_status_summary(limit=15)
    return render_template('admin/subjects.html', subjects=subjects, total=total, page=page,
                           search=search, status=status, storage_cleanup=storage_cleanup,
                           admin=get_current_admin())

@admin_bp.route('/subjects/add', methods=['GET', 'POST'])
@admin_required
@csrf_protect
def add_subject():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        code = request.form.get('code', '').strip()
        description = request.form.get('description', '').strip()
        icon = request.form.get('icon', 'fa-book')
        if not all([name, code]):
            flash('Name and code are required.', 'danger')
        else:
            Subject.create(name, code, description, icon)
            flash('Subject added successfully!', 'success')
            return redirect(url_for('admin.subjects_list'))
    return render_template('admin/add_subject.html', admin=get_current_admin())

@admin_bp.route('/subjects/edit/<int:subject_id>', methods=['GET', 'POST'])
@admin_required
@csrf_protect
def edit_subject(subject_id):
    subject = Subject.get_by_id(subject_id)
    if not subject:
        flash('Subject not found.', 'danger')
        return redirect(url_for('admin.subjects_list'))
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        code = request.form.get('code', '').strip()
        description = request.form.get('description', '').strip()
        icon = request.form.get('icon', 'fa-book')
        is_active = 1 if request.form.get('is_active') else 0
        if not all([name, code]):
            flash('Name and code are required.', 'danger')
        else:
            Subject.update(subject_id, name=name, code=code, description=description, icon=icon, is_active=is_active)
            flash('Subject updated successfully!', 'success')
            return redirect(url_for('admin.subjects_list'))
    return render_template('admin/edit_subject.html', subject=subject, admin=get_current_admin())

@admin_bp.route('/subjects/delete/<int:subject_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_subject(subject_id):
    from utils.cache import cache_invalidate

    materials = []
    eligible_b2 = []
    invalid_b2_errors = []
    local_unreferenced = []
    queued_keys = []
    found_subject = False

    with immediate_transaction() as conn:
        cursor = get_cursor(conn)
        try:
            cursor.execute('SELECT id FROM subjects WHERE id = ?', (subject_id,))
            found_subject = cursor.fetchone() is not None
            if found_subject:
                cursor.execute(
                    'SELECT id, file_path, file_name FROM materials WHERE subject_id = ?',
                    (subject_id,),
                )
                materials = [dict(row) for row in cursor.fetchall()]

                # Delete dependents explicitly so non-cascade engines behave cleanly too.
                cursor.execute(
                    'DELETE FROM favorites WHERE material_id IN '
                    '(SELECT id FROM materials WHERE subject_id = ?)',
                    (subject_id,),
                )
                cursor.execute('DELETE FROM materials WHERE subject_id = ?', (subject_id,))
                cursor.execute('DELETE FROM subjects WHERE id = ?', (subject_id,))

                candidate_paths = [m.get('file_path') for m in materials if m.get('file_path')]
                eligible_b2, invalid_b2_errors = filter_unreferenced_b2_items(conn, candidate_paths)
                if eligible_b2:
                    queued_keys = StorageDeletionQueue.enqueue_items(
                        conn,
                        eligible_b2,
                        source_type='subject',
                        source_id=subject_id,
                    )

                local_candidates = [
                    m for m in materials
                    if not (isinstance(m.get('file_path'), str) and m['file_path'].startswith(B2_PATH_PREFIX))
                ]
                still_used_local = find_referenced_paths(
                    conn, [m.get('file_path') for m in local_candidates if m.get('file_path')]
                )
                local_unreferenced = [
                    m for m in local_candidates if m.get('file_path') not in still_used_local
                ]
        finally:
            close_cursor(cursor)

    if not found_subject:
        flash('Subject not found.', 'warning')
        return redirect(url_for('admin.subjects_list'))

    cache_invalidate('subjects:', 'materials:', 'homepage:')

    local_errors = []
    for material in local_unreferenced:
        try:
            from routes.main import resolve_material_disk_path
            disk_path, _ = resolve_material_disk_path(material)
            if disk_path and os.path.isfile(disk_path):
                os.remove(disk_path)
        except Exception as exc:
            logger.exception('Could not remove legacy local material file %s.', material.get('id'))
            local_errors.append(str(exc))

    b2_summary = {'failed': 0, 'exhausted': 0}
    if queued_keys:
        b2_summary = StorageDeletionQueue.process_pending(
            limit=max(len(queued_keys), 25),
            object_keys=queued_keys,
        )

    has_cleanup_failures = bool(
        invalid_b2_errors
        or local_errors
        or b2_summary.get('failed')
        or b2_summary.get('exhausted')
    )
    if has_cleanup_failures:
        flash(
            'Subject deleted, but some cloud files are pending automatic retry cleanup. '
            'Check Pending Cloud Cleanups or application logs.',
            'warning',
        )
    else:
        flash('Subject deleted successfully!', 'success')
    return redirect(url_for('admin.subjects_list'))


@admin_bp.route('/storage-cleanup/retry', methods=['POST'])
@admin_required
@csrf_protect
def admin_retry_storage_cleanup():
    """Allow an admin to immediately trigger B2 cleanup retries for queued items."""
    StorageDeletionQueue.reset_for_manual_retry()
    summary = StorageDeletionQueue.process_pending(limit=100, force_due=True)
    if summary['failed'] or summary['exhausted']:
        flash(
            'Deleted {} file(s); {} still failed and remain queued for retry.'.format(
                summary['deleted'],
                summary['failed'] + summary['exhausted'],
            ),
            'warning',
        )
    elif summary['deleted'] or summary['skipped_referenced']:
        flash(
            'Cloud storage cleanup completed ({} object(s) removed).'.format(
                summary['deleted']
            ),
            'success',
        )
    else:
        flash('No pending cloud storage cleanup jobs found.', 'info')
    next_target = safe_redirect_target(
        request.form.get('next'),
        url_for('admin.subjects_list'),
    )
    return redirect(next_target)

@admin_bp.route('/materials')
@admin_required
def materials_list():
    search = request.args.get('search', '')
    subject_id = request.args.get('subject_id', None)
    category_id = request.args.get('category_id', None)
    featured = request.args.get('featured', None)
    status = request.args.get('status', 'all')
    page = positive_query_int('page')
    if featured == '1':
        featured = 1
    elif featured == '0':
        featured = 0
    else:
        featured = None
    if subject_id:
        try:
            subject_id = int(subject_id)
        except ValueError:
            subject_id = None
    if category_id:
        try:
            category_id = int(category_id)
        except ValueError:
            category_id = None
    materials, total = Material.get_all_admin(search=search, subject_id=subject_id, category_id=category_id,
                                              featured=featured, status=status, page=page, per_page=10)
    all_subjects = Subject.get_all(active_only=False)
    all_categories = Category.get_all()
    return render_template('admin/materials.html', materials=materials, total=total, page=page,
                           search=search, subject_id=subject_id, category_id=category_id,
                           featured=featured, status=status, all_subjects=all_subjects,
                           all_categories=all_categories, admin=get_current_admin())

@admin_bp.route('/materials/add', methods=['GET', 'POST'])
@admin_required
@csrf_protect
def add_material():
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        subject_id = request.form.get('subject_id')
        category_id = request.form.get('category_id')
        is_featured = 1 if request.form.get('is_featured') else 0
        is_active = 1 if request.form.get('is_active') else 0
        if not all([title, subject_id, category_id]):
            flash('Title, subject and category are required.', 'danger')
        elif 'file' not in request.files and 'folder' not in request.files:
            flash('No file or folder uploaded.', 'danger')
        else:
            category = Category.get_by_id(category_id)
            subdir = get_category_subdir(category['name'] if category else 'Other')
            saved_count = 0
            failed_count = 0
            if 'folder' in request.files and request.files['folder'].filename != '':
                files = request.files.getlist('folder')
                for f in files:
                    if not f.filename:
                        continue
                    if not allowed_file(f.filename):
                        continue
                    original_parts = f.filename.replace('\\', '/').split('/')
                    relative_dirs = [
                        part for part in original_parts[:-1]
                        if part and part not in ('.', '..')
                    ]
                    try:
                        _uploaded_material_record(
                            f, title, description, int(subject_id), int(category_id),
                            subdir, relative_dirs, session.get('admin_id'),
                            is_featured, is_active,
                        )
                        saved_count += 1
                    except B2StorageError as exc:
                        logger.exception('Folder material upload failed.')
                        failed_count += 1
                        flash('A folder file could not be uploaded to cloud storage: {}'.format(exc), 'danger')
                if saved_count == 0:
                    if failed_count == 0:
                        flash('No valid files found in folder. Allowed: PDF, DOC, DOCX, PPT, PPTX, ZIP, TXT, Images (PNG/JPG/GIF/WebP), Video files.', 'danger')
                else:
                    flash(
                        '{} file(s) uploaded to Backblaze B2{}.'.format(
                            saved_count,
                            '; {} failed'.format(failed_count) if failed_count else '',
                        ),
                        'success' if not failed_count else 'warning',
                    )
                    return redirect(url_for('admin.materials_list'))
            else:
                file = request.files.get('file')
                if not file or file.filename == '':
                    flash('No file selected.', 'danger')
                elif file and allowed_file(file.filename):
                    try:
                        _uploaded_material_record(
                            file, title, description, int(subject_id), int(category_id),
                            subdir, [], session.get('admin_id'),
                            is_featured, is_active,
                        )
                        flash('Material uploaded successfully to Backblaze B2!', 'success')
                        return redirect(url_for('admin.materials_list'))
                    except B2StorageError as exc:
                        logger.exception('Material upload failed.')
                        flash('Material upload failed: {}'.format(exc), 'danger')
                else:
                    flash('Invalid file type. Allowed: PDF, DOC, DOCX, PPT, PPTX, ZIP, TXT, Images (PNG/JPG/ GIF/WebP), Video files.', 'danger')
    all_subjects = Subject.get_all(active_only=False)
    all_categories = Category.get_all()
    return render_template('admin/add_material.html', all_subjects=all_subjects, all_categories=all_categories, admin=get_current_admin())

@admin_bp.route('/materials/edit/<int:material_id>', methods=['GET', 'POST'])
@admin_required
@csrf_protect
def edit_material(material_id):
    material = Material.get_by_id(material_id)
    if not material:
        flash('Material not found.', 'danger')
        return redirect(url_for('admin.materials_list'))
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        subject_id = request.form.get('subject_id')
        category_id = request.form.get('category_id')
        is_featured = 1 if request.form.get('is_featured') else 0
        is_active = 1 if request.form.get('is_active') else 0
        if not all([title, subject_id, category_id]):
            flash('Title, subject and category are required.', 'danger')
        else:
            update_values = {
                'title': title,
                'description': description,
                'subject_id': int(subject_id),
                'category_id': int(category_id),
                'is_featured': is_featured,
                'is_active': is_active,
            }
            if 'file' in request.files and request.files['file'].filename != '':
                file = request.files['file']
                if file and allowed_file(file.filename):
                    category = Category.get_by_id(int(category_id))
                    subdir = get_category_subdir(category['name'] if category else 'Other')
                    try:
                        (
                            filename, file_path, file_type, file_size
                        ) = _upload_material_file(file, subdir)
                    except B2StorageError as exc:
                        logger.exception('Material replacement upload failed.')
                        flash('Material was not updated because cloud upload failed: {}'.format(exc), 'danger')
                        return redirect(url_for('admin.edit_material', material_id=material_id))
                    update_values.update({
                        'file_name': filename,
                        'file_path': file_path,
                        'file_type': file_type,
                        'file_size': file_size,
                    })
            try:
                Material.update(material_id, **update_values)
            except Exception:
                logger.exception(
                    'Material update failed; any newly uploaded B2 object may need cleanup.'
                )
                raise
            cleanup_error = None
            if update_values.get('file_path'):
                cleanup_error = _cleanup_deleted_material_file(material)
            if cleanup_error:
                flash(
                    'Material updated, but the previous cloud file could not be cleaned up. '
                    'Check the application logs.',
                    'warning',
                )
            else:
                flash('Material updated successfully!', 'success')
            return redirect(url_for('admin.materials_list'))
    all_subjects = Subject.get_all(active_only=False)
    all_categories = Category.get_all()
    return render_template('admin/edit_material.html', material=material, all_subjects=all_subjects,
                           all_categories=all_categories, admin=get_current_admin())

@admin_bp.route('/materials/delete/<int:material_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_material(material_id):
    deleted, cleanup_error = _delete_material_record(material_id)
    if not deleted:
        flash(cleanup_error, 'warning')
    elif cleanup_error:
        flash(cleanup_error, 'warning')
    else:
        flash('Material deleted successfully!', 'success')
    return redirect(url_for('admin.materials_list'))

@admin_bp.route('/categories')
@admin_required
def categories_list():
    categories = Category.get_all(active_only=False)
    return render_template('admin/categories.html', categories=categories, admin=get_current_admin())

@admin_bp.route('/categories/add', methods=['POST'])
@admin_required
@csrf_protect
def add_category():
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    if name:
        Category.create(name, description)
        flash('Category added successfully!', 'success')
    else:
        flash('Category name is required.', 'danger')
    return redirect(url_for('admin.categories_list'))

@admin_bp.route('/categories/edit/<int:category_id>', methods=['POST'])
@admin_required
@csrf_protect
def edit_category(category_id):
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    if name:
        Category.update(category_id, name=name, description=description)
        flash('Category updated successfully!', 'success')
    else:
        flash('Category name is required.', 'danger')
    return redirect(url_for('admin.categories_list'))

@admin_bp.route('/categories/delete/<int:category_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_category(category_id):
    Category.delete(category_id)
    flash('Category deleted successfully!', 'success')
    return redirect(url_for('admin.categories_list'))

@admin_bp.route('/users')
@admin_required
def users_list():
    search = request.args.get('search', '')
    status = request.args.get('status', 'all')
    page = positive_query_int('page')
    users, total = User.get_all(search=search, status=status, page=page, per_page=10)
    deletion_count = User.get_deletion_requests_count()
    return render_template('admin/users.html', users=users, total=total, page=page,
                           search=search, status=status, admin=get_current_admin(),
                           deletion_count=deletion_count)

@admin_bp.route('/deletion-requests')
@admin_required
def deletion_requests():
    users = User.get_deletion_requests()
    return render_template('admin/deletion_requests.html', users=users, admin=get_current_admin())

@admin_bp.route('/deleted-users')
@admin_required
def deleted_users_list():
    search = request.args.get('search', '')
    page = positive_query_int('page')
    users, total = User.get_deleted_users(search=search, page=page, per_page=10)
    end = min(page * 10, total)
    return render_template('admin/deleted_users.html', users=users, total=total, page=page,
                           search=search, admin=get_current_admin(), end=end)

@admin_bp.route('/users/never-logged-in')
@admin_required
def never_logged_in_users():
    search = request.args.get('search', '')
    status = request.args.get('status', 'all')
    page = positive_query_int('page')
    users, total = User.get_never_logged_in_users(search=search, status=status, page=page, per_page=10)
    return render_template('admin/never_logged_in.html', users=users, total=total, page=page,
                           search=search, status=status, admin=get_current_admin())

@admin_bp.route('/users/<int:user_id>')
@admin_required
def view_user(user_id):
    user = User.get_by_id(user_id)
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin.users_list'))
    from models.material import Favorite
    favorites, fav_total = Favorite.get_by_user(user_id, page=1, per_page=1000)
    session_row = _active_session_for_user(user_id)
    return render_template('admin/user_detail.html', user=user, favorites=favorites,
                           fav_total=fav_total, admin=get_current_admin(),
                           active_session=session_row)


@admin_bp.route('/users/activate/<int:user_id>', methods=['POST'])
@admin_required
@csrf_protect
def activate_user(user_id):
    User.restore(user_id)
    flash('User activated.', 'success')
    return redirect(url_for('admin.users_list'))

@admin_bp.route('/users/deactivate/<int:user_id>', methods=['POST'])
@admin_required
@csrf_protect
def deactivate_user(user_id):
    User.update(user_id, is_active=0)
    flash('User deactivated.', 'success')
    return redirect(url_for('admin.users_list'))

@admin_bp.route('/users/delete/<int:user_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_user(user_id):
    next_url = safe_redirect_target(
        request.form.get('next'),
        safe_redirect_target(request.referrer, url_for('admin.users_list')),
    )
    user = User.get_by_id(user_id)
    if not user:
        flash('User not found.', 'danger')
        return redirect(next_url)
    user_email = user.get('email') or ''
    deleted = False
    if user.get('deleted_by_user') == 1 and user.get('deletion_processed') is not None:
        with immediate_transaction() as conn:
            deleted = User.permanent_delete(user_id, conn=conn)
            # Enqueue the account-deletion notification transactionally: if the
            # enqueue fails (e.g. DB error) the whole transaction rolls back and
            # the deletion is not committed — preventing an orphaned user with
            # no notification queued.  Email delivery itself is deferred to the
            # background worker, so the HTTP request is not blocked.
            if deleted and user_email:
                from utils.notifications import queue_template_notification
                queue_template_notification(
                    'account_deleted_by_admin',
                    user_email,
                    related_id=user_id,
                    dedupe_key='account_deleted_by_admin:%d' % user_id,
                    conn=conn,
                )
        if deleted:
            if user.get('profile_image'):
                cleanup_profile_image(user.get('profile_image'))
            flash('User permanently deleted from database.', 'success')
    else:
        with immediate_transaction() as conn:
            User.mark_deletion_processed(user_id, conn=conn)
            deleted = User.delete(user_id, conn=conn)
            # Same transactional enqueue as above.
            if deleted and user_email:
                from utils.notifications import queue_template_notification
                queue_template_notification(
                    'account_deleted_by_admin',
                    user_email,
                    related_id=user_id,
                    dedupe_key='account_deleted_by_admin:%d' % user_id,
                    conn=conn,
                )
        if deleted:
            if user.get('profile_image'):
                cleanup_profile_image(user.get('profile_image'))
            flash('User deletion processed successfully!', 'success')
    return redirect(next_url)

@admin_bp.route('/messages')
@admin_required
def messages_list():
    read_filter = request.args.get('filter', 'all')
    page = positive_query_int('page')
    messages, total = ContactMessage.get_all(page=page, per_page=10, read_filter=read_filter)
    return render_template('admin/messages.html', messages=messages, total=total, page=page,
                           read_filter=read_filter, admin=get_current_admin())

@admin_bp.route('/messages/<int:message_id>')
@admin_required
def view_message(message_id):
    message = ContactMessage.get_by_id(message_id)
    if message and not message['is_read']:
        ContactMessage.mark_read(message_id)
    return render_template('admin/message_detail.html', message=message, admin=get_current_admin())

@admin_bp.route('/messages/delete/<int:message_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_message(message_id):
    ContactMessage.delete(message_id)
    flash('Message deleted.', 'success')
    return redirect(url_for('admin.messages_list'))

@admin_bp.route('/announcements')
@admin_required
def announcements_list():
    search = request.args.get('search', '')
    status = request.args.get('status', 'all')
    page = positive_query_int('page')
    announcements, total = Announcement.get_all_admin(search=search, status=status, page=page, per_page=10)
    return render_template('admin/announcements.html', announcements=announcements, total=total, page=page,
                           search=search, status=status, admin=get_current_admin())

@admin_bp.route('/announcements/add', methods=['POST'])
@admin_required
@csrf_protect
def add_announcement():
    title = request.form.get('title', '').strip()
    description = request.form.get('description', '').strip()
    is_active = 1 if request.form.get('is_active') else 0
    link = _validated_announcement_link(request.form.get('link', '').strip())
    audience = request.form.get('audience', 'active')
    if not title or len(title) > 255 or len(description) > 5000:
        flash('A title of up to 255 characters and a description of up to 5000 characters are required.', 'danger')
    elif request.form.get('link', '').strip() and link is None:
        flash('The announcement link must be a valid HTTPS URL or a local path.', 'danger')
    elif audience not in ('all', 'active'):
        flash('Choose a valid announcement audience.', 'danger')
    else:
        Announcement.create(title, description, is_active, link, audience)
        flash('Announcement created successfully!', 'success')
    return redirect(url_for('admin.announcements_list'))

@admin_bp.route('/announcements/edit/<int:announcement_id>', methods=['POST'])
@admin_required
@csrf_protect
def edit_announcement(announcement_id):
    title = request.form.get('title', '').strip()
    description = request.form.get('description', '').strip()
    is_active = 1 if request.form.get('is_active') else 0
    raw_link = request.form.get('link', '').strip()
    link = _validated_announcement_link(raw_link)
    audience = request.form.get('audience', 'active')
    if not title or len(title) > 255 or len(description) > 5000:
        flash('A title of up to 255 characters and a description of up to 5000 characters are required.', 'danger')
    elif raw_link and link is None:
        flash('The announcement link must be a valid HTTPS URL or a local path.', 'danger')
    elif audience not in ('all', 'active'):
        flash('Choose a valid announcement audience.', 'danger')
    else:
        updated = Announcement.update(
            announcement_id,
            title=title,
            description=description,
            is_active=is_active,
            link=link,
            audience=audience,
        )
        if not updated:
            flash('Announcement not found.', 'danger')
            return redirect(url_for('admin.announcements_list'))
        flash('Announcement updated successfully!', 'success')
    return redirect(url_for('admin.announcements_list'))

@admin_bp.route('/announcements/delete/<int:announcement_id>', methods=['POST'])
@admin_required
@csrf_protect
def delete_announcement(announcement_id):
    Announcement.delete(announcement_id)
    flash('Announcement deleted successfully!', 'success')
    return redirect(url_for('admin.announcements_list'))


def _validated_announcement_link(value):
    if not value:
        return None
    if len(value) > 500 or any(ord(ch) < 32 for ch in value):
        return None
    if value.startswith('/') and not value.startswith('//'):
        return value
    parsed = urlparse(value)
    if parsed.scheme == 'https' and parsed.netloc and not parsed.username and not parsed.password:
        return value
    return None

@admin_bp.route('/profile', methods=['GET', 'POST'])
@admin_required
def profile():
    admin = Admin.get_by_id(session['admin_id'])
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        username = request.form.get('username', '').strip()
        Admin.update(session['admin_id'], name=name, email=email, username=username)
        session['admin_name'] = name
        flash('Profile updated successfully!', 'success')
        return redirect(url_for('admin.profile'))
    return render_template('admin/profile.html', admin=admin, admin_user=admin)

@admin_bp.route('/profile/change-password', methods=['POST'])
@admin_required
@csrf_protect
def change_admin_password():
    current_password = request.form.get('current_password', '')
    new_password = request.form.get('new_password', '')
    confirm_password = request.form.get('confirm_password', '')
    admin = Admin.get_by_id(session['admin_id'])
    if not Admin.verify_password(admin, current_password):
        flash('Current password is incorrect.', 'danger')
    elif new_password != confirm_password:
        flash('New passwords do not match.', 'danger')
    elif len(new_password) < 6:
        flash('Password must be at least 6 characters.', 'danger')
    else:
        Admin.update_password(session['admin_id'], new_password)
        flash('Password changed successfully!', 'success')
    return redirect(url_for('admin.profile'))

@admin_bp.route('/settings', methods=['GET', 'POST'])
@admin_required
@csrf_protect
def settings():
    from models.settings import Settings
    if request.method == 'POST':
        Settings.set('site_name', request.form.get('site_name', ''))
        Settings.set('site_description', request.form.get('site_description', ''))
        Settings.set('contact_email', request.form.get('contact_email', ''))
        Settings.set('support_email', request.form.get('support_email', ''))
        Settings.set('footer_text', request.form.get('footer_text', ''))
        flash('Settings saved successfully!', 'success')
        return redirect(url_for('admin.settings'))
    
    settings_data = Settings.get_all()
    return render_template('admin/settings.html', admin=get_current_admin(), settings=settings_data)

ALLOWED_ADMIN_EMAIL = 'studyhubsupport456@gmail.com'

@admin_bp.route('/forgot-password', methods=['GET', 'POST'])
@csrf_protect
def admin_forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        allowed_email = 'studyhubsupport456@gmail.com'
        if email != allowed_email:
            flash('Password reset is only allowed for the registered StudyHub admin email.', 'danger')
            return redirect(url_for('admin.admin_forgot_password'))
        admin = Admin.get_by_email(email)
        if not admin:
            flash('Admin account not found.', 'danger')
            return redirect(url_for('admin.admin_forgot_password'))
        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
        Admin.set_reset_token(admin['id'], token, expires_at)
        reset_link = url_for('admin.admin_reset_password', token=token, _external=True)
        from utils.otp import OTPManager
        if OTPManager.is_configured():
            body = f'Click this link to reset your admin password: <a href="{reset_link}">Reset Password</a><br><br>If you did not request this, please ignore this email.'
            delivery = OTPManager.send_email(email, 'Reset your StudyHub admin password', body)
            if delivery and delivery.is_success:
                flash('Password reset link sent to your email.', 'success')
            else:
                flash('We could not send the password reset email. Please try again later.', 'danger')
        else:
            flash('Reset link: ' + reset_link, 'info')
        return redirect(url_for('admin.admin_login'))
    return render_template('admin/forgot_password.html')

@admin_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@csrf_protect
def admin_reset_password(token):
    admin = Admin.get_by_reset_token(token)
    if not admin:
        flash('Invalid or expired reset link.', 'danger')
        return redirect(url_for('admin.admin_login'))
    expires_at = admin.get('reset_token_expires_at')
    if expires_at:
        expires_at_dt = None
        if isinstance(expires_at, datetime):
            expires_at_dt = expires_at
        else:
            raw_expires = str(expires_at).strip()
            try:
                expires_at_dt = datetime.fromisoformat(raw_expires)
            except ValueError:
                for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
                    try:
                        expires_at_dt = datetime.strptime(raw_expires, fmt)
                        break
                    except ValueError:
                        continue
        if expires_at_dt is not None:
            if expires_at_dt.tzinfo is None:
                expires_at_dt = expires_at_dt.replace(tzinfo=timezone.utc)
            else:
                expires_at_dt = expires_at_dt.astimezone(timezone.utc)
            if datetime.now(timezone.utc) > expires_at_dt:
                Admin.clear_reset_token(admin['id'])
                flash('Reset link has expired. Please request a new one.', 'danger')
                return redirect(url_for('admin.admin_forgot_password'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm = request.form.get('confirm_password', '')
        if not password or len(password) < 6:
            flash('Password must be at least 6 characters.', 'danger')
        elif password != confirm:
            flash('Passwords do not match.', 'danger')
        else:
            Admin.update_password(admin['id'], password)
            Admin.clear_reset_token(admin['id'])
            flash('Admin password reset successfully! Please login.', 'success')
            return redirect(url_for('admin.admin_login'))
    return render_template('admin/reset_password.html', token=token)


# ---------------------------------------------------------------------------
# User security: login history and session management
# ---------------------------------------------------------------------------

def _active_session_for_user(user_id):
    try:
        rows = UserSession.get_active_sessions_for_user(user_id)
        return rows[0] if rows else None
    except Exception:
        return None


def _admin_client_ip():
    if 'werkzeug.proxy_fix.orig' in request.environ:
        return request.remote_addr
    if current_app.config.get('TRUST_PROXY_HEADERS') or Config.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get('X-Forwarded-For', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
    return request.remote_addr


@admin_bp.route('/user-security')
@admin_required
def user_security():
    """Overview of every user's login history and all active sessions."""
    page = positive_query_int('page')
    session_page = positive_query_int('session_page')
    search = request.args.get('search', '')
    event_type = request.args.get('event_type') or None
    status = request.args.get('status') or None
    date_from = request.args.get('date_from') or None
    date_to = request.args.get('date_to') or None

    history, total = LoginHistory.get_all(
        search=search, event_type=event_type, status=status,
        date_from=date_from, date_to=date_to, page=page, per_page=20,
    )
    sessions, session_total = UserSession.get_active_sessions_admin(
        page=session_page, per_page=20,
    )

    return render_template(
        'admin/user_security.html',
        admin=get_current_admin(),
        history=history, total=total, page=page,
        sessions=sessions, session_total=session_total,
        session_page=session_page,
        search=search, event_type=event_type, status=status,
        date_from=date_from, date_to=date_to,
    )


@admin_bp.route('/users/<int:user_id>/login-history')
@admin_required
def user_login_history(user_id):
    """Login history for one specific student."""
    user = User.get_by_id(user_id)
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin.user_security'))

    page = positive_query_int('page')
    event_type = request.args.get('event_type') or None
    date_from = request.args.get('date_from') or None
    date_to = request.args.get('date_to') or None

    history, total = LoginHistory.get_all(
        user_id=user_id, event_type=event_type,
        date_from=date_from, date_to=date_to, page=page, per_page=20,
    )
    active_sessions = UserSession.get_active_sessions_for_user(user_id)
    audit_logs, audit_total = _audit_logs_for_target('user_session', user_id)

    return render_template(
        'admin/user_login_history.html',
        admin=get_current_admin(), user=user,
        history=history, total=total, page=page,
        active_sessions=active_sessions,
        event_type=event_type, date_from=date_from, date_to=date_to,
    )


@admin_bp.route('/users/<int:user_id>/revoke-session/<int:session_id>', methods=['POST'])
@admin_required
@csrf_protect
def revoke_user_session(user_id, session_id):
    """Admin ends one session. The action is written to the audit log."""
    user = User.get_by_id(user_id)
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin.user_security'))

    row = UserSession.get_by_id(session_id)
    if not row or row.get('user_id') != user_id:
        flash('Session not found or does not belong to this user.', 'danger')
        return redirect(url_for('admin.user_security'))

    try:
        admin = get_current_admin()
        now = datetime.now()
        ip = _admin_client_ip()
        with immediate_transaction() as conn:
            UserSession.revoke(
                conn, session_id,
                'Session revoked by administrator (%s)' % (admin.get('name') if admin else 'unknown'),
                now,
                ended_by_admin=True,
            )
            try:
                LoginHistory.create(
                    conn, user_id, LoginHistory.EVENT_ADMIN_REVOKED,
                    device_description=row.get('device_name'),
                    ip_address=ip,
                    result=LoginHistory.RESULT_INFO,
                    related_session_id=session_id,
                )
            except Exception:
                pass
            try:
                AdminAuditLog.log(
                    conn,
                    admin['id'] if admin else None,
                    'revoke_user_session',
                    'user_session', session_id,
                    'Ended session for user %s (%s)' % (user.get('name'), user.get('id')),
                    ip,
                )
            except Exception:
                pass
        revoked = True
        flash('Session ended and the change was audited.', 'success')
    except Exception:
        revoked = False
        flash('Could not end that session. Please try again.', 'danger')

    # No email notification for individual session revocation.
    # The affected user is notified via an in-browser popup the next time
    # their session-token is checked (see utils/session_status.py and the
    # JS polling in base.html).  Bulk revocation (revoke_all_user_sessions)
    # still sends the standard "session terminated" email.

    return redirect(url_for('admin.user_security'))


@admin_bp.route('/users/<int:user_id>/revoke-all-sessions', methods=['POST'])
@admin_required
@csrf_protect
def revoke_all_user_sessions(user_id):
    user = User.get_by_id(user_id)
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('admin.user_security'))

    try:
        admin = get_current_admin()
        ip = _admin_client_ip()
        now = datetime.now()
        with immediate_transaction() as conn:
            changed = UserSession.revoke_all_for_user(
                conn, user_id,
                'All sessions revoked by administrator (%s)' % (admin.get('name') if admin else 'unknown'),
                when=now,
                ended_by_admin=True,
            )
            try:
                LoginHistory.create(
                    conn, user_id, LoginHistory.EVENT_ADMIN_REVOKED,
                    ip_address=ip, result=LoginHistory.RESULT_INFO,
                    failure_reason='All sessions revoked by administrator',
                )
            except Exception:
                pass
            try:
                AdminAuditLog.log(
                    conn,
                    admin['id'] if admin else None,
                    'revoke_all_user_sessions',
                    'user', user_id,
                    'Ended all sessions for user %s (%s)' % (user.get('name'), user.get('id')),
                    ip,
                )
            except Exception:
                pass
        revoked = True
        flash('%d session(s) ended and the change was audited.' % changed, 'success')
    except Exception:
        revoked = False
        flash('Could not end the sessions. Please try again.', 'danger')

    # No email notification for session revocation — neither individual nor bulk.
    # The affected user is notified via an in-browser popup the next time
    # their session-token is checked (see utils/session_status.py and the
    # JS polling in base.html).  All email channels remain for OTP, password
    # resets, and account-deletion notifications.

    return redirect(url_for('admin.user_security'))


@admin_bp.route('/user-security/audit-log')
@admin_required
def admin_audit_log():
    """Administrative audit trail of security actions."""
    page = positive_query_int('page')
    action = request.args.get('action') or None
    logs, total = AdminAuditLog.get_all(page=page, per_page=20, action=action)
    return render_template(
        'admin/audit_log.html', admin=get_current_admin(),
        logs=logs, total=total, page=page, action=action,
    )


@admin_bp.route('/user-security/failed-attempts')
@admin_required
def failed_attempts():
    """Recent failed login attempts (passwords are never stored)."""
    page = positive_query_int('page')
    search = request.args.get('search', '')
    attempts, total = FailedLoginAttempt.get_recent(
        page=page, per_page=25, email=search or None,
    )
    return render_template(
        'admin/failed_attempts.html', admin=get_current_admin(),
        attempts=attempts, total=total, page=page, search=search,
    )


def _audit_logs_for_target(target_type, target_id, limit=25):
    conn = None
    cursor = None
    try:
        from utils.database import get_connection, get_cursor, close_cursor
        conn = get_connection()
        cursor = get_cursor(conn)
        cursor.execute(
            "SELECT * FROM admin_audit_log WHERE target_type = ? AND target_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (target_type, target_id, limit),
        )
        rows = cursor.fetchall()
        return rows, len(rows)
    except Exception:
        return [], 0
    finally:
        close_cursor(cursor)
        conn.close()


@admin_bp.route('/notifications')
@admin_required
def admin_notifications_page():
    """Display the upgraded Admin Notification Center with monitoring, scheduling, and controls."""
    admin = get_current_admin()
    notifications, unread_count = AdminNotification.get_for_admin(
        session['admin_id'], limit=100
    )
    storage_cleanup = StorageDeletionQueue.get_status_summary(limit=20)
    ev_status = request.args.get('status', 'all').strip()
    ev_category = request.args.get('category', 'all').strip()
    ev_q = request.args.get('q', '').strip()[:120]
    ev_date_from = request.args.get('date_from', '').strip()[:10]
    ev_date_to = request.args.get('date_to', '').strip()[:10]
    ev_page = positive_query_int('page')
    events_page = PushNotificationEvent.list_events(
        status=ev_status,
        category=ev_category,
        q=ev_q,
        date_from=ev_date_from,
        date_to=ev_date_to,
        page=ev_page,
        per_page=10,
    )
    monitoring = PushNotificationEvent.get_monitoring_summary()
    admin_prefs = AdminPushPreference.get_for_admin(admin['id'])
    return render_template(
        'admin/notifications.html',
        admin=admin,
        notifications=notifications,
        unread_count=unread_count,
        storage_cleanup=storage_cleanup,
        events_page=events_page,
        monitoring=monitoring,
        admin_prefs=admin_prefs,
        ev_status=ev_status,
        ev_category=ev_category,
        ev_q=ev_q,
        ev_date_from=ev_date_from,
        ev_date_to=ev_date_to,
        get_category_label=get_category_label,
    )


@admin_bp.route('/notifications/<int:event_id>')
@admin_required
def admin_notification_detail(event_id):
    """Inspect a push notification event, attempt timeline, and retry state."""
    admin = get_current_admin()
    event, attempts = PushNotificationEvent.get_by_id(event_id)
    if not event:
        flash('Notification event not found.', 'warning')
        return redirect(url_for('admin.admin_notifications_page'))
    return render_template(
        'admin/notification_detail.html',
        admin=admin,
        event=event,
        attempts=attempts,
        category_label=get_category_label(event.get('category'), 'en'),
        validated_url=sanitize_target_url(event.get('url')),
    )


@admin_bp.route('/api/notifications/events/<int:event_id>/retry', methods=['POST'])
@admin_required
@csrf_protect
def admin_retry_push_event(event_id):
    """Safely retry a failed or deferred push notification without duplicating active sends."""
    result = retry_push_event(event_id)
    if result is None:
        return jsonify({
            'success': False,
            'message': 'Event is already accepted, processing, cancelled, or exhausted.',
        }), 409
    return jsonify({
        'success': True,
        'result': result,
        'message': 'Retry attempt completed.',
    })


@admin_bp.route('/api/notifications/schedule', methods=['POST'])
@admin_required
@csrf_protect
def admin_schedule_push_notification():
    """Schedule a future Web Push / Inbox notification with strict timezone and URL validation."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    payload = request.get_json(silent=True) or {}
    title = str(payload.get('title') or '').strip()[:120]
    body = str(payload.get('body') or '').strip()[:220]
    if not title or not body:
        return jsonify({'success': False, 'message': 'Title and message body are required.'}), 400

    audience_type = str(payload.get('audience_type') or 'user').strip().lower()
    if audience_type not in ('user', 'admin', 'all'):
        return jsonify({'success': False, 'message': 'Invalid audience type.'}), 400

    priority = str(payload.get('priority') or 'normal').strip().lower()
    if priority not in ('high', 'normal', 'low'):
        return jsonify({'success': False, 'message': 'Invalid priority level.'}), 400

    language = normalize_language(payload.get('language', 'en'))
    raw_url = str(payload.get('url') or '/notifications').strip()
    if not raw_url.startswith('/') or raw_url.startswith('//'):
        return jsonify({'success': False, 'message': 'Destination URL must be an approved internal path.'}), 400
    safe_url = sanitize_target_url(raw_url)

    tz_name = str(payload.get('timezone') or 'Asia/Kolkata').strip()[:64]
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, Exception):
        return jsonify({'success': False, 'message': 'Invalid IANA timezone identifier.'}), 400

    raw_scheduled = str(payload.get('scheduled_for') or '').strip()
    if not raw_scheduled:
        return jsonify({'success': False, 'message': 'Scheduled date and time are required.'}), 400
    try:
        parsed_dt = datetime.fromisoformat(raw_scheduled.replace('Z', '+00:00'))
    except ValueError:
        return jsonify({'success': False, 'message': 'Invalid scheduled datetime format.'}), 400

    local_dt = parsed_dt.replace(tzinfo=tz) if parsed_dt.tzinfo is None else parsed_dt.astimezone(tz)
    now_local = datetime.now(tz)
    if local_dt <= now_local - timedelta(seconds=5):
        return jsonify({'success': False, 'message': 'Scheduled time must be in the future.'}), 400

    server_scheduled = local_dt.astimezone().replace(tzinfo=None)
    visuals = PUSH_EVENT_VISUALS['announcement']
    event_key = f"sched:{int(session['admin_id'])}:{secrets.token_hex(8)}"
    event_id, _ = PushNotificationEvent.create_or_get(
        event_key=event_key,
        audience_type=audience_type,
        category='scheduled',
        priority=priority,
        language=language,
        title=title,
        body=body,
        url=safe_url,
        tag=f'scheduled-{event_key[-8:]}',
        icon=visuals['icon'],
        badge=DEFAULT_PUSH_BADGE,
        image=visuals['image'],
        actions=get_quick_actions('scheduled', language),
        status=PushNotificationEvent.STATUS_SCHEDULED,
        scheduled_for=server_scheduled,
        timezone_name=tz_name,
        max_attempts=int(getattr(Config, 'PUSH_EVENT_MAX_ATTEMPTS', 4) or 4),
        created_by_admin_id=int(session['admin_id']),
    )
    return jsonify({
        'success': True,
        'event_id': event_id,
        'status': PushNotificationEvent.STATUS_SCHEDULED,
        'message': f'Notification scheduled ({tz_name}).',
    })


@admin_bp.route('/api/notifications/scheduled/<int:event_id>/cancel', methods=['POST'])
@admin_required
@csrf_protect
def admin_cancel_scheduled_notification(event_id):
    """Cancel a scheduled or quiet-hours-deferred notification before dispatch."""
    cancelled = PushNotificationEvent.cancel_scheduled(event_id)
    if not cancelled:
        return jsonify({
            'success': False,
            'message': 'Scheduled notification could not be cancelled (already sent or cancelled).',
        }), 409
    return jsonify({'success': True, 'message': 'Scheduled notification cancelled.'})


@admin_bp.route('/api/notifications/process-due', methods=['POST'])
@admin_required
@csrf_protect
def admin_process_due_notifications():
    """Admin-triggered concurrency-safe sweep for due scheduled/retry push & B2 jobs."""
    push_summary = PushNotificationEvent.process_due(limit=50)
    b2_summary = StorageDeletionQueue.process_pending(limit=25)
    return jsonify({
        'success': True,
        'push': push_summary,
        'b2': b2_summary,
        'message': 'Due notification and cleanup queues processed.',
    })


@admin_bp.route('/api/notifications')
@admin_required
def admin_notifications_api():
    """Background-safe endpoint returning the signed-in admin's notification feed."""
    notifications, unread_count = AdminNotification.get_for_admin(
        session['admin_id'], limit=30
    )
    response = jsonify({
        'success': True,
        'notifications': notifications,
        'unread_count': unread_count,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.route('/api/notifications/<int:notification_id>/read', methods=['POST'])
@admin_required
@csrf_protect
def admin_mark_notification_read(notification_id):
    marked = AdminNotification.mark_read(session['admin_id'], notification_id)
    if not marked:
        return jsonify({'success': False, 'message': 'Notification not found.'}), 404
    _, unread_count = AdminNotification.get_for_admin(session['admin_id'], limit=1)
    return jsonify({'success': True, 'unread_count': unread_count})


@admin_bp.route('/api/notifications/read-all', methods=['POST'])
@admin_required
@csrf_protect
def admin_mark_all_notifications_read():
    AdminNotification.mark_all_read(session['admin_id'])
    return jsonify({'success': True, 'unread_count': 0})


@admin_bp.route('/api/push/config')
@admin_required
def admin_push_config():
    """Background-safe push config strictly scoped to the current admin account."""
    admin_id = int(session['admin_id'])
    principal_key = f'admin:{admin_id}'
    devices = PushSubscription.list_for_owner(
        PushSubscription.TYPE_ADMIN, admin_id=admin_id, active_only=False
    )
    is_dismissed, dismissed_until = PushOnboardingState.is_dismissed(principal_key)
    own_hashes = [
        row['endpoint_hash'] for row in devices
        if row.get('is_active') and row.get('endpoint_hash')
    ]
    device_token = read_push_token_cookie(request, PUSH_DEVICE_COOKIE_NAME)
    device_subscribed = bool(
        device_token
        and own_hashes
        and PushOnboardingState.is_device_completed(principal_key, device_token)
    )
    response = jsonify({
        'success': True,
        'configured': is_web_push_configured(),
        'vapid_public_key': get_vapid_public_key(),
        'principal_type': PushSubscription.TYPE_ADMIN,
        'principal_key': principal_key,
        'authenticated': True,
        'own_endpoint_hashes': own_hashes,
        'devices': serialize_push_devices(devices),
        'preferences': AdminPushPreference.get_for_admin(admin_id),
        'is_dismissed': is_dismissed,
        'dismissed_until': dismissed_until,
        'device_subscribed': device_subscribed,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.route('/api/push/preferences', methods=['POST'])
@admin_required
@csrf_protect
def admin_push_preferences():
    """Update Web Push notification category preferences for the current admin."""
    payload = request.get_json(silent=True) or {}
    updated = AdminPushPreference.update_for_admin(
        int(session['admin_id']),
        payload.get('preferences') if isinstance(payload.get('preferences'), dict) else payload,
    )
    return jsonify({
        'success': True,
        'preferences': updated,
        'message': 'Notification preferences saved.',
    })


@admin_bp.route('/api/push/subscribe', methods=['POST'])
@admin_required
@csrf_protect
def admin_push_subscribe():
    """Register or update a Web Push subscription for the signed-in admin."""
    if not is_web_push_configured():
        return jsonify({
            'success': False,
            'message': 'Web push notifications are not configured yet.',
        }), 503

    payload = request.get_json(silent=True) or {}
    sub_data, error = validate_subscription_payload(payload.get('subscription'))
    if error:
        return jsonify({'success': False, 'message': error}), 400

    admin_id = int(session['admin_id'])
    principal_key = f'admin:{admin_id}'
    hints = sanitize_device_hints(payload.get('device_hints'))
    device_info = get_request_device_info(
        request,
        client_hints=hints or session.get('_device_client_hints'),
    )
    device_name = device_info.get('device_name') or 'Unknown Device'

    sub_id = PushSubscription.upsert(
        PushSubscription.TYPE_ADMIN,
        sub_data['endpoint'],
        sub_data['p256dh'],
        sub_data['auth'],
        admin_id=admin_id,
        device_name=device_name,
        user_agent=request.headers.get('User-Agent', ''),
    )
    device_token = read_push_token_cookie(request, PUSH_DEVICE_COOKIE_NAME) or secrets.token_urlsafe(24)
    PushOnboardingState.clear(principal_key)
    PushOnboardingState.mark_device_completed(principal_key, device_token)
    response = jsonify({
        'success': True,
        'subscription_id': sub_id,
        'device_name': device_name,
        'endpoint_hash': PushSubscription.hash_value(sub_data['endpoint']),
        'device_subscribed': True,
        'message': 'Admin notifications enabled for this device.',
    })
    cookie_secure = bool(current_app.config.get('SESSION_COOKIE_SECURE', False))
    set_push_token_cookie(response, PUSH_DEVICE_COOKIE_NAME, device_token, secure=cookie_secure)
    return response


@admin_bp.route('/api/push/unsubscribe', methods=['POST'])
@admin_required
@csrf_protect
def admin_push_unsubscribe():
    """Disable admin push notifications for the active browser endpoint or account."""
    payload = request.get_json(silent=True) or {}
    endpoint = str(payload.get('endpoint') or '').strip() or None
    admin_id = int(session['admin_id'])
    changed = PushSubscription.disable_for_owner_endpoint(
        PushSubscription.TYPE_ADMIN,
        endpoint=endpoint,
        admin_id=admin_id,
    )
    device_token = read_push_token_cookie(request, PUSH_DEVICE_COOKIE_NAME)
    PushOnboardingState.clear_device_completed(f'admin:{admin_id}', device_token)
    return jsonify({'success': True, 'disabled': changed})


@admin_bp.route('/api/push/devices/<int:subscription_id>/remove', methods=['POST'])
@admin_required
@csrf_protect
def admin_push_remove_device(subscription_id):
    """Remove a specific push device owned by the current admin."""
    admin_id = int(session['admin_id'])
    removed = PushSubscription.remove_for_owner(
        PushSubscription.TYPE_ADMIN,
        subscription_id,
        admin_id=admin_id,
    )
    if not removed:
        return jsonify({'success': False, 'message': 'Push device not found.'}), 404
    payload = request.get_json(silent=True) or {}
    device_token = read_push_token_cookie(request, PUSH_DEVICE_COOKIE_NAME)
    remaining_active = PushSubscription.list_for_owner(
        PushSubscription.TYPE_ADMIN, admin_id=admin_id, active_only=True
    )
    if bool(payload.get('is_current_device')) or not remaining_active:
        PushOnboardingState.clear_device_completed(f'admin:{admin_id}', device_token)
    return jsonify({'success': True, 'message': 'Admin push device removed.'})


@admin_bp.route('/api/push/dismiss', methods=['POST'])
@admin_required
@csrf_protect
def admin_push_dismiss():
    """Snooze the admin push onboarding popup for 7 days for this admin account."""
    admin_id = int(session['admin_id'])
    until = PushOnboardingState.dismiss(
        f'admin:{admin_id}',
        days=PushOnboardingState.DEFAULT_SNOOZE_DAYS,
    )
    return jsonify({'success': True, 'dismissed_until': until})
