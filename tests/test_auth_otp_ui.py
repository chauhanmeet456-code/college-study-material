"""Tests for the OTP spam/junk warning UI on authentication pages."""

from pathlib import Path
import re
import shutil

import pytest

from config import Config
from app import create_app
from models.user import User
from utils.otp import OTPManager, RESULT_SUCCESS


_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_auth_app(tmp_path, monkeypatch):
    """Run OTP UI tests against an isolated SQLite copy."""
    tmp_db = tmp_path / "auth_otp_ui_test.sqlite"
    shutil.copyfile(_ROOT / "instance" / "college_study.sqlite", tmp_db)

    monkeypatch.setattr(Config, "USE_POSTGRES", False)
    monkeypatch.setattr(Config, "USE_SQLITE", True)
    monkeypatch.setattr(Config, "SQLITE_DB", str(tmp_db))
    monkeypatch.setattr(OTPManager, "is_configured", staticmethod(lambda: True))
    monkeypatch.setattr(OTPManager, "send_otp_email", staticmethod(lambda *a, **k: RESULT_SUCCESS))
    return create_app()


def _csrf_from(html: str) -> str | None:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    return match.group(1) if match else None


def test_login_otp_screen_includes_spam_warning_alert(isolated_auth_app):
    """Login OTP verification step keeps original message and shows spam warning alert directly below."""
    email = "otp_ui_check@university.edu"
    with isolated_auth_app.app_context():
        user = User.get_by_email(email)
        if not user:
            User.create("OTP UI Tester", email, "TestPass123!")
            user = User.get_by_email(email)
        User.update(user["id"], is_active=1, is_verified=1)

    client = isolated_auth_app.test_client()
    login_get = client.get("/login")
    token = _csrf_from(login_get.get_data(as_text=True))

    resp = client.post(
        "/login",
        data={"email": email, "password": "TestPass123!", "csrf_token": token},
        follow_redirects=False,
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    otp_msg = "A single-use security code has been sent to your email."
    alert_title = "Please check your Spam/Junk folder"
    alert_desc = (
        "If you don't see the verification code in your inbox, "
        "please check your Spam or Junk folder."
    )

    assert otp_msg in html
    assert alert_title in html
    assert alert_desc in html
    assert 'class="otp-spam-alert"' in html
    assert "fa-exclamation-triangle" in html
    assert 'id="resendOtpBtn"' in html
    assert html.index(otp_msg) < html.index(alert_title) < html.index('id="resendOtpBtn"')


def test_register_page_renders_and_auth_css_has_spam_alert_styles(isolated_auth_app):
    """Register page remains functional and auth CSS defines responsive light/dark spam alert styles."""
    client = isolated_auth_app.test_client()
    assert client.get("/register").status_code == 200

    css = (_ROOT / "static" / "css" / "studyhub-auth.css").read_text(encoding="utf-8")
    for selector in [
        ".otp-spam-alert",
        ".otp-spam-alert-icon",
        ".otp-spam-alert-title",
        ".otp-spam-alert-desc",
        "body.dark-mode .otp-spam-alert",
        ".otp-actions > .btn-auth",
    ]:
        assert selector in css
