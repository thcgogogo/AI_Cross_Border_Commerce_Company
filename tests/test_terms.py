"""
test_terms.py — the terms of use and who accepted them (agent_team/terms.py).

  - Sellers are asked only on a server, and only while the text has no open point: a gap, a text that
    was changed under its old date, or a setting that would make a sentence of it untrue. The owner
    page says which. The owner is never asked.
  - Accepting is an act: a tick in a sign-up form or in the panel. A sign-up without it works, and the
    account is asked before it can do anything.
  - Without it an account can read, download, delete, write to the owner, switch timed work off and
    leave. Every other request is refused by the server, also one that is added later.
  - Each acceptance keeps its version and its time, and a new version asks again.
  - The Chinese and the English text have the same shape, and both are open to everybody.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_terms.py -v
"""
import io
import json
import os
import re
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import config, db, metrics_store, terms  # noqa: E402
from agent_team.models import TermsAcceptance  # noqa: E402
from tests.test_usage_records import sign_up, site  # noqa: E402, F401

FILLED = {"TERMS_OPERATOR": "示例所有者", "TERMS_ADDRESS": "示例市示例路 1 号",
          "TERMS_LAW": "适用示例地的法律。", "SITE_CONTACT": "owner@example.com"}


@pytest.fixture
def server(site, monkeypatch):
    """A server with its owner, whose terms have no gap."""
    monkeypatch.setenv("APP_ENV", "production")
    for name in ("TERMS_OF_USE", "SELLERS_PAY_FOR_AI", "OWN_MAILBOX_FOR_REMINDERS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in FILLED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(app.limiter, "enabled", False)
    return sign_up("a@example.com")


@pytest.fixture
def seller(server):
    """A seller who has not accepted anything."""
    return sign_up("b@example.com")


def _account(email="b@example.com"):
    return app.CUSTOMERS.find_by_email(email)["id"]


def _rows(account=None):
    with db.session_scope() as s:
        return [(r.version, r.created_at) for r in s.query(TermsAcceptance).filter_by(
            account_id=account or _account()).order_by(TermsAcceptance.id)]


def _new_version(monkeypatch, version="2099-01-01"):
    monkeypatch.setattr(terms, "pack", lambda now={**terms.pack(), "version": version}: now)


def _refused(answer):
    return answer.status_code == 403 and answer.get_json()["code"] == "terms_needed"


def _upload(client):
    return client.post("/api/uploads", data={"files": [(io.BytesIO(b"day,sales\n1,2\n"), "sales.csv")]},
                       content_type="multipart/form-data")


# ---- when anybody is asked ----------------------------------------------------------------------------
def test_nobody_is_asked_on_ones_own_computer(site, monkeypatch):
    for name, value in FILLED.items():
        monkeypatch.setenv(name, value)
    sign_up("a@example.com")
    other = sign_up("b@example.com")
    assert other.get("/api/meta").get_json()["terms"] is None
    assert other.get("/api/terms").get_json() == {}
    assert _upload(other).status_code == 200
    assert "不要求同意" in other.get("/help/terms").get_data(as_text=True)


def test_a_server_asks_and_the_setting_can_switch_it_off(seller, monkeypatch):
    assert seller.get("/api/meta").get_json()["terms"] == terms.version()
    assert _refused(_upload(seller))
    monkeypatch.setenv("TERMS_OF_USE", "0")
    assert seller.get("/api/meta").get_json()["terms"] is None
    assert _upload(seller).status_code == 200


@pytest.mark.parametrize("gap", sorted(FILLED))
def test_a_text_with_a_gap_is_accepted_by_nobody_and_the_owner_is_told(server, monkeypatch, gap):
    monkeypatch.delenv(gap)
    client = app.app.test_client()
    assert client.get("/api/meta").get_json()["terms"] is None
    made = client.post("/api/signup", json={"name": "b", "email": "b@example.com", "password": "password1",
                                            "terms": terms.version()})
    assert made.status_code == 200 and _rows() == []
    assert client.post("/api/terms", json={"version": terms.version()}).status_code == 409
    assert _rows() == [] and _upload(client).status_code == 200      # the site can be used meanwhile
    page = client.get("/help/terms").get_data(as_text=True)
    assert "还没有生效" in page and "还没有填写】" in page
    told = server.get("/api/owner/terms").get_json()
    assert told["wanted"] and not told["in_force"] and [gap in line for line in told["open"]] == [True]
    monkeypatch.setenv(gap, FILLED[gap])                             # now it is asked for
    assert _refused(_upload(client))


@pytest.mark.parametrize("setting", ["SELLERS_PAY_FOR_AI", "OWN_MAILBOX_FOR_REMINDERS"])
def test_a_setting_that_makes_a_sentence_untrue_is_an_open_point(server, monkeypatch, setting):
    monkeypatch.setenv(setting, "0")
    told = server.get("/api/owner/terms").get_json()
    assert not told["in_force"] and setting in told["open"][0]


def test_a_text_that_was_changed_under_its_old_date_is_an_open_point(server, monkeypatch, tmp_path):
    for name in (terms.CHINESE, terms.ENGLISH):
        with open(os.path.join(terms.DOCS, name), encoding="utf-8") as fh:
            (tmp_path / name).write_text(fh.read() + "\n多一句。\n", encoding="utf-8")
    monkeypatch.setattr(terms, "DOCS", str(tmp_path))
    told = server.get("/api/owner/terms").get_json()
    assert not told["in_force"] and terms.fingerprint() in told["open"][0]


def test_the_text_and_its_version_belong_together():
    assert terms.fingerprint() == str(terms.pack()["fingerprint"]), (
        "docs/terms.md was changed: put the day of the change and this fingerprint into terms.yaml: "
        + terms.fingerprint())


# ---- accepting ------------------------------------------------------------------------------------------
def test_the_form_accepts_the_version_it_showed(server):
    client = app.app.test_client()
    client.post("/api/signup", json={"name": "b", "email": "b@example.com", "password": "password1",
                                     "terms": terms.version()})
    [(version, at)] = _rows()
    assert version == terms.version() and at
    assert client.get("/api/terms").get_json()["needed"] is False
    assert _upload(client).status_code == 200


def test_an_invitation_accepts_it_too(server):
    made = server.post("/api/owner/invitations", json={"email": "new@example.com"}).get_json()["made"]
    client = app.app.test_client()
    joined = client.post("/api/invite", json={"token": made["link"].split("invite=")[1], "name": "n",
                                              "password": "password1", "terms": terms.version()})
    assert joined.status_code == 200, joined.get_json()
    assert [v for v, _at in _rows(_account("new@example.com"))] == [terms.version()]


@pytest.mark.parametrize("sent", [None, "", True, "2001-01-01", ["2026-12-30"]],
                         ids=["nothing", "empty", "a tick alone", "another version", "a list"])
def test_a_sign_up_that_did_not_accept_works_and_is_asked(server, sent):
    client = app.app.test_client()
    made = client.post("/api/signup", json={"name": "b", "email": "b@example.com", "password": "password1",
                                            "terms": sent})
    assert made.status_code == 200 and _rows() == []
    assert client.get("/api/terms").get_json() == {
        "version": terms.version(), "needed": True, "accepted": None, "at": None}
    assert _refused(_upload(client))


def test_only_the_version_on_the_screen_can_be_accepted(seller):
    late = seller.post("/api/terms", json={"version": "2001-01-01"})
    assert late.status_code == 409 and late.get_json()["code"] == "terms_changed" and _rows() == []
    done = seller.post("/api/terms", json={"version": terms.version()}).get_json()
    assert done["needed"] is False and done["accepted"] == terms.version() and done["at"]
    seller.post("/api/terms", json={"version": terms.version()})
    assert len(_rows()) == 1                                         # a second click adds nothing
    assert _upload(seller).status_code == 200


def test_a_new_version_asks_again_and_the_old_answer_stays(server, seller, monkeypatch):
    first = terms.version()
    seller.post("/api/terms", json={"version": first})
    _new_version(monkeypatch)
    now = seller.get("/api/terms").get_json()
    assert now["needed"] and now["accepted"] == first and now["version"] == "2099-01-01"
    assert _refused(_upload(seller))
    assert seller.post("/api/terms", json={"version": first}).status_code == 409
    [row] = [a for a in server.get("/api/owner/terms").get_json()["accounts"] if a["email"] == "b@example.com"]
    assert (row["version"], row["current"]) == (first, False)
    seller.post("/api/terms", json={"version": "2099-01-01"})
    assert [v for v, _at in _rows()] == [first, "2099-01-01"]
    assert _upload(seller).status_code == 200


def test_the_owner_is_never_asked_and_sees_who_accepted(server, seller):
    assert server.get("/api/terms").get_json() == {} and _upload(server).status_code == 200
    seller.post("/api/terms", json={"version": terms.version()})
    told = server.get("/api/owner/terms").get_json()
    assert told["in_force"] and told["open"] == []
    [row] = told["accounts"]
    assert (row["email"], row["version"], row["current"]) == ("b@example.com", terms.version(), True)
    assert row["at"].endswith("Z")
    assert seller.get("/api/owner/terms").status_code == 403
    assert app.app.test_client().get("/api/terms").status_code == 401


# ---- what waits for the answer, and what does not ---------------------------------------------------------
def test_every_other_request_waits_for_the_answer(seller):
    """Goes through all routes of the app, so that one that is added later is asked too."""
    asked = 0
    for rule in app.app.url_map.iter_rules():
        for method in rule.methods - {"GET", "HEAD", "OPTIONS", "DELETE"}:
            if not rule.rule.startswith("/api/") or rule.endpoint in app._WITHOUT_TERMS:
                continue
            path = re.sub(r"<(?:(\w+):)?\w+>", lambda m: "1" if m.group(1) == "int" else "x", rule.rule)
            answer = seller.open(path, method=method, json={})
            others = answer.status_code == 403 and answer.get_json()["code"] == "owner_only"    # Fusion
            assert _refused(answer) or others, f"{method} {rule.rule}: {answer.status_code}"
            asked += 1
    assert asked > 100
    assert "使用条款" in seller.post("/api/run", data={"goal": "x"}).get_json()["error"]


def test_the_names_that_do_not_wait_are_routes_of_the_app():
    routes = {rule.endpoint for rule in app.app.url_map.iter_rules()}
    assert app._WITHOUT_TERMS <= routes and set(app._SWITCHES) <= routes
    assert not app._WITHOUT_TERMS & app._STARTS_WORK                  # none of them begins any work


def test_reading_and_leaving_go_on_without_the_answer(seller):
    for path in ("/chat", "/help/terms", "/api/chat", "/api/storage", "/api/reports", "/api/usage"):
        assert seller.get(path).status_code == 200, path
    copy = seller.get("/api/account/export")
    assert copy.status_code == 200 and zipfile.is_zipfile(io.BytesIO(copy.data))
    assert seller.post("/api/messages", json={"text": "我不同意第 3 条，请问……"}).status_code == 200
    assert seller.post("/api/usage", json={"on": False, "notice": "x"}).status_code != 403
    assert seller.post("/api/storage/tidy").status_code == 200
    assert seller.delete("/api/model-keys/qwen").status_code != 403
    assert seller.post("/api/logout").status_code == 200


def test_timed_work_goes_on_and_can_be_switched_off(seller, monkeypatch):
    """A report on a schedule was set up by the seller, and it goes to the seller only. It does not
    stop in silence when the text changes."""
    account, company = _account(), metrics_store.get_or_create_company("b@example.com")
    assert app._timed_customer(company)["id"] == account
    off = {"/api/today/digest": {"enabled": False, "time": "08:30", "channels": []},
           "/api/market-intel/delivery": {"paused": True}}
    for path, body in off.items():
        assert seller.post(path, json=body).status_code == 200, path
        assert _refused(seller.post(path, json={**body, "enabled": True, "paused": False})), path
    assert _refused(seller.post("/api/today/pickup", json={"enabled": True}))


def test_deleting_the_account_works_without_the_answer_and_takes_the_record_along(server, seller):
    account = _account()
    seller.post("/api/terms", json={"version": terms.version()})
    copy = zipfile.ZipFile(io.BytesIO(seller.get("/api/account/export").data))
    [kept] = json.loads(copy.read("data/terms_acceptances.json"))
    assert kept["version"] == terms.version()
    other = sign_up("c@example.com")                                 # has not accepted
    assert other.post("/api/account/delete", json={"password": "password1"}).status_code == 200
    assert seller.post("/api/account/delete", json={"password": "password1"}).status_code == 200
    assert _rows(account) == []
    assert server.get("/api/owner/terms").get_json()["accounts"] == []


# ---- the texts ------------------------------------------------------------------------------------------
def _read(name):
    with open(os.path.join(terms.DOCS, name), encoding="utf-8") as fh:
        return fh.read()


def test_both_texts_say_the_same_things_in_the_same_order():
    def shape(name):
        lines = [line for line in _read(name).split("\n") if line.strip()]
        body = lines[next(i for i, line in enumerate(lines) if line.startswith("## ")):]
        return [("#" if line.startswith("## ") else "-" if line.startswith("- ") else "p",
                 sorted(re.findall(r"\{\{\w+\}\}", line)), line.count("**")) for line in body]
    assert shape(terms.CHINESE) == shape(terms.ENGLISH)


def test_everybody_can_read_both_texts_with_what_the_owner_filled_in(server, monkeypatch):
    visitor = app.app.test_client()
    chinese, english = (visitor.get(p).get_data(as_text=True) for p in ("/help/terms", "/help/terms/en"))
    for page in (chinese, english):
        assert all(value in page for value in FILLED.values())
        assert terms.version() in page and "{{" not in page
    assert "还没有生效" not in chinese and 'lang="en"' in english
    monkeypatch.setenv("TERMS_OPERATOR", "<script>alert(1)</script>")
    assert "<script>alert" not in visitor.get("/help/terms").get_data(as_text=True)


def test_nothing_says_that_a_lawyer_checked_it():
    assert "A lawyer has not checked either of them yet." in _read(terms.ENGLISH)
    assert "律师" not in _read(terms.CHINESE)
    with open(os.path.join(ROOT, "frontend/js/views/owner_rules.js"), encoding="utf-8") as fh:
        assert "No lawyer has checked this text yet." in fh.read()


def test_the_limits_the_text_names_exist():
    """§8 names three limits and where the first of them stands; §9 names eight weeks."""
    for limit in (config.storage_limit_bytes, config.work_at_once, config.schedules_per_account):
        assert callable(limit)
    with open(os.path.join(ROOT, "scripts/backup.sh"), encoding="utf-8") as fh:
        assert 'keep_newest 8 "$WEEKLY_DIR"' in fh.read()
    assert "最多 8 周" in _read(terms.CHINESE)


def test_the_box_is_never_ticked_beforehand():
    with open(os.path.join(ROOT, "frontend/js/terms.js"), encoding="utf-8") as fh:
        script = fh.read()
    [box] = re.findall(r'<input type="checkbox"[^>]*>', script)
    assert "checked" not in box
