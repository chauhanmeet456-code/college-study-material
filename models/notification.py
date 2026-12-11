from datetime import datetime
import re

from models.push_subscription import ensure_push_tables
from utils.database import (
    _has_column,
    _has_table,
    close_cursor,
    get_connection,
    get_cursor,
    get_readonly_connection,
    immediate_transaction,
)
from utils.push_i18n import format_material_copy, normalize_language


def _sanitize_internal_link(raw_url):
    candidate = str(raw_url or '').strip()
    if not candidate or not candidate.startswith('/') or candidate.startswith('//'):
        return None
    return candidate[:500]


def _default_image_for_category(category):
    cat = str(category or 'system').strip().lower()
    mapping = {
        'subject': '/static/images/push/banner-subject.png',
        'notes': '/static/images/push/banner-notes.png',
        'book': '/static/images/push/banner-books.png',
        'material': '/static/images/push/banner-material.png',
        'assignment': '/static/images/push/banner-material.png',
        'practical': '/static/images/push/banner-material.png',
        'question paper': '/static/images/push/banner-material.png',
        'announcement': '/static/images/push/banner-announcement.png',
        'scheduled': '/static/images/push/banner-announcement.png',
    }
    return mapping.get(cat, '/static/images/push/banner-material.png')


class Notification:
    @staticmethod
    def _ensure_inbox_schema(conn=None):
        owns_conn = conn is None
        if owns_conn:
            conn = get_connection()
        try:
            if ensure_push_tables(conn, _dialect_name()):
                if owns_conn:
                    conn.commit()
        finally:
            if owns_conn:
                conn.close()

    @staticmethod
    def _unread_count_for_cursor(cursor, user_id, has_soft_delete=True):
        if has_soft_delete:
            cursor.execute(
                "SELECT COUNT(*) AS total FROM user_notifications "
                "WHERE user_id = ? AND COALESCE(is_deleted, 0) = 0 AND is_read = 0",
                (int(user_id),),
            )
        else:
            cursor.execute(
                "SELECT COUNT(*) AS total FROM user_notifications "
                "WHERE user_id = ? AND is_read = 0",
                (int(user_id),),
            )
        row = cursor.fetchone()
        return int(row['total']) if row else 0

    @staticmethod
    def create_for_users(
        title,
        message,
        link=None,
        dedupe_key=None,
        audience='all',
        category='system',
        image_url=None,
        gu_title=None,
        gu_message=None,
    ):
        conn = get_connection()
        cursor = None
        created = []
        clean_link = _sanitize_internal_link(link) if link else None
        clean_cat = str(category or 'system').strip().lower()[:40] or 'system'
        clean_img = image_url or _default_image_for_category(clean_cat)
        try:
            Notification._ensure_inbox_schema(conn)
            cursor = get_cursor(conn)
            dialect = _dialect_name()
            has_lang = _has_column(conn, 'users', 'preferred_language')
            has_cat = _has_column(conn, 'user_notifications', 'category')
            where = "WHERE deleted_by_user = 0"
            if audience == 'active':
                where += " AND is_active = 1"
            if has_lang:
                cursor.execute("SELECT id, preferred_language FROM users " + where)
            else:
                cursor.execute("SELECT id FROM users " + where)
            user_rows = cursor.fetchall()
            created_at = datetime.now()

            for urow in user_rows:
                user_id = int(urow['id'])
                lang = normalize_language(urow.get('preferred_language')) if has_lang else 'en'
                u_title = (gu_title or title) if lang == 'gu' else title
                u_msg = (gu_message or message) if lang == 'gu' else message
                if has_cat:
                    if dedupe_key:
                        if dialect == 'postgres':
                            sql = (
                                "INSERT INTO user_notifications "
                                "(user_id, title, message, link, dedupe_key, category, image_url) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                                "ON CONFLICT (user_id, dedupe_key) DO NOTHING"
                            )
                        elif dialect == 'mysql':
                            sql = (
                                "INSERT IGNORE INTO user_notifications "
                                "(user_id, title, message, link, dedupe_key, category, image_url) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)"
                            )
                        else:
                            sql = (
                                "INSERT OR IGNORE INTO user_notifications "
                                "(user_id, title, message, link, dedupe_key, category, image_url) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)"
                            )
                        cursor.execute(sql, (user_id, u_title, u_msg, clean_link, dedupe_key, clean_cat, clean_img))
                    else:
                        cursor.execute(
                            "INSERT INTO user_notifications "
                            "(user_id, title, message, link, dedupe_key, category, image_url) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (user_id, u_title, u_msg, clean_link, None, clean_cat, clean_img),
                        )
                else:
                    if dedupe_key:
                        if dialect == 'postgres':
                            sql = (
                                "INSERT INTO user_notifications "
                                "(user_id, title, message, link, dedupe_key) "
                                "VALUES (?, ?, ?, ?, ?) "
                                "ON CONFLICT (user_id, dedupe_key) DO NOTHING"
                            )
                        else:
                            sql = (
                                "INSERT OR IGNORE INTO user_notifications "
                                "(user_id, title, message, link, dedupe_key) "
                                "VALUES (?, ?, ?, ?, ?)"
                            )
                        cursor.execute(sql, (user_id, u_title, u_msg, clean_link, dedupe_key))
                    else:
                        cursor.execute(
                            "INSERT INTO user_notifications "
                            "(user_id, title, message, link, dedupe_key) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (user_id, u_title, u_msg, clean_link, None),
                        )

                if cursor.rowcount:
                    created.append((user_id, u_title, u_msg))

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            close_cursor(cursor)
            conn.close()

        if created:
            from utils.realtime import emit_notification

            for user_id, u_title, u_msg in created:
                emit_notification(user_id, {
                    'title': u_title,
                    'message': u_msg,
                    'link': clean_link,
                    'category': clean_cat,
                    'image_url': clean_img,
                    'created_at': created_at.isoformat(),
                    'is_read': False,
                })
        return len(created)

    @staticmethod
    def get_for_user(user_id, limit=30):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            where_del = " AND COALESCE(is_deleted, 0) = 0" if has_ext else ""
            cols = (
                "id, title, message, link, category, image_url, read_at, created_at, is_read"
                if has_ext
                else "id, title, message, link, created_at, is_read"
            )
            cursor.execute(
                f"SELECT {cols} FROM user_notifications WHERE user_id = ?{where_del} "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (int(user_id), int(limit)),
            )
            notifications = [dict(r) for r in cursor.fetchall()]
            unread_count = Notification._unread_count_for_cursor(
                cursor, int(user_id), has_soft_delete=has_ext
            )
            return notifications, unread_count
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_inbox(
        user_id,
        *,
        status='all',
        category='',
        q='',
        date_from='',
        date_to='',
        page=1,
        per_page=12,
    ):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            where = ["user_id = ?"]
            params = [int(user_id)]
            if has_ext:
                where.append("COALESCE(is_deleted, 0) = 0")
            if status == 'unread':
                where.append("is_read = 0")
            elif status == 'read':
                where.append("is_read = 1")
            if has_ext and category and category != 'all':
                where.append("category = ?")
                params.append(str(category).strip().lower())
            if q and str(q).strip():
                term = f"%{str(q).strip()}%"
                where.append("(title LIKE ? OR message LIKE ?)")
                params.extend([term, term])
            if date_from and str(date_from).strip():
                where.append("created_at >= ?")
                params.append(str(date_from).strip()[:10] + ' 00:00:00')
            if date_to and str(date_to).strip():
                where.append("created_at <= ?")
                params.append(str(date_to).strip()[:10] + ' 23:59:59')

            where_sql = "WHERE " + " AND ".join(where)
            page = max(1, int(page))
            per_page = max(1, min(50, int(per_page)))
            offset = (page - 1) * per_page

            cursor.execute(f"SELECT COUNT(*) AS total FROM user_notifications {where_sql}", params)
            total = int(cursor.fetchone()['total'])

            cols = (
                "id, title, message, link, category, image_url, read_at, created_at, is_read"
                if has_ext
                else "id, title, message, link, created_at, is_read"
            )
            cursor.execute(
                f"SELECT {cols} FROM user_notifications {where_sql} "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            )
            items = [dict(r) for r in cursor.fetchall()]

            del_clause = " AND COALESCE(is_deleted, 0) = 0" if has_ext else ""
            cursor.execute(
                f"SELECT COUNT(*) AS all_cnt, "
                f"COALESCE(SUM(CASE WHEN is_read = 0 THEN 1 ELSE 0 END), 0) AS unread_cnt "
                f"FROM user_notifications WHERE user_id = ?{del_clause}",
                (int(user_id),),
            )
            counts = cursor.fetchone() or {}
            all_count = int(counts.get('all_cnt') or 0)
            unread_count = int(counts.get('unread_cnt') or 0)
            read_count = max(0, all_count - unread_count)

            categories = []
            if has_ext:
                cursor.execute(
                    f"SELECT DISTINCT category FROM user_notifications WHERE user_id = ?{del_clause} ORDER BY category ASC",
                    (int(user_id),),
                )
                categories = [r['category'] for r in cursor.fetchall() if r.get('category')]

            return {
                'items': items,
                'total': total,
                'all_count': all_count,
                'unread_count': unread_count,
                'read_count': read_count,
                'page': page,
                'per_page': per_page,
                'pages': max(1, (total + per_page - 1) // per_page),
                'categories': categories,
            }
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def open_and_mark_read(user_id, notification_id):
        """Fetch an authorized notification detail row and atomically mark it as read."""
        Notification._ensure_inbox_schema()
        with immediate_transaction() as conn:
            cursor = None
            try:
                has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
                cols = (
                    "id, user_id, title, message, link, category, image_url, read_at, created_at, is_read"
                    if has_ext
                    else "id, user_id, title, message, link, created_at, is_read"
                )
                del_filter = " AND COALESCE(is_deleted, 0) = 0" if has_ext else ""
                cursor = get_cursor(conn)
                cursor.execute(
                    f"SELECT {cols} FROM user_notifications WHERE id = ? AND user_id = ?{del_filter}",
                    (int(notification_id), int(user_id)),
                )
                row = cursor.fetchone()
                if not row:
                    return None, False, None

                item = dict(row)
                newly_marked = False
                if not item.get('is_read'):
                    now = datetime.now()
                    if has_ext:
                        cursor.execute(
                            "UPDATE user_notifications "
                            "SET is_read = 1, read_at = COALESCE(read_at, ?) "
                            "WHERE id = ? AND user_id = ? AND is_read = 0 AND COALESCE(is_deleted, 0) = 0",
                            (now, int(notification_id), int(user_id)),
                        )
                    else:
                        cursor.execute(
                            "UPDATE user_notifications SET is_read = 1 "
                            "WHERE id = ? AND user_id = ? AND is_read = 0",
                            (int(notification_id), int(user_id)),
                        )
                    newly_marked = cursor.rowcount > 0
                    item['is_read'] = 1
                    if has_ext and not item.get('read_at'):
                        item['read_at'] = now

                unread_count = Notification._unread_count_for_cursor(
                    cursor, int(user_id), has_soft_delete=has_ext
                )
                return item, newly_marked, unread_count
            finally:
                close_cursor(cursor)

    @staticmethod
    def mark_read(user_id, notification_id):
        conn = get_connection()
        cursor = None
        try:
            Notification._ensure_inbox_schema(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            now = datetime.now()
            cursor = get_cursor(conn)
            if has_ext:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 1, read_at = COALESCE(read_at, ?) "
                    "WHERE id = ? AND user_id = ? AND COALESCE(is_deleted, 0) = 0",
                    (now, int(notification_id), int(user_id)),
                )
            else:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
                    (int(notification_id), int(user_id)),
                )
            updated = cursor.rowcount > 0
            if not updated:
                del_filter = " AND COALESCE(is_deleted, 0) = 0" if has_ext else ""
                cursor.execute(
                    f"SELECT 1 FROM user_notifications WHERE id = ? AND user_id = ?{del_filter}",
                    (int(notification_id), int(user_id)),
                )
                updated = cursor.fetchone() is not None
            conn.commit()
            return updated
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def mark_unread(user_id, notification_id):
        conn = get_connection()
        cursor = None
        try:
            Notification._ensure_inbox_schema(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            cursor = get_cursor(conn)
            if has_ext:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 0, read_at = NULL "
                    "WHERE id = ? AND user_id = ? AND COALESCE(is_deleted, 0) = 0",
                    (int(notification_id), int(user_id)),
                )
            else:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 0 WHERE id = ? AND user_id = ?",
                    (int(notification_id), int(user_id)),
                )
            updated = cursor.rowcount > 0
            if not updated:
                del_filter = " AND COALESCE(is_deleted, 0) = 0" if has_ext else ""
                cursor.execute(
                    f"SELECT 1 FROM user_notifications WHERE id = ? AND user_id = ?{del_filter}",
                    (int(notification_id), int(user_id)),
                )
                updated = cursor.fetchone() is not None
            conn.commit()
            unread = Notification._unread_count_for_cursor(
                cursor, int(user_id), has_soft_delete=has_ext
            ) if updated else None
            return updated, unread
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def mark_all_read(user_id):
        conn = get_connection()
        cursor = None
        try:
            Notification._ensure_inbox_schema(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            cursor = get_cursor(conn)
            if has_ext:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 1, read_at = COALESCE(read_at, ?) "
                    "WHERE user_id = ? AND COALESCE(is_deleted, 0) = 0 AND is_read = 0",
                    (datetime.now(), int(user_id)),
                )
            else:
                cursor.execute(
                    "UPDATE user_notifications SET is_read = 1 "
                    "WHERE user_id = ? AND is_read = 0",
                    (int(user_id),),
                )
            changed = cursor.rowcount
            conn.commit()
            return changed
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def soft_delete(user_id, notification_id):
        conn = get_connection()
        cursor = None
        try:
            Notification._ensure_inbox_schema(conn)
            has_ext = _has_column(conn, 'user_notifications', 'is_deleted')
            cursor = get_cursor(conn)
            if has_ext:
                cursor.execute(
                    "UPDATE user_notifications SET is_deleted = 1, deleted_at = ? "
                    "WHERE id = ? AND user_id = ? AND COALESCE(is_deleted, 0) = 0",
                    (datetime.now(), int(notification_id), int(user_id)),
                )
            else:
                cursor.execute(
                    "DELETE FROM user_notifications WHERE id = ? AND user_id = ?",
                    (int(notification_id), int(user_id)),
                )
            deleted = cursor.rowcount > 0
            conn.commit()
            unread = Notification._unread_count_for_cursor(
                cursor, int(user_id), has_soft_delete=has_ext
            )
            return deleted, unread
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def check_destination_status(raw_link):
        """Validate destination URL and verify linked resource availability."""
        safe = _sanitize_internal_link(raw_link)
        if not safe:
            return None, False
        subj_m = re.fullmatch(r'/subject/(\d+)', safe)
        mat_m = re.fullmatch(r'/material/(\d+)', safe)
        if not (subj_m or mat_m):
            return safe, True
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            if subj_m:
                cursor.execute(
                    "SELECT is_active FROM subjects WHERE id = ?",
                    (int(subj_m.group(1)),),
                )
                row = cursor.fetchone()
                return safe, bool(row and row.get('is_active'))
            cursor.execute(
                "SELECT is_active FROM materials WHERE id = ?",
                (int(mat_m.group(1)),),
            )
            row = cursor.fetchone()
            return safe, bool(row and row.get('is_active'))
        except Exception:
            return safe, True
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_user_language(user_id):
        if not user_id:
            return 'en'
        conn = get_readonly_connection()
        cursor = None
        try:
            if not _has_column(conn, 'users', 'preferred_language'):
                return 'en'
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT preferred_language FROM users WHERE id = ?",
                (int(user_id),),
            )
            row = cursor.fetchone()
            return normalize_language(row.get('preferred_language')) if row else 'en'
        except Exception:
            return 'en'
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def set_user_language(user_id, language):
        loc = normalize_language(language)
        conn = get_connection()
        cursor = None
        try:
            Notification._ensure_inbox_schema(conn)
            if _has_column(conn, 'users', 'preferred_language'):
                cursor = get_cursor(conn)
                cursor.execute(
                    "UPDATE users SET preferred_language = ? WHERE id = ?",
                    (loc, int(user_id)),
                )
                conn.commit()
            return loc
        finally:
            close_cursor(cursor)
            conn.close()


