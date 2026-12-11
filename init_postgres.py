"""Initialize the PostgreSQL database schema for StudyHub.

This script creates the database schema using PostgreSQL-compatible DDL.
It does NOT transfer any data - use migrate_to_postgres.py for that.

Usage:
    python init_postgres.py
"""

import os
import sys
import psycopg
from config import Config
from utils.database import authorize_schema_extensions


SCHEMA_SQL = """
-- ==========================================================
-- Core tables
-- ==========================================================

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    profile_image VARCHAR(255) DEFAULT 'default.png',
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login TIMESTAMP DEFAULT NULL,
    deleted_by_user INTEGER DEFAULT 0,
    deletion_requested_at TIMESTAMP DEFAULT NULL,
    deletion_processed TIMESTAMP DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    username VARCHAR(50) UNIQUE NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    profile_image VARCHAR(255) DEFAULT 'current.png',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login TIMESTAMP DEFAULT NULL,
    reset_token VARCHAR(255) DEFAULT NULL,
    reset_token_expires_at TIMESTAMP DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO categories (name, description) VALUES
    ('Notes', 'Class notes and lecture notes'),
    ('Assignment', 'Assignments and homework'),
    ('Book', 'Reference books and textbooks'),
    ('Practical', 'Lab practicals and experiments'),
    ('Question Paper', 'Previous year question papers'),
    ('Important Question', 'Important questions for exams'),
    ('Syllabus', 'Subject syllabus'),
    ('Other', 'Other study materials')
ON CONFLICT (name) DO NOTHING;

CREATE TABLE IF NOT EXISTS subjects (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    code VARCHAR(50) UNIQUE NOT NULL,
    description TEXT,
    icon VARCHAR(50) DEFAULT 'fa-book',
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS materials (
    id SERIAL PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    description TEXT,
    subject_id INTEGER NOT NULL,
    category_id INTEGER NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    file_path VARCHAR(500) NOT NULL,
    file_type VARCHAR(50),
    file_size INTEGER DEFAULT 0,
    uploaded_by INTEGER DEFAULT NULL,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    download_count INTEGER DEFAULT 0,
    view_count INTEGER DEFAULT 0,
    is_featured INTEGER DEFAULT 0,
    is_active INTEGER DEFAULT 1,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE,
    FOREIGN KEY (uploaded_by) REFERENCES admins(id) ON DELETE SET NULL
);

DO $studyhub$
BEGIN
    IF (
        SELECT COUNT(*) = 3
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'materials'
          AND column_name IN ('category_id', 'is_active', 'uploaded_at')
    ) THEN
        CREATE INDEX IF NOT EXISTS idx_materials_category_active_uploaded
            ON materials(category_id, is_active, uploaded_at DESC);
        CREATE INDEX IF NOT EXISTS idx_materials_active_uploaded
            ON materials(is_active, uploaded_at DESC);
    END IF;
    IF (
        SELECT COUNT(*) = 2
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'materials'
          AND column_name IN ('subject_id', 'is_active')
    ) THEN
        CREATE INDEX IF NOT EXISTS idx_materials_subject_active
            ON materials(subject_id, is_active);
        CREATE INDEX IF NOT EXISTS idx_materials_subject_active_uploaded
            ON materials(subject_id, is_active, uploaded_at DESC);
        CREATE INDEX IF NOT EXISTS idx_materials_featured_active_uploaded
            ON materials(is_featured, is_active, uploaded_at DESC);
        CREATE INDEX IF NOT EXISTS idx_materials_active_views_uploaded
            ON materials(is_active, view_count DESC, uploaded_at DESC);
    END IF;
END
$studyhub$;

CREATE TABLE IF NOT EXISTS favorites (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    material_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE,
    UNIQUE(user_id, material_id)
);

CREATE TABLE IF NOT EXISTS contact_messages (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    message TEXT NOT NULL,
    is_read INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS announcements (
    id SERIAL PRIMARY KEY,
    title VARCHAR(255) NOT NULL,
    description TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS guest_views (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(255) NOT NULL,
    material_id INTEGER NOT NULL,
    viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guest_downloads (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(255) NOT NULL,
    material_id INTEGER NOT NULL,
    downloaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_users_active ON users(is_active);
CREATE INDEX IF NOT EXISTS idx_subjects_active_name ON subjects(is_active, name ASC);
CREATE INDEX IF NOT EXISTS idx_favorites_user_created ON favorites(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_announcements_active ON announcements(is_active);
CREATE INDEX IF NOT EXISTS idx_announcements_active_created ON announcements(is_active, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_guest_views_session_material_viewed ON guest_views(session_id, material_id, viewed_at DESC);
CREATE INDEX IF NOT EXISTS idx_guest_downloads_session ON guest_downloads(session_id);

CREATE TABLE IF NOT EXISTS settings (
    id SERIAL PRIMARY KEY,
    key VARCHAR(100) UNIQUE NOT NULL,
    value TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO settings (key, value) VALUES
    ('site_name', 'StudyHub'),
    ('site_description', 'Your one-stop destination for all 3rd year college study materials.'),
    ('contact_email', 'support@studyhub.edu'),
    ('support_email', 'support@studyhub.edu'),
    ('footer_text', 'StudyHub. All rights reserved.'),
    ('organization_name', 'StudyHub'),
    ('address', 'Sathvara Vidhyarthi Bhavan Vadaj Ahmedabad'),
    ('phone', '+91 79906 82016'),
    ('latitude', '23.0225'),
    ('longitude', '72.5714'),
    ('office_hours', '9:00 AM - 6:00 PM, Monday to Friday')
ON CONFLICT (key) DO NOTHING;

-- ==========================================================
-- Login session management and security audit tables
-- ==========================================================

CREATE TABLE IF NOT EXISTS user_sessions (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    session_token_hash VARCHAR(64) NOT NULL,
    device_name VARCHAR(255) DEFAULT NULL,
    browser_name VARCHAR(100) DEFAULT NULL,
    operating_system VARCHAR(100) DEFAULT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_activity_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP DEFAULT NULL,
    revoked_at TIMESTAMP DEFAULT NULL,
    logout_at TIMESTAMP DEFAULT NULL,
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
    id SERIAL PRIMARY KEY,
    recipient_email VARCHAR(255) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    body TEXT NOT NULL,
    purpose VARCHAR(50),
    related_id INTEGER,
    dedupe_key VARCHAR(255),
    attempt INTEGER DEFAULT 0,
    status VARCHAR(20) DEFAULT 'pending',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_attempt_at TIMESTAMP DEFAULT NULL,
    retryable INTEGER DEFAULT 1,
    next_attempt_at TIMESTAMP DEFAULT NULL,
    claimed_at TIMESTAMP DEFAULT NULL,
    last_error VARCHAR(100) DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_notif_dedupe ON pending_notifications(dedupe_key, status);
CREATE INDEX IF NOT EXISTS idx_pending_notif_status ON pending_notifications(status, created_at);

CREATE TABLE IF NOT EXISTS login_history (
    id SERIAL PRIMARY KEY,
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
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_login_history_user_id ON login_history(user_id);
CREATE INDEX IF NOT EXISTS idx_login_history_created_at ON login_history(created_at);
CREATE INDEX IF NOT EXISTS idx_login_history_event_type ON login_history(event_type);
CREATE INDEX IF NOT EXISTS idx_login_history_result ON login_history(result);

CREATE TABLE IF NOT EXISTS failed_login_attempts (
    id SERIAL PRIMARY KEY,
    user_id INTEGER DEFAULT NULL,
    email_masked VARCHAR(255) DEFAULT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    device_description VARCHAR(255) DEFAULT NULL,
    failure_category VARCHAR(50) DEFAULT 'invalid_credentials',
    rate_limited INTEGER DEFAULT 0,
    attempted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_failed_attempts_email ON failed_login_attempts(email_masked);
CREATE INDEX IF NOT EXISTS idx_failed_attempts_ip ON failed_login_attempts(ip_address);
CREATE INDEX IF NOT EXISTS idx_failed_attempts_time ON failed_login_attempts(attempted_at);

CREATE TABLE IF NOT EXISTS admin_audit_log (
    id SERIAL PRIMARY KEY,
    admin_id INTEGER DEFAULT NULL,
    action VARCHAR(100) NOT NULL,
    target_type VARCHAR(50) DEFAULT NULL,
    target_id INTEGER DEFAULT NULL,
    details TEXT DEFAULT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_created_at ON admin_audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_admin_audit_admin_id ON admin_audit_log(admin_id);

CREATE TABLE IF NOT EXISTS admin_sessions (
    id SERIAL PRIMARY KEY,
    admin_id INTEGER NOT NULL,
    session_token_hash VARCHAR(128) NOT NULL UNIQUE,
    device_name VARCHAR(255) DEFAULT NULL,
    device_model VARCHAR(120) DEFAULT NULL,
    device_type VARCHAR(40) DEFAULT NULL,
    operating_system VARCHAR(100) DEFAULT NULL,
    browser_name VARCHAR(80) DEFAULT NULL,
    browser_version VARCHAR(64) DEFAULT NULL,
    ip_address VARCHAR(64) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_activity_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP DEFAULT NULL,
    ended_at TIMESTAMP DEFAULT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    termination_reason VARCHAR(255) DEFAULT NULL,
    FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_admin_sessions_admin_status ON admin_sessions(admin_id, status);
CREATE INDEX IF NOT EXISTS idx_admin_sessions_token ON admin_sessions(session_token_hash);
CREATE UNIQUE INDEX IF NOT EXISTS uq_admin_sessions_one_active ON admin_sessions(admin_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS admin_login_history (
    id SERIAL PRIMARY KEY,
    admin_id INTEGER NOT NULL,
    session_id INTEGER DEFAULT NULL,
    device_name VARCHAR(255) DEFAULT NULL,
    device_model VARCHAR(120) DEFAULT NULL,
    device_type VARCHAR(40) DEFAULT NULL,
    operating_system VARCHAR(100) DEFAULT NULL,
    browser_name VARCHAR(80) DEFAULT NULL,
    browser_version VARCHAR(64) DEFAULT NULL,
    ip_address VARCHAR(64) DEFAULT NULL,
    login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_activity_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    logout_at TIMESTAMP DEFAULT NULL,
    session_status VARCHAR(64) NOT NULL DEFAULT 'Currently Active',
    status_code VARCHAR(32) NOT NULL DEFAULT 'active',
    status_reason VARCHAR(255) DEFAULT NULL,
    FOREIGN KEY (admin_id) REFERENCES admins(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_admin_login_history_admin_login ON admin_login_history(admin_id, login_at DESC);
CREATE INDEX IF NOT EXISTS idx_admin_login_history_session ON admin_login_history(session_id);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id SERIAL PRIMARY KEY,
    subscriber_type VARCHAR(16) NOT NULL,
    user_id INTEGER DEFAULT NULL REFERENCES users(id) ON DELETE CASCADE,
    admin_id INTEGER DEFAULT NULL REFERENCES admins(id) ON DELETE CASCADE,
    guest_token_hash VARCHAR(64) DEFAULT NULL,
    endpoint TEXT NOT NULL,
    endpoint_hash VARCHAR(64) NOT NULL,
    p256dh VARCHAR(255) NOT NULL,
    auth VARCHAR(255) NOT NULL,
    device_name VARCHAR(255) DEFAULT 'Unknown Device',
    user_agent VARCHAR(512) DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    failure_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_used_at TIMESTAMP DEFAULT NULL,
    UNIQUE(subscriber_type, endpoint_hash)
);
CREATE INDEX IF NOT EXISTS idx_push_subs_user_active ON push_subscriptions(subscriber_type, user_id, is_active);
CREATE INDEX IF NOT EXISTS idx_push_subs_admin_active ON push_subscriptions(subscriber_type, admin_id, is_active);
CREATE INDEX IF NOT EXISTS idx_push_subs_guest_active ON push_subscriptions(subscriber_type, guest_token_hash, is_active);

CREATE TABLE IF NOT EXISTS admin_notifications (
    id SERIAL PRIMARY KEY,
    admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    message TEXT NOT NULL,
    link VARCHAR(500) DEFAULT NULL,
    dedupe_key VARCHAR(180) DEFAULT NULL,
    category VARCHAR(40) NOT NULL DEFAULT 'system',
    priority VARCHAR(16) NOT NULL DEFAULT 'normal',
    push_event_id INTEGER DEFAULT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(admin_id, dedupe_key)
);
ALTER TABLE admin_notifications ADD COLUMN IF NOT EXISTS category VARCHAR(40) NOT NULL DEFAULT 'system';
ALTER TABLE admin_notifications ADD COLUMN IF NOT EXISTS priority VARCHAR(16) NOT NULL DEFAULT 'normal';
ALTER TABLE admin_notifications ADD COLUMN IF NOT EXISTS push_event_id INTEGER DEFAULT NULL;
CREATE INDEX IF NOT EXISTS idx_admin_notifications_admin_read_created ON admin_notifications(admin_id, is_read, created_at DESC);

ALTER TABLE users ADD COLUMN IF NOT EXISTS preferred_language VARCHAR(8) NOT NULL DEFAULT 'en';

CREATE TABLE IF NOT EXISTS user_notifications (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    message TEXT NOT NULL,
    link VARCHAR(500) DEFAULT NULL,
    dedupe_key VARCHAR(180) DEFAULT NULL,
    category VARCHAR(40) NOT NULL DEFAULT 'system',
    image_url VARCHAR(300) DEFAULT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    read_at TIMESTAMP DEFAULT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TIMESTAMP DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, dedupe_key)
);
ALTER TABLE user_notifications ADD COLUMN IF NOT EXISTS category VARCHAR(40) NOT NULL DEFAULT 'system';
ALTER TABLE user_notifications ADD COLUMN IF NOT EXISTS image_url VARCHAR(300) DEFAULT NULL;
ALTER TABLE user_notifications ADD COLUMN IF NOT EXISTS read_at TIMESTAMP DEFAULT NULL;
ALTER TABLE user_notifications ADD COLUMN IF NOT EXISTS is_deleted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_notifications ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP DEFAULT NULL;
CREATE INDEX IF NOT EXISTS idx_user_notifications_user_read_created ON user_notifications(user_id, is_read, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_user_notifications_inbox ON user_notifications(user_id, is_deleted, is_read, created_at DESC);

CREATE TABLE IF NOT EXISTS push_onboarding_state (
    principal_key VARCHAR(96) PRIMARY KEY,
    dismissed_until TIMESTAMP DEFAULT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS admin_push_preferences (
    admin_id INTEGER PRIMARY KEY REFERENCES admins(id) ON DELETE CASCADE,
    notify_registrations INTEGER NOT NULL DEFAULT 1,
    notify_user_logins INTEGER NOT NULL DEFAULT 1,
    notify_messages INTEGER NOT NULL DEFAULT 1,
    notify_b2_cleanup INTEGER NOT NULL DEFAULT 1,
    notify_content_updates INTEGER NOT NULL DEFAULT 1,
    notify_subject_published INTEGER NOT NULL DEFAULT 1,
    notify_material_published INTEGER NOT NULL DEFAULT 1,
    notify_b2_cleanup_failure INTEGER NOT NULL DEFAULT 1,
    notify_b2_cleanup_success INTEGER NOT NULL DEFAULT 1,
    quiet_hours_enabled INTEGER NOT NULL DEFAULT 0,
    quiet_start VARCHAR(5) NOT NULL DEFAULT '22:00',
    quiet_end VARCHAR(5) NOT NULL DEFAULT '07:00',
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
    language VARCHAR(8) NOT NULL DEFAULT 'en',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS notify_subject_published INTEGER NOT NULL DEFAULT 1;
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS notify_material_published INTEGER NOT NULL DEFAULT 1;
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS notify_b2_cleanup_failure INTEGER NOT NULL DEFAULT 1;
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS notify_b2_cleanup_success INTEGER NOT NULL DEFAULT 1;
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS quiet_hours_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS quiet_start VARCHAR(5) NOT NULL DEFAULT '22:00';
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS quiet_end VARCHAR(5) NOT NULL DEFAULT '07:00';
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata';
ALTER TABLE admin_push_preferences ADD COLUMN IF NOT EXISTS language VARCHAR(8) NOT NULL DEFAULT 'en';

CREATE TABLE IF NOT EXISTS push_notification_events (
    id SERIAL PRIMARY KEY,
    event_key VARCHAR(180) UNIQUE,
    audience_type VARCHAR(32) NOT NULL DEFAULT 'user',
    category VARCHAR(40) NOT NULL DEFAULT 'system',
    priority VARCHAR(16) NOT NULL DEFAULT 'normal',
    language VARCHAR(8) NOT NULL DEFAULT 'en',
    title VARCHAR(255) NOT NULL,
    body TEXT NOT NULL,
    url VARCHAR(500) NOT NULL DEFAULT '/',
    tag VARCHAR(80) DEFAULT NULL,
    icon VARCHAR(300) DEFAULT NULL,
    badge VARCHAR(300) DEFAULT NULL,
    image VARCHAR(300) DEFAULT NULL,
    actions_json TEXT DEFAULT NULL,
    admin_event_type VARCHAR(40) DEFAULT NULL,
    target_user_id INTEGER DEFAULT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'pending',
    scheduled_for TIMESTAMP DEFAULT NULL,
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
    next_attempt_at TIMESTAMP DEFAULT NULL,
    claimed_at TIMESTAMP DEFAULT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 4,
    accepted_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    expired_removed_count INTEGER NOT NULL DEFAULT 0,
    last_error VARCHAR(255) DEFAULT NULL,
    created_by_admin_id INTEGER DEFAULT NULL REFERENCES admins(id) ON DELETE SET NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMP DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS idx_push_events_status_next ON push_notification_events(status, next_attempt_at, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_push_events_created ON push_notification_events(created_at DESC);

CREATE TABLE IF NOT EXISTS push_delivery_attempts (
    id SERIAL PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES push_notification_events(id) ON DELETE CASCADE,
    subscription_id INTEGER DEFAULT NULL,
    device_name VARCHAR(255) DEFAULT 'Unknown Device',
    attempt_no INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(32) NOT NULL,
    http_status INTEGER DEFAULT NULL,
    error_summary VARCHAR(255) DEFAULT NULL,
    attempted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_push_attempts_event ON push_delivery_attempts(event_id, attempted_at DESC);

CREATE TABLE IF NOT EXISTS pending_storage_deletions (
    id SERIAL PRIMARY KEY,
    object_key VARCHAR(500) NOT NULL UNIQUE,
    file_path VARCHAR(500) NOT NULL,
    source_type VARCHAR(32) NOT NULL DEFAULT 'subject',
    source_id INTEGER DEFAULT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    retryable INTEGER NOT NULL DEFAULT 1,
    next_attempt_at TIMESTAMP DEFAULT NULL,
    claimed_at TIMESTAMP DEFAULT NULL,
    last_attempt_at TIMESTAMP DEFAULT NULL,
    last_error VARCHAR(255) DEFAULT NULL,
    failure_notified INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_pending_storage_deletions_status_next
    ON pending_storage_deletions(status, retryable, next_attempt_at);

-- ==========================================================
-- Functions to replace SQLite triggers
-- ==========================================================

CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Create triggers (PostgreSQL does not support CREATE TRIGGER IF NOT EXISTS)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'update_subjects_updated_at'
    ) THEN
        CREATE TRIGGER update_subjects_updated_at
            AFTER UPDATE ON subjects
            FOR EACH ROW
            EXECUTE FUNCTION update_updated_at_column();
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'update_materials_updated_at'
    ) THEN
        CREATE TRIGGER update_materials_updated_at
            AFTER UPDATE ON materials
            FOR EACH ROW
            EXECUTE FUNCTION update_updated_at_column();
    END IF;
END;
$$;
"""


