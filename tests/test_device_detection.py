"""Tests for UA-CH exact mobile device detection, headers, login history, and UTC reset checks."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shutil
import warnings

import pytest
from flask import Flask

from app import create_app
from config import Config
from models.admin import Admin
from models.session import LoginHistory, UserSession
from models.user import User
from utils.device import describe_device, get_request_device_info, sanitize_device_hints
from utils.otp import OTPManager, RESULT_SUCCESS


_ROOT = Path(__file__).resolve().parent.parent


def _csrf_from(html: str) -> str | None:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    return match.group(1) if match else None


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    """Return an isolated Flask app backed by a temporary copy of SQLite DB."""
    tmp_db = tmp_path / "device_detection_test.sqlite"
    shutil.copyfile(_ROOT / "instance" / "college_study.sqlite", tmp_db)

    monkeypatch.setattr(Config, "USE_POSTGRES", False)
    monkeypatch.setattr(Config, "USE_SQLITE", True)
    monkeypatch.setattr(Config, "SQLITE_DB", str(tmp_db))
    monkeypatch.setattr(OTPManager, "is_configured", staticmethod(lambda: True))
    monkeypatch.setattr(OTPManager, "send_otp_email", staticmethod(lambda *a, **k: RESULT_SUCCESS))
    monkeypatch.setattr(OTPManager, "send_email", staticmethod(lambda *a, **k: RESULT_SUCCESS))
    return create_app()


def test_android_chrome_with_model_available():
    """Exact Android model names from UA-CH JS hints and HTTP headers are preserved."""
    req_app = Flask(__name__)
    reduced_ua = (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    )

    with req_app.test_request_context("/login", headers={"User-Agent": reduced_ua}) as ctx:
        info = get_request_device_info(
            ctx.request,
            client_hints={
                "model": "vivo T5x",
                "platform": "Android",
                "platformVersion": "14.0.0",
                "mobile": True,
                "fullVersionList": [
                    {"brand": "Not(A:Brand", "version": "99.0.0.0"},
                    {"brand": "Google Chrome", "version": "131.0.6778.81"},
                ],
            },
        )
        assert info["device_name"] == "vivo T5x \u2014 Chrome"
        assert info["device_model"] == "vivo T5x"
        assert info["device_type"] == "Mobile"
        assert info["operating_system"] == "Android 14"
        assert info["browser_name"] == "Chrome"
        assert info["browser_version"] == "131.0.6778.81"
        assert info["original_user_agent"] == reduced_ua

    # Via HTTP Sec-CH-UA-* headers (e.g. Google OAuth redirect / subsequent navigation)
    with req_app.test_request_context(
        "/google/callback",
        headers={
            "User-Agent": reduced_ua,
            "Sec-CH-UA-Model": '"OPPO K13x"',
            "Sec-CH-UA-Platform": '"Android"',
            "Sec-CH-UA-Platform-Version": '"15.0.0"',
            "Sec-CH-UA-Mobile": "?1",
            "Sec-CH-UA-Full-Version-List": '"Chromium";v="131.0.6778.81", "Google Chrome";v="131.0.6778.81"',
        },
    ) as ctx:
        info = get_request_device_info(ctx.request)
        assert info["device_name"] == "OPPO K13x \u2014 Chrome"
        assert info["device_model"] == "OPPO K13x"
        assert info["operating_system"] == "Android 15"
        assert info["hint_source"] == "ua-ch-header"

    with req_app.test_request_context("/login", headers={"User-Agent": reduced_ua}) as ctx:
        info = get_request_device_info(
            ctx.request,
            client_hints={
                "model": "Samsung Galaxy M35",
                "platform": "Android",
                "platformVersion": "14.0.0",
                "mobile": True,
                "fullVersionList": [{"brand": "Google Chrome", "version": "130.0.6723.58"}],
            },
        )
        assert info["device_name"] == "Samsung Galaxy M35 \u2014 Chrome"


def test_android_chrome_with_model_unavailable_rejects_placeholders():
    """Reduced Chrome Android UAs never treat 'Android 10' or model 'K' as real values."""
    req_app = Flask(__name__)
    reduced_mobile_ua = (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    )
    reduced_tablet_ua = (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    with req_app.test_request_context(
        "/login",
        headers={
            "User-Agent": reduced_mobile_ua,
            "Sec-CH-UA-Model": '"K"',
            "Sec-CH-UA-Platform": '"Android"',
            "Sec-CH-UA-Mobile": "?1",
        },
    ) as ctx:
        info = get_request_device_info(ctx.request, client_hints={"model": "K", "mobile": True})
        assert info["device_model"] is None
        assert info["operating_system"] == "Android"
        assert "Android 10" not in info["operating_system"]
        assert info["device_name"] == "Android Phone \u2014 Chrome"
        assert info["device_type"] == "Mobile"

    with req_app.test_request_context(
        "/login",
        headers={"User-Agent": reduced_tablet_ua},
    ) as ctx:
        info = get_request_device_info(ctx.request)
        assert info["device_model"] is None
        assert info["operating_system"] == "Android"
        assert info["device_name"] == "Android Tablet \u2014 Chrome"
        assert info["device_type"] == "Tablet"


def test_desktop_chrome_and_iphone_safari():
    """Desktop Chrome and iPhone Safari yield expected truthful labels and device classes."""
    req_app = Flask(__name__)
    win_ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    with req_app.test_request_context("/login", headers={"User-Agent": win_ua}) as ctx:
        info = get_request_device_info(
            ctx.request,
            client_hints={
                "model": "",
                "platform": "Windows",
                "platformVersion": "15.0.0",
                "mobile": False,
                "fullVersionList": [{"brand": "Google Chrome", "version": "131.0.6778.81"}],
            },
        )
        assert info["device_name"] == "Windows PC \u2014 Chrome"
        assert info["device_type"] == "Desktop"
        assert info["operating_system"] == "Windows 11"
        assert info["browser_name"] == "Chrome"

    iphone_ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    )
    with req_app.test_request_context("/login", headers={"User-Agent": iphone_ua}) as ctx:
        info = get_request_device_info(ctx.request)
        assert info["device_name"] == "iPhone \u2014 Safari"
        assert info["device_type"] == "Mobile"
        assert info["browser_name"] == "Safari"
        assert info["browser_version"] == "17.5"
        assert info["operating_system"] == "iOS 17.5"


def test_unsupported_browsers_without_uach():
    """Browsers without UA-CH (e.g. Firefox) degrade cleanly using User-Agent alone."""
    ff_android = "Mozilla/5.0 (Android 14; Mobile; rv:132.0) Gecko/20100101 Firefox/132.0"
    ff_win = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0"

    assert describe_device(ff_android) == "Android Phone \u2014 Firefox"
    assert describe_device(ff_win) == "Windows PC \u2014 Firefox"


def test_invalid_or_missing_client_hints():
    """Malformed, hostile, or missing client hints fall back safely without guessing."""
    req_app = Flask(__name__)

    assert sanitize_device_hints("{broken json") == {}
    assert sanitize_device_hints(["unexpected"]) == {}
    assert sanitize_device_hints({"model": "K", "platformVersion": "14; DROP TABLE"}) == {}

    clean = sanitize_device_hints({
        "model": "vivo T5x\n<script>",
        "platform": "Android",
        "platformVersion": "14.0.0",
        "screenWidth": 1080,
        "ip": "203.0.113.5",
    })
    assert clean["model"] == "vivo T5x script"
    assert "screenWidth" not in clean
    assert "ip" not in clean

    with req_app.test_request_context("/login") as ctx:
        info = get_request_device_info(ctx.request, client_hints="not-json")
        assert info["device_name"] == "Unknown Device"
        assert info["device_type"] == "Unknown Device"
        assert info["browser_name"] == "Unknown Browser"
        assert info["operating_system"] == "Unknown OS"
        assert info["device_model"] is None


def test_end_to_end_login_associates_uach_model_without_duplicates(isolated_app):
    """Login flow sends Accept-CH, stores sanitized UA-CH hints, and logs a single login record."""
    email = "uach_login_e2e@university.edu"
    with isolated_app.app_context():
        user = User.get_by_email(email)
        if not user:
            User.create("UA-CH E2E Scholar", email, "TestPass123!")
            user = User.get_by_email(email)
        User.update(user["id"], is_active=1, is_verified=1)
        uid = user["id"]

    client = isolated_app.test_client()
    login_page = client.get("/login")
    assert login_page.status_code == 200
    accept_ch = login_page.headers.get("Accept-CH", "")
    assert "Sec-CH-UA-Model" in accept_ch
    assert "Sec-CH-UA-Platform-Version" in accept_ch
    assert "Sec-CH-UA-Full-Version-List" in accept_ch

    login_html = login_page.get_data(as_text=True)
    assert "getHighEntropyValues(['model', 'platformVersion', 'fullVersionList'])" in login_html or (
        "getHighEntropyValues([\n                        'model',\n                        'platformVersion',\n                        'fullVersionList'"
        in login_html
    )
    csrf = _csrf_from(login_html)

    hints_payload = {
        "model": "vivo T5x",
        "platform": "Android",
        "platformVersion": "14.0.0",
        "mobile": True,
        "fullVersionList": [{"brand": "Google Chrome", "version": "131.0.6778.81"}],
    }
    hints_resp = client.post(
        "/api/device-hints",
        data=json.dumps(hints_payload),
        content_type="application/json",
        headers={"X-CSRF-Token": csrf},
    )
    assert hints_resp.status_code == 200
    assert hints_resp.get_json()["stored"] is True

    # Ensure /api/device-hints did not create any login_history entry
    with isolated_app.app_context():
        history_before, _ = LoginHistory.get_for_user(uid)
        assert len(history_before) == 0

    step1 = client.post(
        "/login",
        data={
            "email": email,
            "password": "TestPass123!",
            "csrf_token": csrf,
            "device_hints": json.dumps(hints_payload),
        },
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
            )
        },
    )
    assert step1.status_code == 200

    with client.session_transaction() as sess:
        otp = sess.get(f"otp_login_{email}", {}).get("otp")
    assert otp

    csrf2 = _csrf_from(step1.get_data(as_text=True))
    step2 = client.post(
        "/login",
        data={"otp": otp, "csrf_token": csrf2, "device_hints": json.dumps(hints_payload)},
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
            )
        },
        follow_redirects=False,
    )
    assert step2.status_code == 302

    with isolated_app.app_context():
        sessions = UserSession.get_active_sessions_for_user(uid)
        assert len(sessions) == 1
        assert sessions[0]["device_name"] == "vivo T5x \u2014 Chrome"
        assert sessions[0]["operating_system"] == "Android 14"
        assert sessions[0]["browser_name"] == "Chrome"

        history_rows, _ = LoginHistory.get_for_user(uid)
        login_events = [r for r in history_rows if r["event_type"] == LoginHistory.EVENT_LOGIN_SUCCESS]
        assert len(login_events) == 1
        assert login_events[0]["device_description"] == "vivo T5x \u2014 Chrome"

    # Login history page shows the exact model name
    lh_html = client.get("/account/login-history").get_data(as_text=True)
    assert "vivo T5x \u2014 Chrome" in lh_html


def test_admin_forgot_password_uses_timezone_aware_utc_without_deprecation(isolated_app):
    """Admin password reset token generation and expiry validation emit no utcnow deprecation warnings."""
    admin_py = (_ROOT / "routes" / "admin.py").read_text(encoding="utf-8")
    assert "utcnow" not in admin_py
    assert admin_py.count("from datetime import") == 1

    client = isolated_app.test_client()
    page = client.get("/admin/forgot-password")
    csrf = _csrf_from(page.get_data(as_text=True))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        resp = client.post(
            "/admin/forgot-password",
            data={"email": "studyhubsupport456@gmail.com", "csrf_token": csrf},
            follow_redirects=False,
        )
    assert resp.status_code == 302
    utcnow_warnings = [w for w in caught if "utcnow" in str(w.message)]
    assert utcnow_warnings == []

    # Verify stored token is valid and non-expired
    with isolated_app.app_context():
        admin = Admin.get_by_email("studyhubsupport456@gmail.com")
        assert admin and admin.get("reset_token")
        reset_get = client.get(f"/admin/reset-password/{admin['reset_token']}")
        assert reset_get.status_code == 200

        # Expired token is still rejected accurately
        Admin.set_reset_token(
            admin["id"],
            "expired_test_token_123",
            (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(tzinfo=None),
        )
        expired_get = client.get("/admin/reset-password/expired_test_token_123", follow_redirects=False)
        assert expired_get.status_code == 302
        assert "/admin/forgot-password" in expired_get.headers["Location"]


def test_registration_has_no_otp_or_spam_warning(isolated_app):
    """Registration remains single-step without OTP or spam warning alert."""
    client = isolated_app.test_client()
    reg_get = client.get("/register")
    assert reg_get.status_code == 200
    reg_html = reg_get.get_data(as_text=True)
    assert "Please check your Spam/Junk folder" not in reg_html
    assert "Verification Code (OTP)" not in reg_html

    csrf = _csrf_from(reg_html)
    reg_post = client.post(
        "/register",
        data={
            "name": "Direct Reg User",
            "email": "direct_reg_no_otp@university.edu",
            "password": "TestPass123!",
            "confirm_password": "TestPass123!",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert reg_post.status_code == 302
    assert "/login" in reg_post.headers["Location"]
