from utils.cache import cache_get, cache_invalidate, cache_set
from utils.database import get_connection, get_readonly_connection, get_cursor, close_cursor
from datetime import datetime

class Subject:
    @staticmethod
    def create(name, code, description='', icon='fa-book'):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "INSERT INTO subjects (name, code, description, icon) VALUES (?, ?, ?, ?)",
                (name, code, description, icon)
            )
            conn.commit()
            subject_id = cursor.lastrowid
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('subjects:', 'materials:', 'homepage:')
        if subject_id:
            try:
                from utils.web_push import notify_subject_published
                notify_subject_published(subject_id, name, code)
            except Exception:
                pass
        return subject_id

    @staticmethod
    def get_by_id(subject_id, conn=None):
        cache_key = f'subjects:id={int(subject_id)}'
        cached = cache_get(cache_key)
        if cached is not None:
            return cached
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,))
            row = cursor.fetchone()
            if row is not None:
                cache_set(cache_key, dict(row), ttl=120)
            return row
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_by_code(code):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM subjects WHERE code = ?", (code,))
            return cursor.fetchone()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_all(active_only=True, conn=None):
        cache_key = f'subjects:all:active={int(bool(active_only))}'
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
            if active_only:
                cursor.execute("SELECT * FROM subjects WHERE is_active = 1 ORDER BY name ASC")
            else:
                cursor.execute("SELECT * FROM subjects ORDER BY name ASC")
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=120)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_homepage_list(limit=6, conn=None):
        cache_key = f'subjects:homepage:limit={int(limit)}'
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
            cursor.execute(
                "SELECT id, name, code, "
                "(SELECT COUNT(*) FROM subjects WHERE is_active = 1) "
                "AS total_subjects "
                "FROM subjects WHERE is_active = 1 "
                "ORDER BY name ASC LIMIT ?",
                (limit,),
            )
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_all_with_material_counts():
        cache_key = 'subjects:with_counts'
        cached = cache_get(cache_key)
        if cached is not None:
            return cached
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("""
                SELECT s.*, COUNT(m.id) AS material_count
                FROM subjects s
                LEFT JOIN materials m
                    ON m.subject_id = s.id AND m.is_active = 1
                WHERE s.is_active = 1
                GROUP BY s.id
                ORDER BY s.name ASC
            """)
            rows = cursor.fetchall()
            cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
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
                where.append("(name LIKE ? OR code LIKE ?)")
                params.extend([f"%{search}%", f"%{search}%"])
            if status == 'active':
                where.append("is_active = 1")
            elif status == 'inactive':
                where.append("is_active = 0")
            where_clause = "WHERE " + " AND ".join(where) if where else ""
            cursor = get_cursor(conn)
            cursor.execute(f"SELECT * FROM subjects {where_clause} ORDER BY created_at DESC LIMIT ? OFFSET ?", params + [per_page, offset])
            subjects = cursor.fetchall()
            cursor.execute(f"SELECT COUNT(*) as total FROM subjects {where_clause}", params)
            total = cursor.fetchone()['total']
            return subjects, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def update(subject_id, **kwargs):
        conn = get_connection()
        cursor = None
        was_active = False
        existing_name = ''
        existing_code = ''
        try:
            allowed = ['name', 'code', 'description', 'icon', 'is_active']
            fields = []
            values = []
            for key, value in kwargs.items():
                if key in allowed:
                    fields.append(f"{key} = ?")
                    values.append(value)
            if not fields:
                return
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT name, code, is_active FROM subjects WHERE id = ?",
                (subject_id,),
            )
            existing = cursor.fetchone()
            if existing:
                was_active = bool(existing.get('is_active'))
                existing_name = existing.get('name') or ''
                existing_code = existing.get('code') or ''
            values.append(subject_id)
            cursor.execute(f"UPDATE subjects SET {', '.join(fields)} WHERE id = ?", values)
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('subjects:', 'materials:', 'homepage:')
        if not was_active and kwargs.get('is_active'):
            try:
                from utils.web_push import notify_subject_published
                notify_subject_published(
                    subject_id,
                    kwargs.get('name') or existing_name,
                    kwargs.get('code') or existing_code,
                )
            except Exception:
                pass

    @staticmethod
    def delete(subject_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('subjects:', 'materials:', 'homepage:')

    @staticmethod
    def get_material_count(subject_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT COUNT(*) as count FROM materials WHERE subject_id = ? AND is_active = 1", (subject_id,))
            return cursor.fetchone()['count']
        finally:
            close_cursor(cursor)
            conn.close()

class Category:
    @staticmethod
    def get_all(active_only=True, conn=None):
        cache_key = 'categories:all'
        cached = cache_get(cache_key)
        if cached is not None:
            return cached
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM categories ORDER BY name ASC")
            rows = cursor.fetchall()
            cache_set(cache_key, [dict(r) for r in rows], ttl=300)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_by_id(category_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM categories WHERE id = ?", (category_id,))
            return cursor.fetchone()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_by_name(name):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM categories WHERE name = ?", (name,))
            return cursor.fetchone()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def create(name, description=''):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("INSERT INTO categories (name, description) VALUES (?, ?)", (name, description))
            conn.commit()
            category_id = cursor.lastrowid
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('categories:', 'materials:', 'homepage:')
        return category_id

    @staticmethod
    def update(category_id, **kwargs):
        conn = get_connection()
        cursor = None
        try:
            allowed = ['name', 'description']
            fields = []
            values = []
            for key, value in kwargs.items():
                if key in allowed:
                    fields.append(f"{key} = ?")
                    values.append(value)
            if not fields:
                return
            values.append(category_id)
            cursor = get_cursor(conn)
            cursor.execute(f"UPDATE categories SET {', '.join(fields)} WHERE id = ?", values)
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('categories:', 'materials:', 'homepage:')

    @staticmethod
    def delete(category_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM categories WHERE id = ?", (category_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('categories:', 'materials:', 'homepage:')
