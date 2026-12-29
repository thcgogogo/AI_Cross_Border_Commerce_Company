"""
test_load_script.py — scripts/load_test.py measures a site that runs, and leaves nothing behind.

    .venv/bin/python -m pytest tests/test_load_script.py -v
"""
import importlib.util
import io
import os
import sys
import threading

import pytest
from werkzeug.serving import make_server

import app as app_module
from agent_team import db
from agent_team.models import Account, Company

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = {"name": "Owner", "email": "owner@example.com", "password": "password-1", "company": "Site"}


@pytest.fixture
def site(tmp_path, monkeypatch):
    """The app on a free port, with its owner."""
    db.init_db(str(tmp_path / "brain.db"))
    for name in ("AUTH_RATE_LIMIT", "RUN_RATE_LIMIT", "ACQ_PHOTO_RATE_LIMIT"):
        monkeypatch.setenv(name, "10000 per minute")
    notice = app_module.app.test_client().get("/api/meta").get_json()["usage"]["notice"]
    app_module.app.test_client().post("/api/signup", json={**OWNER, "notice": notice})
    server = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def script(monkeypatch):
    spec = importlib.util.spec_from_file_location("load_test", os.path.join(ROOT, "scripts", "load_test.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "PAUSE", (0, 0))
    return module


def _run(script, monkeypatch, url, password="password-1"):
    monkeypatch.setattr(sys, "argv", ["load_test.py", url, "--email", OWNER["email"], "--sellers", "1,2",
                                      "--seconds", "1", "--slow", "60"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(password + "\n"))
    script.main()


def test_it_measures_and_deletes_its_sellers_again(site, script, monkeypatch, capsys):
    everything = iter([0.0, 0.5, 0.87, 0.92, 0.99] * 1000)       # each kind of work, whatever chance says
    monkeypatch.setattr(script.random, "random", lambda: next(everything))
    _run(script, monkeypatch, site)
    said = capsys.readouterr().out
    assert "At least 2 sellers can work at the same moment" in said and "is left" not in said, said
    assert "faults none" in said and "no answer" not in said and "HTTP" not in said, said
    with db.SessionLocal() as s:
        assert [a.email for a in s.query(Account)] == [OWNER["email"]]
        assert s.query(Company).count() == 3                     # emptied rows, so no number is given twice


def test_only_the_owner_can_start_it(site, script, monkeypatch):
    with pytest.raises(script.Refused, match="sign-in failed"):
        _run(script, monkeypatch, site, password="wrong")


def test_it_finds_every_file_a_browser_loads(site, script):
    found = script.site_files(script.Seller(site, lambda *_: None))
    views = os.path.join(ROOT, "frontend", "js", "views")
    assert "/js/api.js" in found and len(found) == len(set(found))
    assert {f"/js/views/{n}" for n in os.listdir(views) if n.endswith(".js")} - set(found) <= {"/js/views/landing.js"}
