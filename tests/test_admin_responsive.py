"""Regression tests for StudyHub Admin Panel mobile responsiveness and accessibility."""

from pathlib import Path
import re
import shutil

import pytest

from config import Config
from app import create_app
from models.admin import Admin
from models.user import User
from utils.database import close_cursor, get_connection, get_cursor


_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_admin_app(tmp_path, monkeypatch):
    """Run responsive admin tests against an isolated SQLite copy."""
    tmp_db = tmp_path / "admin_responsive_test.sqlite"
    shutil.copyfile(_ROOT / "instance" / "college_study.sqlite", tmp_db)

    monkeypatch.setattr(Config, "USE_POSTGRES", False)
    monkeypatch.setattr(Config, "USE_SQLITE", True)
    monkeypatch.setattr(Config, "SQLITE_DB", str(tmp_db))

    app = create_app()
    with app.app_context():
        conn = get_connection()
        try:
            for table in ("admin_sessions", "admin_login_history"):
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone():
                    conn.execute(f"DELETE FROM {table}")
            conn.commit()
        finally:
            conn.close()
        admin = Admin.get_by_username("admin")
        if admin:
            Admin.update_password(admin["id"], "admin@123")
        else:
            Admin.create("Admin", "admin", "studyhubsupport456@gmail.com", "admin@123")
    return app


def _csrf_from(html: str) -> str | None:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    return match.group(1) if match else None


def _logged_in_admin_client(app):
    client = app.test_client()
    login_page = client.get("/admin/login")
    token = _csrf_from(login_page.get_data(as_text=True))
    resp = client.post(
        "/admin/login",
        data={"username": "admin", "password": "admin@123", "csrf_token": token},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    return client


def test_admin_sidebar_drawer_and_navigation_markup(isolated_admin_app):
    """Admin base template includes mobile drawer controls, close button, and all sidebar items."""
    client = _logged_in_admin_client(isolated_admin_app)
    html = client.get("/admin/dashboard").get_data(as_text=True)

    for required_fragment in [
        'id="sidebar"',
        'id="sidebarToggle"',
        'id="sidebarClose"',
        'id="sidebarOverlay"',
        'aria-controls="sidebar"',
        'aria-expanded="false"',
        "sidebar-open",
        'event.key === "Escape"',
        "Academics",
        "Community &amp; Users",
        "System",
        "Dashboard",
        "Subjects",
        "Materials",
        "Categories",
        "Users",
        "Messages",
        "Announcements",
        "Security",
        "Settings",
        "Profile",
        "Logout",
    ]:
        assert required_fragment in html


def test_users_and_never_logged_in_badges_visible_on_mobile(isolated_admin_app):
    """Never Logged In button/badges and Active/Inactive status badges remain visible on small viewports."""
    client = _logged_in_admin_client(isolated_admin_app)

    test_email = "mobile_never_logged_in_check@university.edu"
    with isolated_admin_app.app_context():
        user = User.get_by_email(test_email)
        if not user:
            User.create("Mobile Dormant Scholar", test_email, "TestPass123!")
            user = User.get_by_email(test_email)
        User.update(user["id"], is_active=1, is_verified=1)
        conn = get_connection()
        cur = get_cursor(conn)
        cur.execute("UPDATE users SET last_login = NULL WHERE id = ?", (user["id"],))
        conn.commit()
        close_cursor(cur)
        conn.close()

    users_html = client.get("/admin/users?search=mobile_never_logged_in_check").get_data(as_text=True)
    assert 'href="/admin/users/never-logged-in"' in users_html
    assert "btn btn-outline-primary btn-sm d-inline-flex align-items-center" in users_html
    assert "d-none d-sm-inline-flex" not in users_html
    assert "Never Logged In" in users_html
    assert "Active" in users_html

    dormant_html = client.get("/admin/users/never-logged-in?search=mobile_never_logged_in_check").get_data(as_text=True)
    assert "Mobile Dormant Scholar" in dormant_html
    assert "Never Logged In" in dormant_html
    assert "d-lg-none" in dormant_html


def test_admin_responsive_css_breakpoints_and_rules():
    """Admin stylesheet contains mobile breakpoints, scroll lock, and text wrapping rules."""
    css = (_ROOT / "static" / "css" / "studyhub-admin.css").read_text(encoding="utf-8")
    for rule in [
        "overflow-x: clip",
        "100dvh",
        "body.sidebar-open",
        ".sidebar-close",
        ".admin-break-text",
        ".btn-academic-secondary",
        "@media (max-width: 991.98px)",
        "@media (max-width: 575.98px)",
        "@media (max-width: 359.98px)",
        "-webkit-overflow-scrolling: touch",
    ]:
        assert rule in css


def test_all_admin_pages_return_ok(isolated_admin_app):
    """All core admin views render 200 OK cleanly after responsive template updates."""
    client = _logged_in_admin_client(isolated_admin_app)

    for path in [
        "/admin/dashboard",
        "/admin/subjects",
        "/admin/subjects/add",
        "/admin/materials",
        "/admin/materials/add",
        "/admin/categories",
        "/admin/users",
        "/admin/users/never-logged-in",
        "/admin/deleted-users",
        "/admin/deletion-requests",
        "/admin/messages",
        "/admin/announcements",
        "/admin/user-security",
        "/admin/user-security/audit-log",
        "/admin/user-security/failed-attempts",
        "/admin/settings",
        "/admin/profile",
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
