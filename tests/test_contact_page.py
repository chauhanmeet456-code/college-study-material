"""Regression tests for StudyHub Contact Page privacy, location, map, and footer rules."""

from pathlib import Path
import re
import shutil

import pytest

from app import create_app
from config import Config


_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def contact_app(tmp_path, monkeypatch):
    """Isolated Flask app backed by a copy of the SQLite database."""
    tmp_db = tmp_path / "contact_test.sqlite"
    shutil.copyfile(_ROOT / "instance" / "college_study.sqlite", tmp_db)
    monkeypatch.setattr(Config, "USE_POSTGRES", False)
    monkeypatch.setattr(Config, "USE_SQLITE", True)
    monkeypatch.setattr(Config, "SQLITE_DB", str(tmp_db))
    return create_app()


def test_contact_page_privacy_location_map_and_no_social_links(contact_app):
    """Contact page shows Ahmedabad, masks voice number, points map to Ahmedabad, and omits social links."""
    client = contact_app.test_client()
    resp = client.get("/contact")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Required updated content
    assert "Ahmedabad" in html
    assert "+91 79****2016" in html
    assert "maps.google.com/maps?q=Ahmedabad" in html
    assert "23.0225" in html
    assert "72.5714" in html

    # Old address, unmasked phone, and social links must never appear on /contact
    lower_html = html.lower()
    for forbidden in (
        "sathvara",
        "vidhyarthi",
        "bhavan",
        "vadaj",
        "7990682016",
        "79906 82016",
        "connect with us",
        "whatsapp",
        "wa.me",
        "instagram",
        "linkedin",
        "telegram",
        "t.me/",
        "meet_chauahn",
        "meet-chauhan",
    ):
        assert forbidden not in lower_html, f"Found forbidden content on /contact: {forbidden}"


def test_other_pages_preserve_existing_footer_social_links(contact_app):
    """Unrelated pages continue rendering the existing Connect With Us footer unchanged."""
    client = contact_app.test_client()
    home_resp = client.get("/")
    assert home_resp.status_code == 200
    home_html = home_resp.get_data(as_text=True)

    assert "Connect With Us" in home_html
    assert "wa.me/917990682016" in home_html
    assert "instagram.com" in home_html
    assert "linkedin.com" in home_html
    assert "t.me/Meet_chauhan_456" in home_html


def test_contact_form_submission_works(contact_app):
    """Contact message submission continues to validate and store inquiries."""
    client = contact_app.test_client()
    page = client.get("/contact")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    token = match.group(1)

    post_resp = client.post(
        "/contact",
        data={
            "name": "Test Scholar",
            "email": "scholar@university.edu",
            "subject": "Repository Note Query",
            "message": "Testing contact form submission after contact page update.",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert post_resp.status_code == 200
    assert "Message sent successfully!" in post_resp.get_data(as_text=True)