def _dialect_name():
    from config import Config

    if Config.USE_SQLITE:
        return 'sqlite'
    if Config.USE_POSTGRES:
        return 'postgres'
    return 'mysql'


def notify_material_published(material_id):
    from utils.database import get_connection, get_cursor

    conn = get_connection()
    cursor = None
    try:
        cursor = get_cursor(conn)
        cursor.execute(
            "SELECT m.title, c.name AS category_name, s.name AS subject_name "
            "FROM materials m "
            "JOIN categories c ON c.id = m.category_id "
            "LEFT JOIN subjects s ON s.id = m.subject_id "
            "WHERE m.id = ? AND m.is_active = 1",
            (material_id,),
        )
        material = cursor.fetchone()
    finally:
        close_cursor(cursor)
        conn.close()

    if not material:
        return 0
    category = material['category_name']
    cat_lower = str(category or '').strip().lower()
    subject_name = material.get('subject_name') or ''
    if cat_lower in ('notes', 'book', 'assignment', 'practical'):
        label = {'book': 'book', 'assignment': 'assignment'}.get(cat_lower, cat_lower)
        en_title = 'New {} published'.format(label.capitalize())
        inbox_cat = cat_lower
    else:
        en_title = 'New Study Material published'
        inbox_cat = 'material'

    gu_title, gu_body = format_material_copy(
        material['title'], category, subject_name, 'gu'
    )
    img_url = _default_image_for_category(cat_lower)
    created = Notification.create_for_users(
        en_title,
        material['title'],
        '/material/{}'.format(material_id),
        dedupe_key='material:{}'.format(material_id),
        audience='active',
        category=inbox_cat,
        image_url=img_url,
        gu_title=gu_title,
        gu_message=gu_body,
    )
    try:
        from utils.web_push import notify_material_published_push
        notify_material_published_push(
            material_id,
            material['title'],
            category,
            subject_name=subject_name,
        )
    except Exception:
        pass
    return created
