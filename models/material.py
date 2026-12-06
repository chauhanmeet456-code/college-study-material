from utils.cache import cache_get, cache_invalidate, cache_set
from utils.database import get_connection, get_readonly_connection, get_cursor, close_cursor
from datetime import datetime
from config import Config

class Material:
    @staticmethod
    def create(title, description, subject_id, category_id, file_name, file_path, file_type, file_size, uploaded_by=None, is_featured=0, is_active=1):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "INSERT INTO materials (title, description, subject_id, category_id, file_name, file_path, file_type, file_size, uploaded_by, is_featured, is_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (title, description, subject_id, category_id, file_name, file_path, file_type, file_size, uploaded_by, is_featured, is_active)
            )
            conn.commit()
            material_id = cursor.lastrowid
        finally:
            close_cursor(cursor)
            conn.close()
        if is_active:
            from models.notification import notify_material_published
            notify_material_published(material_id)
        cache_invalidate('materials:', 'subjects:with_counts', 'homepage:')
        return material_id

    @staticmethod
    def search_suggestions(query, limit=8):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            escaped = query.replace('!', '!!').replace('%', '!%').replace('_', '!_')
            pattern = '%{}%'.format(escaped)
            cursor.execute(
                "SELECT m.id, m.title, c.name AS category_name, s.name AS subject_name "
                "FROM materials m "
                "JOIN categories c ON c.id = m.category_id "
                "JOIN subjects s ON s.id = m.subject_id "
                "WHERE m.is_active = 1 AND "
                "(m.title LIKE ? ESCAPE '!' OR m.description LIKE ? ESCAPE '!') "
                "AND s.is_active = 1 "
                "ORDER BY m.uploaded_at DESC LIMIT ?",
                (pattern, pattern, limit),
            )
            materials = cursor.fetchall()
            cursor.execute(
                "SELECT id, name FROM subjects WHERE is_active = 1 "
                "AND name LIKE ? ESCAPE '!' ORDER BY name ASC LIMIT ?",
                (pattern, limit),
            )
            subjects = cursor.fetchall()
            results = [
                {
                    'title': material['title'],
                    'type': material['category_name'],
                    'subtitle': material['subject_name'],
                    'url': '/material/{}'.format(material['id']),
                }
                for material in materials
            ]
            results.extend({
                'title': subject['name'],
                'type': 'Subject',
                'url': '/subject/{}'.format(subject['id']),
            } for subject in subjects)
            return results[:limit]
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_by_id(material_id, conn=None):
        cache_key = f'materials:id={int(material_id)}'
        cached = cache_get(cache_key)
        if cached is not None:
            return cached
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM materials WHERE id = ?", (material_id,))
            row = cursor.fetchone()
            if row is not None:
                cache_set(cache_key, dict(row), ttl=60)
            return row
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_all(filters=None, sort='latest', page=1, per_page=12):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = ["m.is_active = 1"]
            params = []
            if filters:
                if filters.get('subject_id'):
                    where.append("m.subject_id = ?")
                    params.append(filters['subject_id'])
                if filters.get('category_id'):
                    where.append("m.category_id = ?")
                    params.append(filters['category_id'])
                if filters.get('file_type'):
                    where.append("m.file_type = ?")
                    params.append(filters['file_type'])
                if filters.get('search'):
                    where.append("(m.title LIKE ? OR m.description LIKE ?)")
                    params.extend([f"%{filters['search']}%", f"%{filters['search']}%"])
            where_clause = "WHERE " + " AND ".join(where)
            sort_clause = "ORDER BY m.uploaded_at DESC"
            if sort == 'oldest':
                sort_clause = "ORDER BY m.uploaded_at ASC"
            elif sort == 'most_downloaded':
                sort_clause = "ORDER BY m.download_count DESC"
            elif sort == 'most_viewed':
                sort_clause = "ORDER BY m.view_count DESC"
            elif sort == 'a_z':
                sort_clause = "ORDER BY m.title ASC"
            cursor = get_cursor(conn)
            cursor.execute(f"""
                SELECT m.*, s.name as subject_name, s.code as subject_code, c.name as category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                {where_clause}
                {sort_clause}
                LIMIT ? OFFSET ?
            """, params + [per_page, offset])
            materials = cursor.fetchall()
            if page == 1 and len(materials) < per_page:
                total = len(materials)
            else:
                cursor.execute(f"SELECT COUNT(*) as total FROM materials m {where_clause}", params)
                total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_featured(limit=6, conn=None):
        cache_key = f'materials:featured:limit={int(limit)}'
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
            cursor.execute("""
                SELECT m.id, m.title,
                       COALESCE(SUBSTR(m.description, 1, 81), '') AS description,
                       m.view_count, m.download_count,
                       s.name AS subject_name, s.code AS subject_code,
                       c.name AS category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE m.is_featured = 1 AND m.is_active = 1
                ORDER BY m.uploaded_at DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_latest(limit=6, conn=None):
        cache_key = f'materials:latest:limit={int(limit)}'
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
            cursor.execute("""
                SELECT m.id, m.title,
                       COALESCE(SUBSTR(m.description, 1, 81), '') AS description,
                       m.view_count, m.download_count,
                       s.name AS subject_name, s.code AS subject_code,
                       c.name AS category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE m.is_active = 1
                ORDER BY m.uploaded_at DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_homepage_counts(conn=None):
        cache_key = 'materials:homepage_counts'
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
            cursor.execute("""
                SELECT
                    COUNT(CASE WHEN m.is_active = 1 THEN 1 END)
                        AS total_materials,
                    COUNT(CASE WHEN m.is_active = 1 AND c.name = 'Notes'
                        THEN 1 END) AS total_notes,
                    (SELECT COUNT(*) FROM users WHERE is_active = 1)
                        AS total_students
                FROM materials m
                LEFT JOIN categories c ON c.id = m.category_id
            """)
            row = cursor.fetchone() or {}
            if owns_connection:
                cache_set(cache_key, dict(row), ttl=45)
            return row
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_popular(limit=6, conn=None):
        cache_key = f'materials:popular:limit={int(limit)}'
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
            cursor.execute("""
                SELECT m.id, m.title,
                       COALESCE(SUBSTR(m.description, 1, 81), '') AS description,
                       m.view_count, m.download_count,
                       s.name AS subject_name, s.code AS subject_code,
                       c.name AS category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE m.is_active = 1
                ORDER BY m.view_count DESC, m.uploaded_at DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            if owns_connection:
                cache_set(cache_key, [dict(r) for r in rows], ttl=60)
            return rows
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_recently_viewed(session_id, limit=6, conn=None):
        if not session_id:
            return []
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("""
                SELECT m.id, m.title,
                       COALESCE(SUBSTR(m.description, 1, 81), '') AS description,
                       m.view_count, m.download_count,
                       s.name AS subject_name, s.code AS subject_code,
                       c.name AS category_name, recent.viewed_at
                FROM (
                    SELECT material_id, MAX(viewed_at) AS viewed_at
                    FROM guest_views
                    WHERE session_id = ?
                    GROUP BY material_id
                ) recent
                JOIN materials m ON m.id = recent.material_id
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE m.is_active = 1
                ORDER BY recent.viewed_at DESC, m.id DESC
                LIMIT ?
            """, (session_id, limit))
            return cursor.fetchall()
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_by_category(category_id, page=1, per_page=12):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            cursor = get_cursor(conn)
            cursor.execute("""
                SELECT m.*, s.name as subject_name, s.code as subject_code, c.name as category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE m.category_id = ? AND m.is_active = 1
                ORDER BY m.uploaded_at DESC
                LIMIT ? OFFSET ?
            """, (category_id, per_page, offset))
            materials = cursor.fetchall()
            if page == 1 and len(materials) < per_page:
                total = len(materials)
            else:
                cursor.execute("SELECT COUNT(*) as total FROM materials WHERE category_id = ? AND is_active = 1", (category_id,))
                total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def get_by_category_name(category_name, page=1, per_page=12, subject_id=None, conn=None):
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = ["c.name = ?", "m.is_active = 1"]
            params = [category_name]
            if subject_id:
                where.append("m.subject_id = ?")
                params.append(subject_id)
            where_clause = "WHERE " + " AND ".join(where)

            cursor = get_cursor(conn)
            cursor.execute(f"""
                SELECT m.*, s.name as subject_name, s.code as subject_code,
                       c.name as category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                {where_clause}
                ORDER BY m.uploaded_at DESC
                LIMIT ? OFFSET ?
            """, params + [per_page, offset])
            materials = cursor.fetchall()
            if page == 1 and len(materials) < per_page:
                total = len(materials)
            else:
                cursor.execute(f"""
                    SELECT COUNT(*) AS total
                    FROM materials m
                    JOIN categories c ON m.category_id = c.id
                    {where_clause}
                """, params)
                total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_by_subject(subject_id, category_id=None, page=1, per_page=12, conn=None):
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = ["m.subject_id = ?", "m.is_active = 1"]
            params = [subject_id]
            if category_id:
                where.append("m.category_id = ?")
                params.append(category_id)
            where_clause = "WHERE " + " AND ".join(where)
            cursor = get_cursor(conn)
            cursor.execute(f"""
                SELECT m.*, s.name as subject_name, s.code as subject_code, c.name as category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                {where_clause}
                ORDER BY m.uploaded_at DESC
                LIMIT ? OFFSET ?
            """, params + [per_page, offset])
            materials = cursor.fetchall()
            if page == 1 and len(materials) < per_page:
                total = len(materials)
            else:
                cursor.execute(f"SELECT COUNT(*) as total FROM materials m {where_clause}", params)
                total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def increment_view(material_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("UPDATE materials SET view_count = view_count + 1 WHERE id = ?", (material_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate(f'materials:id={int(material_id)}', 'materials:popular:', 'materials:latest:', 'materials:featured:', 'homepage:')

    @staticmethod
    def increment_download(material_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("UPDATE materials SET download_count = download_count + 1 WHERE id = ?", (material_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate(f'materials:id={int(material_id)}', 'materials:popular:', 'materials:latest:', 'materials:featured:', 'homepage:')

    @staticmethod
    def record_view_event(material_id, guest_session_id=None):
        """Increment view count and optionally log a guest view in one transaction."""
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            if guest_session_id and Config.USE_POSTGRES:
                cursor.execute(
                    "WITH upd AS ("
                    "UPDATE materials SET view_count = view_count + 1 WHERE id = %s RETURNING id"
                    ") "
                    "INSERT INTO guest_views (session_id, material_id) "
                    "SELECT %s, id FROM upd",
                    (material_id, guest_session_id),
                )
            else:
                cursor.execute(
                    "UPDATE materials SET view_count = view_count + 1 WHERE id = ?",
                    (material_id,),
                )
                if guest_session_id:
                    cursor.execute(
                        "INSERT INTO guest_views (session_id, material_id) VALUES (?, ?)",
                        (guest_session_id, material_id),
                    )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate(f'materials:id={int(material_id)}', 'materials:popular:', 'materials:latest:', 'materials:featured:', 'homepage:')

    @staticmethod
    def record_download_event(material_id, guest_session_id=None):
        """Increment download count and optionally log a guest download in one transaction."""
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            if guest_session_id and Config.USE_POSTGRES:
                cursor.execute(
                    "WITH upd AS ("
                    "UPDATE materials SET download_count = download_count + 1 WHERE id = %s RETURNING id"
                    ") "
                    "INSERT INTO guest_downloads (session_id, material_id) "
                    "SELECT %s, id FROM upd",
                    (material_id, guest_session_id),
                )
            else:
                cursor.execute(
                    "UPDATE materials SET download_count = download_count + 1 WHERE id = ?",
                    (material_id,),
                )
                if guest_session_id:
                    cursor.execute(
                        "INSERT INTO guest_downloads (session_id, material_id) VALUES (?, ?)",
                        (guest_session_id, material_id),
                    )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate(f'materials:id={int(material_id)}', 'materials:popular:', 'materials:latest:', 'materials:featured:', 'homepage:')

    @staticmethod
    def update(material_id, **kwargs):
        allowed = [
            'title', 'description', 'subject_id', 'category_id',
            'is_featured', 'is_active', 'file_name', 'file_path',
            'file_type', 'file_size',
        ]
        fields = [
            (key, value) for key, value in kwargs.items()
            if key in allowed
        ]
        if not fields:
            return
        conn = get_connection()
        cursor = None
        was_active = False
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT is_active FROM materials WHERE id = ?", (material_id,))
            existing = cursor.fetchone()
            was_active = bool(existing and existing.get('is_active'))
            values = []
            update_fields = []
            for key, value in fields:
                update_fields.append(f"{key} = ?")
                values.append(value)
            values.append(material_id)
            cursor.execute(f"UPDATE materials SET {', '.join(update_fields)} WHERE id = ?", values)
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        if not was_active and kwargs.get('is_active'):
            from models.notification import notify_material_published
            notify_material_published(material_id)
        cache_invalidate('materials:', 'subjects:with_counts', 'homepage:')

    @staticmethod
    def update_file(material_id, file_name, file_path, file_type, file_size):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "UPDATE materials SET file_name = ?, file_path = ?, file_type = ?, file_size = ? WHERE id = ?",
                (file_name, file_path, file_type, file_size, material_id)
            )
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('materials:', 'subjects:with_counts', 'homepage:')

    @staticmethod
    def delete(material_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM materials WHERE id = ?", (material_id,))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()
        cache_invalidate('materials:', 'subjects:with_counts', 'homepage:')

    @staticmethod
    def get_all_admin(search='', subject_id=None, category_id=None, featured=None, status='all', page=1, per_page=10):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            where = []
            params = []
            if search:
                where.append("(m.title LIKE ? OR m.description LIKE ?)")
                params.extend([f"%{search}%", f"%{search}%"])
            if subject_id:
                where.append("m.subject_id = ?")
                params.append(subject_id)
            if category_id:
                where.append("m.category_id = ?")
                params.append(category_id)
            if featured is not None:
                where.append("m.is_featured = ?")
                params.append(featured)
            if status == 'active':
                where.append("m.is_active = 1")
            elif status == 'inactive':
                where.append("m.is_active = 0")
            where_clause = "WHERE " + " AND ".join(where) if where else ""
            cursor = get_cursor(conn)
            cursor.execute(f"""
                SELECT m.*, s.name as subject_name, c.name as category_name
                FROM materials m
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                {where_clause}
                ORDER BY m.uploaded_at DESC
                LIMIT ? OFFSET ?
            """, params + [per_page, offset])
            materials = cursor.fetchall()
            cursor.execute(f"SELECT COUNT(*) as total FROM materials m {where_clause}", params)
            total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            conn.close()

class Favorite:
    @staticmethod
    def add(user_id, material_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            if Config.USE_SQLITE:
                cursor.execute("INSERT OR IGNORE INTO favorites (user_id, material_id) VALUES (?, ?)", (user_id, material_id))
            elif Config.USE_POSTGRES:
                cursor.execute("INSERT INTO favorites (user_id, material_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (user_id, material_id))
            else:
                cursor.execute("INSERT IGNORE INTO favorites (user_id, material_id) VALUES (%s, %s)", (user_id, material_id))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def remove(user_id, material_id):
        conn = get_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("DELETE FROM favorites WHERE user_id = ? AND material_id = ?", (user_id, material_id))
            conn.commit()
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def is_favorited(user_id, material_id, conn=None):
        owns_connection = conn is None
        if owns_connection:
            conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute("SELECT * FROM favorites WHERE user_id = ? AND material_id = ?", (user_id, material_id))
            return cursor.fetchone() is not None
        finally:
            close_cursor(cursor)
            if owns_connection:
                conn.close()

    @staticmethod
    def get_by_user(user_id, page=1, per_page=12):
        conn = get_readonly_connection()
        cursor = None
        try:
            offset = (page - 1) * per_page
            cursor = get_cursor(conn)
            cursor.execute("""
                SELECT m.*, s.name as subject_name, s.code as subject_code, c.name as category_name
                FROM materials m
                JOIN favorites f ON m.id = f.material_id
                JOIN subjects s ON m.subject_id = s.id
                JOIN categories c ON m.category_id = c.id
                WHERE f.user_id = ? AND m.is_active = 1
                ORDER BY f.created_at DESC
                LIMIT ? OFFSET ?
            """, (user_id, per_page, offset))
            materials = cursor.fetchall()
            cursor.execute("SELECT COUNT(*) as total FROM favorites WHERE user_id = ?", (user_id,))
            total = cursor.fetchone()['total']
            return materials, total
        finally:
            close_cursor(cursor)
            conn.close()

    @staticmethod
    def count_by_user(user_id):
        conn = get_readonly_connection()
        cursor = None
        try:
            cursor = get_cursor(conn)
            cursor.execute(
                "SELECT COUNT(*) as total FROM favorites WHERE user_id = ?",
                (user_id,),
            )
            return cursor.fetchone()['total']
        finally:
            close_cursor(cursor)
            conn.close()