def init_postgres():
    if os.getenv('CONFIRM_POSTGRES_SCHEMA_INIT') != 'YES':
        raise RuntimeError(
            'PostgreSQL schema initialization requires '
            'CONFIRM_POSTGRES_SCHEMA_INIT=YES.'
        )
    authorize_schema_extensions()

    if not Config.USE_POSTGRES:
        if Config.IS_RENDER:
            raise RuntimeError("Render PostgreSQL DATABASE_URL is not configured.")
        raise RuntimeError(
            "No PostgreSQL target is configured. Set DEV_DATABASE_URL locally "
            "or DATABASE_URL on Render; this script does not use MySQL or SQLite."
        )

    conn = None
    try:
        conn = psycopg.connect(
            Config.DATABASE_URL,
            connect_timeout=Config.DB_CONNECT_TIMEOUT,
            application_name="studyhub-schema-init",
        )
        with conn.cursor() as cursor:
            cursor.execute(SCHEMA_SQL)
        conn.commit()
        print("PostgreSQL database schema created successfully!")
    except psycopg.Error as exc:
        if conn:
            conn.rollback()
        message = str(exc).lower()
        if "getaddrinfo" in message or "name or service not known" in message:
            reason = "The PostgreSQL hostname could not be resolved."
        elif "timeout" in message or "timed out" in message:
            reason = "The PostgreSQL connection timed out."
        elif "authentication failed" in message:
            reason = "PostgreSQL authentication failed; check the selected environment variable."
        elif "connection refused" in message or "could not connect" in message:
            reason = "PostgreSQL refused or could not accept the connection."
        else:
            reason = "PostgreSQL schema initialization failed ({}).".format(
                type(exc).__name__
            )
        raise RuntimeError(reason) from None
    finally:
        if conn:
            conn.close()


if __name__ == '__main__':
    try:
        init_postgres()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
