import os
from config import Config

def init_sqlite():
    if Config.IS_RENDER:
        raise RuntimeError("SQLite initialization is disabled in Render production.")
    if not Config.USE_SQLITE:
        if Config.USE_POSTGRES:
            backend = "PostgreSQL"
        elif any(os.getenv(key) for key in ("DB_HOST", "DB_NAME", "DB_USER")):
            backend = "MySQL"
        else:
            backend = "no local database"
        raise RuntimeError(
            "SQLite initialization requires USE_SQLITE=true and cannot run "
            "while {} is configured.".format(backend)
        )
    
    os.makedirs(os.path.dirname(Config.SQLITE_DB), exist_ok=True)
    import sqlite3
    conn = sqlite3.connect(Config.SQLITE_DB)
    cursor = conn.cursor()
    
    cursor.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            profile_image VARCHAR(255) DEFAULT 'default.png',
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME DEFAULT NULL,
            deleted_by_user INTEGER DEFAULT 0,
            deletion_requested_at DATETIME DEFAULT NULL,
            deletion_processed DATETIME DEFAULT NULL
        );
        
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            username VARCHAR(50) UNIQUE NOT NULL,
            email VARCHAR(100) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            profile_image VARCHAR(255) DEFAULT 'default.png',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login DATETIME DEFAULT NULL,
            reset_token VARCHAR(255) DEFAULT NULL,
            reset_token_expires_at DATETIME DEFAULT NULL
        );
        
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) UNIQUE NOT NULL,
            description TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        
        INSERT OR IGNORE INTO categories (name, description) VALUES
        ('Notes', 'Class notes and lecture notes'),
        ('Assignment', 'Assignments and homework'),
        ('Book', 'Reference books and textbooks'),
        ('Practical', 'Lab practicals and experiments'),
        ('Question Paper', 'Previous year question papers'),
        ('Important Question', 'Important questions for exams'),
        ('Syllabus', 'Subject syllabus'),
        ('Other', 'Other study materials');
        
        CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            code VARCHAR(50) UNIQUE NOT NULL,
            description TEXT,
            icon VARCHAR(50) DEFAULT 'fa-book',
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE TABLE IF NOT EXISTS materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title VARCHAR(255) NOT NULL,
            description TEXT,
            subject_id INTEGER NOT NULL,
            category_id INTEGER NOT NULL,
            file_name VARCHAR(255) NOT NULL,
            file_path VARCHAR(500) NOT NULL,
            file_type VARCHAR(50),
            file_size INTEGER DEFAULT 0,
            uploaded_by INTEGER DEFAULT NULL,
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            download_count INTEGER DEFAULT 0,
            view_count INTEGER DEFAULT 0,
            is_featured INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
            FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE,
            FOREIGN KEY (uploaded_by) REFERENCES admins(id) ON DELETE SET NULL
        );
        
        CREATE TABLE IF NOT EXISTS favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            material_id INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE,
            UNIQUE(user_id, material_id)
        );
        
        CREATE TABLE IF NOT EXISTS contact_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) NOT NULL,
            subject VARCHAR(255) NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title VARCHAR(255) NOT NULL,
            description TEXT,
            is_active INTEGER DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE TABLE IF NOT EXISTS guest_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id VARCHAR(255) NOT NULL,
            material_id INTEGER NOT NULL,
            viewed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
        );
        
        CREATE TABLE IF NOT EXISTS guest_downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id VARCHAR(255) NOT NULL,
            material_id INTEGER NOT NULL,
            downloaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
        );
        
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key VARCHAR(100) UNIQUE NOT NULL,
            value TEXT,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        
        INSERT OR IGNORE INTO settings (key, value) VALUES
        ('site_name', 'StudyHub'),
        ('site_description', 'Your one-stop destination for all 3rd year college study materials.'),
        ('contact_email', 'support@studyhub.edu'),
        ('support_email', 'support@studyhub.edu'),
        ('footer_text', 'StudyHub. All rights reserved.');
        
        -- Insert additional settings if they don't exist
        INSERT OR IGNORE INTO settings (key, value) VALUES ('organization_name', 'StudyHub');
        INSERT OR IGNORE INTO settings (key, value) VALUES ('address', 'Sathvara Vidhyarthi Bhavan Vadaj Ahmedabad');
        INSERT OR IGNORE INTO settings (key, value) VALUES ('phone', '+91 79906 82016');
        INSERT OR IGNORE INTO settings (key, value) VALUES ('latitude', '23.0225');
        INSERT OR IGNORE INTO settings (key, value) VALUES ('longitude', '72.5714');
        INSERT OR IGNORE INTO settings (key, value) VALUES ('office_hours', '9:00 AM - 6:00 PM, Monday to Friday');

        -- ==========================================================
        -- Login session management and security audit tables
        -- ==========================================================

        CREATE TABLE IF NOT EXISTS user_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            session_token_hash VARCHAR(64) NOT NULL,
            device_name VARCHAR(255) DEFAULT NULL,
            browser_name VARCHAR(100) DEFAULT NULL,
            operating_system VARCHAR(100) DEFAULT NULL,
            ip_address VARCHAR(45) DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_activity_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            expires_at DATETIME DEFAULT NULL,
            revoked_at DATETIME DEFAULT NULL,
            logout_at DATETIME DEFAULT NULL,
             status VARCHAR(20) DEFAULT 'active',
             termination_reason TEXT DEFAULT NULL,
             ended_by_admin INTEGER DEFAULT 0,
             FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
         );
        
        CREATE INDEX IF NOT EXISTS idx_user_sessions_user_id ON user_sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_user_sessions_token ON user_sessions(session_token_hash);
        CREATE INDEX IF NOT EXISTS idx_user_sessions_status ON user_sessions(status);
        CREATE INDEX IF NOT EXISTS idx_user_sessions_expires_at ON user_sessions(expires_at);

        CREATE TABLE IF NOT EXISTS pending_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_email VARCHAR(255) NOT NULL,
            subject VARCHAR(255) NOT NULL,
            body TEXT NOT NULL,
            purpose VARCHAR(50),
            related_id INTEGER,
            dedupe_key VARCHAR(255),
            attempt INTEGER DEFAULT 0,
            status VARCHAR(20) DEFAULT 'pending',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_attempt_at DATETIME DEFAULT NULL,
            retryable INTEGER DEFAULT 1,
            next_attempt_at DATETIME DEFAULT NULL,
            claimed_at DATETIME DEFAULT NULL,
            last_error VARCHAR(100) DEFAULT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pending_notif_dedupe ON pending_notifications(dedupe_key, status);
        CREATE INDEX IF NOT EXISTS idx_pending_notif_status ON pending_notifications(status, created_at);

        CREATE TABLE IF NOT EXISTS login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event_type VARCHAR(50) NOT NULL,
            device_description VARCHAR(255) DEFAULT NULL,
            browser_name VARCHAR(100) DEFAULT NULL,
            operating_system VARCHAR(100) DEFAULT NULL,
            ip_address VARCHAR(45) DEFAULT NULL,
            login_method VARCHAR(50) DEFAULT NULL,
            result VARCHAR(20) DEFAULT 'info',
            failure_reason TEXT DEFAULT NULL,
            related_session_id INTEGER DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        
        CREATE INDEX IF NOT EXISTS idx_login_history_user_id ON login_history(user_id);
        CREATE INDEX IF NOT EXISTS idx_login_history_created_at ON login_history(created_at);
        CREATE INDEX IF NOT EXISTS idx_login_history_event_type ON login_history(event_type);
        CREATE INDEX IF NOT EXISTS idx_login_history_result ON login_history(result);

        CREATE TABLE IF NOT EXISTS failed_login_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER DEFAULT NULL,
            email_masked VARCHAR(255) DEFAULT NULL,
            ip_address VARCHAR(45) DEFAULT NULL,
            device_description VARCHAR(255) DEFAULT NULL,
            failure_category VARCHAR(50) DEFAULT 'invalid_credentials',
            rate_limited INTEGER DEFAULT 0,
            attempted_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
        );
        
        CREATE INDEX IF NOT EXISTS idx_failed_attempts_email ON failed_login_attempts(email_masked);
        CREATE INDEX IF NOT EXISTS idx_failed_attempts_ip ON failed_login_attempts(ip_address);
        CREATE INDEX IF NOT EXISTS idx_failed_attempts_time ON failed_login_attempts(attempted_at);

        CREATE TABLE IF NOT EXISTS admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER DEFAULT NULL,
            action VARCHAR(100) NOT NULL,
            target_type VARCHAR(50) DEFAULT NULL,
            target_id INTEGER DEFAULT NULL,
            details TEXT DEFAULT NULL,
            ip_address VARCHAR(45) DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE SET NULL
        );
        
        CREATE INDEX IF NOT EXISTS idx_admin_audit_created_at ON admin_audit_log(created_at);
        CREATE INDEX IF NOT EXISTS idx_admin_audit_admin_id ON admin_audit_log(admin_id);

        CREATE TABLE IF NOT EXISTS admin_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            session_token_hash VARCHAR(128) NOT NULL UNIQUE,
            device_name VARCHAR(255) DEFAULT NULL,
            device_model VARCHAR(120) DEFAULT NULL,
            device_type VARCHAR(40) DEFAULT NULL,
            operating_system VARCHAR(100) DEFAULT NULL,
            browser_name VARCHAR(80) DEFAULT NULL,
            browser_version VARCHAR(64) DEFAULT NULL,
            ip_address VARCHAR(64) DEFAULT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_activity_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            expires_at DATETIME DEFAULT NULL,
            ended_at DATETIME DEFAULT NULL,
            status VARCHAR(32) NOT NULL DEFAULT 'active',
            termination_reason VARCHAR(255) DEFAULT NULL,
            FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_admin_sessions_admin_status ON admin_sessions(admin_id, status);
        CREATE INDEX IF NOT EXISTS idx_admin_sessions_token ON admin_sessions(session_token_hash);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_sessions_one_active ON admin_sessions(admin_id) WHERE status = 'active';

        CREATE TABLE IF NOT EXISTS admin_login_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            session_id INTEGER DEFAULT NULL,
            device_name VARCHAR(255) DEFAULT NULL,
            device_model VARCHAR(120) DEFAULT NULL,
            device_type VARCHAR(40) DEFAULT NULL,
            operating_system VARCHAR(100) DEFAULT NULL,
            browser_name VARCHAR(80) DEFAULT NULL,
            browser_version VARCHAR(64) DEFAULT NULL,
            ip_address VARCHAR(64) DEFAULT NULL,
            login_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_activity_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            logout_at DATETIME DEFAULT NULL,
            session_status VARCHAR(64) NOT NULL DEFAULT 'Currently Active',
            status_code VARCHAR(32) NOT NULL DEFAULT 'active',
            status_reason VARCHAR(255) DEFAULT NULL,
            FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_admin_login_history_admin_login ON admin_login_history(admin_id, login_at DESC);
        CREATE INDEX IF NOT EXISTS idx_admin_login_history_session ON admin_login_history(session_id);

        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscriber_type VARCHAR(16) NOT NULL,
            user_id INTEGER DEFAULT NULL,
            admin_id INTEGER DEFAULT NULL,
            guest_token_hash VARCHAR(64) DEFAULT NULL,
            endpoint TEXT NOT NULL,
            endpoint_hash VARCHAR(64) NOT NULL,
            p256dh VARCHAR(255) NOT NULL,
            auth VARCHAR(255) NOT NULL,
            device_name VARCHAR(255) DEFAULT 'Unknown Device',
            user_agent VARCHAR(512) DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            failure_count INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_used_at DATETIME DEFAULT NULL,
            UNIQUE(subscriber_type, endpoint_hash),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_push_subs_user_active ON push_subscriptions(subscriber_type, user_id, is_active);
        CREATE INDEX IF NOT EXISTS idx_push_subs_admin_active ON push_subscriptions(subscriber_type, admin_id, is_active);
        CREATE INDEX IF NOT EXISTS idx_push_subs_guest_active ON push_subscriptions(subscriber_type, guest_token_hash, is_active);

        CREATE TABLE IF NOT EXISTS admin_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            title VARCHAR(255) NOT NULL,
            message TEXT NOT NULL,
            link VARCHAR(500) DEFAULT NULL,
            dedupe_key VARCHAR(180) DEFAULT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE,
            UNIQUE(admin_id, dedupe_key)
        );
        CREATE INDEX IF NOT EXISTS idx_admin_notifications_admin_read_created ON admin_notifications(admin_id, is_read, created_at DESC);

        CREATE TABLE IF NOT EXISTS push_onboarding_state (
            principal_key VARCHAR(96) PRIMARY KEY,
            dismissed_until DATETIME DEFAULT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS admin_push_preferences (
            admin_id INTEGER PRIMARY KEY,
            notify_registrations INTEGER NOT NULL DEFAULT 1,
            notify_user_logins INTEGER NOT NULL DEFAULT 1,
            notify_messages INTEGER NOT NULL DEFAULT 1,
            notify_b2_cleanup INTEGER NOT NULL DEFAULT 1,
            notify_content_updates INTEGER NOT NULL DEFAULT 1,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS pending_storage_deletions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            object_key VARCHAR(500) NOT NULL UNIQUE,
            file_path VARCHAR(500) NOT NULL,
            source_type VARCHAR(32) NOT NULL DEFAULT 'subject',
            source_id INTEGER DEFAULT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            attempt INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            retryable INTEGER NOT NULL DEFAULT 1,
            next_attempt_at DATETIME DEFAULT NULL,
            claimed_at DATETIME DEFAULT NULL,
            last_attempt_at DATETIME DEFAULT NULL,
            last_error VARCHAR(255) DEFAULT NULL,
            failure_notified INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_pending_storage_deletions_status_next
            ON pending_storage_deletions(status, retryable, next_attempt_at);
        
        CREATE TRIGGER IF NOT EXISTS update_subjects_updated_at
        AFTER UPDATE ON subjects
        FOR EACH ROW
        BEGIN
            UPDATE subjects SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;
        
        CREATE TRIGGER IF NOT EXISTS update_materials_updated_at
        AFTER UPDATE ON materials
        FOR EACH ROW
        BEGIN
            UPDATE materials SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.id;
        END;
    """)
    
    # Add new columns to existing tables if they don't exist
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN deleted_by_user INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN deletion_requested_at DATETIME DEFAULT NULL")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN deletion_processed DATETIME DEFAULT NULL")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE admins ADD COLUMN reset_token VARCHAR(255) DEFAULT NULL")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE admins ADD COLUMN reset_token_expires_at DATETIME DEFAULT NULL")
    except sqlite3.OperationalError:
        pass

    # Session management columns for user_sessions (added after the initial
    # release of the session system).
    for column, dtype in (
        ('browser_name', "VARCHAR(100) DEFAULT NULL"),
        ('operating_system', "VARCHAR(100) DEFAULT NULL"),
        ('device_name', "VARCHAR(255) DEFAULT NULL"),
        ('termination_reason', "TEXT DEFAULT NULL"),
        ('ended_by_admin', "INTEGER DEFAULT 0"),
        ('created_at', "DATETIME DEFAULT CURRENT_TIMESTAMP"),
        ('last_activity_at', "DATETIME DEFAULT CURRENT_TIMESTAMP"),
        ('expires_at', "DATETIME DEFAULT NULL"),
    ):
        try:
            cursor.execute(f"ALTER TABLE user_sessions ADD COLUMN {column} {dtype}")
        except sqlite3.OperationalError:
            pass

    for column, dtype in (
        ('retryable', "INTEGER DEFAULT 1"),
        ('next_attempt_at', "DATETIME DEFAULT NULL"),
        ('claimed_at', "DATETIME DEFAULT NULL"),
        ('last_error', "VARCHAR(100) DEFAULT NULL"),
    ):
        try:
            cursor.execute(
                "ALTER TABLE pending_notifications ADD COLUMN %s %s"
                % (column, dtype)
            )
        except sqlite3.OperationalError:
            pass

    material_columns = {
        row[1] for row in cursor.execute("PRAGMA table_info(materials)").fetchall()
    }
    for index_name, required_columns, index_columns in (
        (
            "idx_materials_category_active_uploaded",
            {"category_id", "is_active", "uploaded_at"},
            "category_id, is_active, uploaded_at DESC",
        ),
        (
            "idx_materials_subject_active",
            {"subject_id", "is_active"},
            "subject_id, is_active",
        ),
        (
            "idx_materials_active_uploaded",
            {"is_active", "uploaded_at"},
            "is_active, uploaded_at DESC",
        ),
    ):
        if required_columns.issubset(material_columns):
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS {} ON materials ({})".format(
                    index_name, index_columns
                )
            )
    conn.commit()
    conn.close()
    print("SQLite database initialized successfully!")


if __name__ == '__main__':
    try:
        init_sqlite()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
