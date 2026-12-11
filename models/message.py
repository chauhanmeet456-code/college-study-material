from utils.cache import cache_get, cache_invalidate, cache_set
from utils.database import (
    close_cursor,
    get_connection,
    get_readonly_connection,
    get_cursor,
)
from datetime import datetime

class ContactMessage:
    @staticmethod
    def create(name, email, subject, message):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "INSERT INTO contact_messages (name, email, subject, message) VALUES (?, ?, ?, ?)",
                (name, email, subject, message)
            )
            conn.commit()
            return cursor.lastrowid
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_all(page=1, per_page=10, read_filter='all'):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = []
            params = []
            if read_filter == 'read':
                where.append("is_read = 1")
            elif read_filter == 'unread':
                where.append("is_read = 0")
            where_clause = "WHERE " + " AND ".join(where) if where else ""
            cursor = get_cursor(conn)
            cursor.execute(f"SELECT * FROM contact_messages {where_clause} ORDER BY created_at DESC LIMIT ? OFFSET ?", params + [per_page, offset])
            messages = cursor.fetchall()
            cursor.execute(f"SELECT COUNT(*) as total FROM contact_messages {where_clause}", params)
            total = cursor.fetchone()['total']
            return messages, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_by_id(message_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM contact_messages WHERE id = ?", (message_id,))
            return cursor.fetchone()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def mark_read(message_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("UPDATE contact_messages SET is_read = 1 WHERE id = ?", (message_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def delete(message_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM contact_messages WHERE id = ?", (message_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

class Announcement:
    @staticmethod
    def create(title, description, is_active=1, link=None, audience='active'):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            published_at = datetime.now() if is_active else None
            cursor.execute(
                "INSERT INTO announcements "
                "(title, description, is_active, published_at, link, audience) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (title, description, is_active, published_at, link, audience),
            )
            conn.commit()
            announcement_id = cursor.lastrowid
        finally:
            close_cursor(cursor)
            conn.close()
        if is_active:
            Announcement._notify(announcement_id, title, description, link, audience)
        cache_invalidate('announcements:', 'homepage:')
        return announcement_id

    @staticmethod
    def _notify(announcement_id, title, description, link, audience):
        from models.notification import Notification
        from utils.push_i18n import format_announcement_copy

        gu_title, _ = format_announcement_copy(title, 'gu')
        Notification.create_for_users(
            title,
            description or title,
            link,
            dedupe_key='announcement:{}'.format(announcement_id),
            audience=audience,
            category='announcement',
            image_url='/static/images/push/banner-announcement.png',
            gu_title=gu_title,
            gu_message=description or title,
        )
        try:
            from utils.web_push import notify_announcement_published_push
            notify_announcement_published_push(announcement_id, title, link or '/')
        except Exception:
            pass

    @staticmethod
    def get_all_active(limit=5, conn=None):
        cache_key = f'announcements:active:limit={int(limit)}'
        if conn is None:
            cached = cache_get(cache_key)
            if cached is not None:
                return cached
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM announcements WHERE is_active = 1 ORDER BY created_at DESC LIMIT ?", (limit,))
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_all_admin(search='', status='all', page=1, per_page=10):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = []
            params = []
            if search:
                where.append("title LIKE ?")
                params.append(f"%{search}%")
            if status == 'active':
                where.append("is_active = 1")
            elif status == 'inactive':
                where.append("is_active = 0")
            where_clause = "WHERE " + " AND ".join(where) if where else ""
            cursor = get_cursor(conn)
            cursor.execute(f"SELECT * FROM announcements {where_clause} ORDER BY created_at DESC LIMIT ? OFFSET ?", params + [per_page, offset])
            announcements = cursor.fetchall()
            cursor.execute(f"SELECT COUNT(*) as total FROM announcements {where_clause}", params)
            total = cursor.fetchone()['total']
            return announcements, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_by_id(announcement_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM announcements WHERE id = ?", (announcement_id,))
            return cursor.fetchone()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def update(announcement_id, **kwargs):
        conn = get_connection()
        cursor = None
        was_active = False
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT is_active FROM announcements WHERE id = ?",
                (announcement_id,),
            )
            existing = cursor.fetchone()
            if not existing:
                return False
            was_active = bool(existing.get('is_active'))
            allowed = ['title', 'description', 'is_active', 'link', 'audience']
            fields = []
            values = []
            for key, value in kwargs.items():
                if key in allowed:
                    fields.append(f"{key} = ?")
                    values.append(value)
            if kwargs.get('is_active') and not was_active:
                fields.append("published_at = ?")
                values.append(datetime.now())
            if not fields:
                return True
            values.append(announcement_id)
            cursor.execute(f"UPDATE announcements SET {', '.join(fields)} WHERE id = ?", values)
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        if kwargs.get('is_active') and not was_active:
            Announcement._notify(
                announcement_id,
                kwargs['title'],
                kwargs.get('description', ''),
                kwargs.get('link'),
                kwargs.get('audience', 'active'),
            )
        cache_invalidate('announcements:', 'homepage:')
        return True

    @staticmethod
    def delete(announcement_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM announcements WHERE id = ?", (announcement_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('announcements:', 'homepage:')
