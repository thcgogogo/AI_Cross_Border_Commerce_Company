"""
test_project_links.py — no SaaS support desk and no desktop-daemon leftovers.

  - /api/meta carries issues_url (ISSUES_URL, default: the project's GitHub
    Issues) and no support contact fields;
  - the help/changelog pages link to the issue tracker instead of a 联系支持
    widget; /api/support and the 发票 help page are gone;
  - the SPA shell carries no desktop placeholders (CSRF token, cloud base URL).

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_project_links.py -v
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import config  # noqa: E402


def test_meta_points_at_the_issue_tracker(monkeypatch):
    client = app.app.test_client()
    meta = client.get("/api/meta").get_json()
    assert meta["issues_url"] == config.DEFAULT_ISSUES_URL
    assert "support_email" not in meta and "support_qr_url" not in meta

    monkeypatch.setenv("ISSUES_URL", "https://git.example.com/me/shop/issues")
    assert (client.get("/api/meta").get_json()["issues_url"]
            == "https://git.example.com/me/shop/issues")


def test_help_pages_link_to_the_issue_tracker(monkeypatch):
    monkeypatch.setenv("ISSUES_URL", "https://git.example.com/me/shop/issues?a=1&b=2")
    client = app.app.test_client()
    for path in ("/help/quickstart", "/changelog"):
        html = client.get(path).get_data(as_text=True)
        assert 'href="https://git.example.com/me/shop/issues?a=1&amp;b=2"' in html, path
        assert "问题反馈" in html, path
        assert "supportFab" not in html and "/api/support" not in html, path


def test_support_desk_and_fapiao_page_are_gone():
    client = app.app.test_client()
    assert client.post("/api/support", json={"message": "hi"}).status_code in (404, 405)
    assert client.get("/help/fapiao").status_code == 404


def test_spa_shell_has_no_desktop_placeholders():
    html = app.app.test_client().get("/").get_data(as_text=True)
    for leftover in ("__LOCAL", "__TANGENT", "__CLOUD_BASE_URL__", "supportFab"):
        assert leftover not in html, leftover
