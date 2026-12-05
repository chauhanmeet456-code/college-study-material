from utils.database import get_connection, get_readonly_connection, get_cursor, close_cursor
from config import Config
from flask import session

class GuestActivity:
    @staticmethod
    def get_session_id():
        if 'guest_session_id' not in session:
            import secrets
            session['guest_session_id'] = secrets.token_hex(16)
        return session['guest_session_id']

    @staticmethod
    def get_counts(conn=None):
        """Return ``(view_count, download_count)`` for a guest session, or ``(None, None)`` when signed in."""
        if 'user_id' in session:
            return None, None
        session_id = GuestActivity.get_session_id()
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT "
                "(SELECT COUNT(*) FROM guest_views WHERE session_id = ?) AS view_count, "
                "(SELECT COUNT(*) FROM guest_downloads WHERE session_id = ?) AS download_count",
                (session_id, session_id),
            )
            row = cursor.fetchone() or {}
            return row.get('view_count', 0), row.get('download_count', 0)
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_view_count(conn=None):
        if 'user_id' in session:
            return None
        session_id = GuestActivity.get_session_id()
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT COUNT(*) as count FROM guest_views WHERE session_id = ?", (session_id,))
            return cursor.fetchone()['count']
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_download_count(conn=None):
        if 'user_id' in session:
            return None
        session_id = GuestActivity.get_session_id()
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT COUNT(*) as count FROM guest_downloads WHERE session_id = ?", (session_id,))
            return cursor.fetchone()['count']
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def can_view_material(conn=None):
        if 'user_id' in session:
            return True
        return GuestActivity.get_view_count(conn=conn) < Config.GUEST_VIEW_LIMIT

    @staticmethod
    def can_download_material(conn=None):
        if 'user_id' in session:
            return True
        return GuestActivity.get_download_count(conn=conn) < Config.GUEST_DOWNLOAD_LIMIT

    @staticmethod
    def has_viewed_material(material_id, conn=None):
        if 'user_id' in session:
            return True
        session_id = session.get('guest_session_id')
        if not session_id:
            return False
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT 1 FROM guest_views WHERE session_id = ? AND material_id = ? LIMIT 1",
                (session_id, material_id),
            )
            return cursor.fetchone() is not None
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def record_view(material_id, conn=None):
        if 'user_id' in session:
            return
        session_id = GuestActivity.get_session_id()
        owns_connection = conn is None
        if owns_connection:
            conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("INSERT INTO guest_views (session_id, material_id) VALUES (?, ?)", (session_id, material_id))
            if owns_connection:
                conn.commit()
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def record_download(material_id, conn=None):
        if 'user_id' in session:
            return
        session_id = GuestActivity.get_session_id()
        owns_connection = conn is None
        if owns_connection:
            conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("INSERT INTO guest_downloads (session_id, material_id) VALUES (?, ?)", (session_id, material_id))
            if owns_connection:
                conn.commit()
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()
