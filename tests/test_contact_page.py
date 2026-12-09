"""Regression tests for StudyHub Contact Page and global non-clickable Connect With Us footer icons."""

from pathlib import Path
import re
import shutil

import pytest

from app import create_app
from config import Config


_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def public_app(tmp_path, monkeypatch):
    """Isolated Flask app backed by a copy of the SQLite database."""
    tmp_db = tmp_path / "public_footer_test.sqlite"
    shutil.copyfile(_ROOT / "instance" / "college_study.sqlite", tmp_db)
    monkeypatch.setattr(Config, "USE_POSTGRES", False)
    monkeypatch.setattr(Config, "USE_SQLITE", True)
    monkeypatch.setattr(Config, "SQLITE_DB", str(tmp_db))
    return create_app()


def _extract_social_links_block(html: str) -> str:
    match = re.search(
        r'<div class="social-links[^"]*">(.*?)</div>',
        html,
        flags=re.DOTALL,
    )
    assert match is not None, "Expected .social-links container in footer"
    return match.group(1)


def test_contact_page_privacy_location_map(public_app):
    """Contact page shows Ahmedabad, masks voice number, points map to Ahmedabad, and renders footer icons."""
    client = public_app.test_client()
    resp = client.get("/contact")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert "Ahmedabad" in html
    assert "+91 79****2016" in html
    assert "maps.google.com/maps?q=Ahmedabad" in html
    assert "23.0225" in html
    assert "72.5714" in html

    lower_html = html.lower()
    for forbidden in (
        "sathvara",
        "vidhyarthi",
        "bhavan",
        "vadaj",
        "7990682016",
        "79906 82016",
    ):
        assert forbidden not in lower_html, f"Found forbidden content on /contact: {forbidden}"


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/about",
        "/subjects",
        "/contact",
        "/notes",
        "/books",
        "/search",
        "/privacy-policy",
    ],
)
def test_all_pages_show_non_clickable_connect_with_us_icons_without_urls(public_app, path):
    """Every page using base.html shows Connect With Us icons with no <a> tags, hrefs, or social URLs."""
    client = public_app.test_client()
    resp = client.get(path)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert "Connect With Us" in html
    social_block = _extract_social_links_block(html)

    assert "<a " not in social_block.lower()
    assert "href=" not in social_block.lower()
    assert "onclick" not in social_block.lower()

    for icon_cls in (
        "fa-whatsapp",
        "fa-instagram",
        "fa-telegram",
        "fa-linkedin",
        "fa-facebook",
        "fa-x-twitter",
    ):
        assert icon_cls in social_block, f"Missing {icon_cls} on {path}"

    lower_html = html.lower()
    for real_url in (
        "wa.me",
        "instagram.com",
        "linkedin.com",
        "t.me/",
        "facebook.com",
        "twitter.com",
        "x.com/",
        "meet_chauahn",
        "meet-chauhan",
        "7990682016",
    ):
        assert real_url not in lower_html, f"Found real social URL '{real_url}' on {path}"


def test_contact_form_submission_works(public_app):
    """Contact message submission continues to validate and store inquiries."""
    client = public_app.test_client()
    page = client.get("/contact")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    token = match.group(1)

    post_resp = client.post(
        "/contact",
        data={
            "name": "Test Scholar",
            "email": "scholar@university.edu",
            "subject": "Repository Note Query",
            "message": "Testing contact form submission after global footer update.",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert post_resp.status_code == 200
    assert "Message sent successfully!" in post_resp.get_data(as_text=True)
