"""
test_model_keys.py — 模型密钥: the seller's own API keys (step 1 of the Listing Studio).

  - A key is tested before it is stored, at a fixed address, and only an accepted one is kept.
    No clear answer is an error, never "wrong key" and never "saved".
  - It never comes back: not in an answer, an error, the log or the database; the file is
    encrypted and readable only by this user.
  - It works only for the account that entered it, also when the database is replaced or a file
    is renamed. One that cannot be read stops the work instead of spending the server's key.
  - 获客 writes with the account's own key, at the address of its region, also in the
    background; everything else keeps the server's keys.

Network-free, no real model. Every key here is made up. Run from the project root:

    .venv/bin/python -m pytest tests/test_model_keys.py -v
"""
import json
import logging
import os
import stat
import sys
import threading

import httpx
import openai
import pytest
from cryptography.fernet import Fernet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, acq_writer, config, db, model_keys,  # noqa: E402
                        operator_items, providers)
from agent_team.customers import CustomerStore  # noqa: E402
from tests.test_acquisition_listing import GOOD, PAGE_URL, _save, _write  # noqa: E402
from tests.test_acquisition_traffic import _client, _product  # noqa: E402

URL = "/api/model-keys"
KEY = "sk-made-up-for-tests-000a1b2"
OTHER = "made.up.for.tests/11112222"        # does not look like a key to app._SECRETISH_RE
QWEN_LIST = {"code": None, "success": True, "output": {"total": 1, "models": [{"model": "x"}]}}
ARK_LIST = {"object": "list", "data": []}


class Provider:
    """Stands in for the providers' servers."""

    def __init__(self):
        self.asked, self.answer = [], (200, QWEN_LIST)

    def get(self, url, *, headers, timeout, follow_redirects):
        self.asked.append((url, headers["Authorization"]))
        assert follow_redirects is False and timeout
        if isinstance(self.answer, Exception):
            raise self.answer
        status, body = self.answer
        return (httpx.Response(status, json=body) if isinstance(body, dict)
                else httpx.Response(status, text=body))


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    monkeypatch.setattr(model_keys.httpx, "get", fake.get)
    return fake


@pytest.fixture
def client(tmp_path, monkeypatch, provider):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setenv("MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")
    return _client("a@example.com")


def _put(client, key=KEY, region="cn", name="qwen", status=200):
    r = client.post(f"{URL}/{name}", json={"region": region, "api_key": key})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _of(page, name="qwen"):
    return next(p for p in page["providers"] if p["key"] == name)


def _saved(client, name="qwen"):
    return _of(client.get(URL).get_json(), name)["saved"]


def _files():
    folder = model_keys.folder()
    return sorted(os.path.join(folder, f) for f in os.listdir(folder)) if os.path.isdir(folder) else []


# ---- entering a key ----------------------------------------------------------------------
def test_an_accepted_key_is_stored_and_only_its_end_is_shown(client, provider):
    r = client.post(f"{URL}/qwen", json={"region": "cn", "api_key": f"  {KEY}\n"})
    today = operator_items.business_today().isoformat()
    assert _of(r.get_json())["saved"] == {
        "last4": KEY[-4:], "region": "cn", "region_label": "中国内地（北京）", "ok": True,
        "checked_on": today}
    assert KEY not in r.get_data(as_text=True)
    assert KEY not in client.get(URL).get_data(as_text=True)
    url, sent = provider.asked[0]
    assert url.startswith("https://dashscope.aliyuncs.com/api/v1/models?")
    assert sent == f"Bearer {KEY}" and len(provider.asked) == 1


def test_each_region_and_provider_has_its_own_address(client, provider):
    _put(client, region="intl")
    provider.answer = (200, ARK_LIST)
    _put(client, OTHER, "cn", "bytedance")
    _put(client, OTHER, "intl", "bytedance")
    assert [url.split("/")[2] for url, _sent in provider.asked] == [
        "dashscope-intl.aliyuncs.com", "ark.cn-beijing.volces.com",
        "ark.ap-southeast.bytepluses.com"]
    assert _saved(client)["region"] == "intl"
    assert _saved(client, "bytedance")["last4"] == OTHER[-4:]


@pytest.mark.parametrize("region", ["", None, "https://evil.example.com", "us", ["cn"], {}])
def test_an_address_cannot_be_typed_in(client, provider, region):
    r = client.post(f"{URL}/qwen", json={"region": region, "api_key": KEY,
                                         "base": "https://evil.example.com"})
    assert r.status_code == 400 and "地区" in r.get_json()["error"]
    assert provider.asked == [] and _files() == []


@pytest.mark.parametrize("key, says", [
    ("", "请粘贴"), (None, "请粘贴"), (123, "请粘贴"), ("   ", "请粘贴"),
    (f"Bearer {KEY}", "空格"), (f"{KEY}\r\nX-Other: 1", "空格"), ("密钥" * 10, "中文"),
    ("sk-12345", "长度"), ("k" * 513, "长度")])
def test_what_is_not_a_key_is_never_sent(client, provider, key, says):
    error = _put(client, key, status=400)["error"]
    assert says in error and provider.asked == [] and _files() == []
    assert KEY not in error


def test_unknown_providers(client, provider):
    for name in ("openai", "anthropic", "..", "qwen.tmp"):
        assert client.post(f"{URL}/{name}", json={"region": "cn", "api_key": KEY}).status_code == 404
        assert client.delete(f"{URL}/{name}").status_code == 404
        assert client.post(f"{URL}/{name}/check").status_code == 404
    assert provider.asked == []


# ---- what the provider answers -----------------------------------------------------------
@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_not_stored_and_the_old_one_stays(client, provider, status):
    provider.answer = (status, {"error": {"message": f"Incorrect API key provided: {OTHER}"}})
    error = _put(client, OTHER, status=400)["error"]
    assert "没有保存" in error and "Coding Plan" in error and OTHER not in error
    assert _saved(client) is None
    provider.answer = (200, QWEN_LIST)
    _put(client)
    provider.answer = (status, {})
    _put(client, OTHER, status=400)
    assert _saved(client)["last4"] == KEY[-4:]


@pytest.mark.parametrize("answer", [
    httpx.ConnectTimeout("slow"), httpx.ConnectError("no network"), (500, {}), (429, {}), (302, ""),
    (404, {}), (200, "<html>please sign in to this wifi</html>"), (200, {}), (200, {"output": []}),
    (200, {"output": {"models": None}}), (200, "[]")])
def test_no_clear_answer_is_neither_wrong_nor_saved(client, provider, answer):
    provider.answer = answer
    error = _put(client, status=502)["error"]
    assert "没有保存" in error and "不等于密钥有错" in error
    assert _saved(client) is None and _files() == []


def test_testing_a_stored_key_again(client, provider):
    assert client.post(f"{URL}/qwen/check").status_code == 404
    _put(client)
    provider.answer = (401, {})
    r = client.post(f"{URL}/qwen/check")
    assert r.status_code == 200 and _of(r.get_json())["saved"]["ok"] is False
    provider.answer = (503, {})
    assert client.post(f"{URL}/qwen/check").status_code == 502
    assert _saved(client)["ok"] is False                                # the last clear answer
    provider.answer = (200, QWEN_LIST)
    assert _of(client.post(f"{URL}/qwen/check").get_json())["saved"]["ok"] is True
    assert all(sent == f"Bearer {KEY}" for _url, sent in provider.asked)


@pytest.mark.parametrize("replace", [False, True])
def test_a_slow_test_does_not_bring_an_old_key_back(client, provider, monkeypatch, replace):
    _put(client)

    def meanwhile(url, **options):
        monkeypatch.setattr(model_keys.httpx, "get", provider.get)
        _put(client, OTHER) if replace else client.delete(f"{URL}/qwen")
        return provider.get(url, **options)
    monkeypatch.setattr(model_keys.httpx, "get", meanwhile)
    assert client.post(f"{URL}/qwen/check").status_code == 200
    assert _saved(client) == ({**_saved(client), "last4": OTHER[-4:]} if replace else None)


def test_replacing_and_deleting(client, provider):
    _put(client)
    _put(client, OTHER, "intl")
    assert _saved(client)["last4"] == OTHER[-4:] and _saved(client)["region"] == "intl"
    r = client.delete(f"{URL}/qwen")
    assert r.status_code == 200 and _of(r.get_json())["saved"] is None
    assert client.delete(f"{URL}/qwen").status_code == 200              # twice is fine
    assert [os.path.basename(f) for f in _files()] == [model_keys.OWN_SECRET]


# ---- where it is kept --------------------------------------------------------------------
@pytest.mark.parametrize("install_has_keys", [False, True])
def test_the_file_is_encrypted_and_private(client, tmp_path, monkeypatch, install_has_keys):
    if install_has_keys:
        monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    end = "-xyz"                    # no random ID or hash can hold it, as it can the end of KEY
    _put(client, KEY + end)
    files = _files()
    assert len(files) == (1 if install_has_keys else 2)                 # with our own secret
    for path in files:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        raw = open(path, "rb").read()
        assert KEY.encode() not in raw and b"example.com" not in raw
        assert b"example.com" not in os.path.basename(path).encode()
    assert stat.S_IMODE(os.stat(model_keys.folder()).st_mode) == 0o700
    for path in tmp_path.glob("brain.db*"):
        assert KEY.encode() not in path.read_bytes() and end.encode() not in path.read_bytes()


def test_nothing_is_logged(client, provider, caplog):
    caplog.set_level(logging.DEBUG)
    _put(client)
    provider.answer = httpx.ConnectError(f"could not send Bearer {KEY}")
    _put(client, status=502)
    provider.answer = (500, {"error": KEY})
    _put(client, status=502)
    assert "model key test failed: ConnectError" in caplog.text and KEY not in caplog.text


def test_error_reports_leave_local_variables_out(monkeypatch):
    import sentry_sdk
    sent = {}
    monkeypatch.setenv("SENTRY_DSN", "https://x@sentry.example.com/1")
    monkeypatch.setattr(sentry_sdk, "init", lambda **options: sent.update(options))
    assert app._init_sentry() is True
    assert sent["include_local_variables"] is False and sent["send_default_pii"] is False


def test_encryption_can_be_turned_on_and_rotated_later(client, monkeypatch):
    _put(client)
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("FERNET_KEYS", old)
    assert _saved(client)["last4"] == KEY[-4:]                          # by the key made here
    _put(client)
    monkeypatch.setenv("FERNET_KEYS", f"{new},{old}")
    assert _saved(client)["last4"] == KEY[-4:]
    monkeypatch.setenv("FERNET_KEYS", new)
    assert _saved(client) == {"unreadable": True}


def test_a_folder_that_cannot_be_written(client, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(model_keys, "_put", full)
    assert "没有保存" in _put(client, status=503)["error"]


def test_a_write_that_breaks_keeps_the_old_key(client, monkeypatch):
    _put(client)
    before = _files()

    def broken(_from, _to):
        raise OSError("interrupted")
    with monkeypatch.context() as m:
        m.setattr(model_keys.os, "replace", broken)
        _put(client, OTHER, status=503)
    assert _saved(client)["last4"] == KEY[-4:] and _files() == before      # and no half file


def test_many_first_keys_at_once_share_one_secret(client):
    owners, start = [f"{n}@example.com" for n in range(12)], threading.Barrier(12)

    def store(owner):
        start.wait()
        model_keys._store(owner, "qwen", "cn", KEY + owner[:1], True)
    threads = [threading.Thread(target=store, args=(o,)) for o in owners]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert [model_keys._load(o, "qwen")["api_key"] for o in owners] == [KEY + o[:1] for o in owners]
    assert not [f for f in _files() if f.endswith(".tmp")]


# ---- whose it is ---------------------------------------------------------------------------
def test_sign_in_is_required(client):
    anon = app.app.test_client()
    assert anon.get(URL).status_code == 401
    assert anon.post(f"{URL}/qwen", json={"region": "cn", "api_key": KEY}).status_code == 401
    assert anon.post(f"{URL}/qwen/check").status_code == 401
    assert anon.delete(f"{URL}/qwen").status_code == 401
    assert anon.get("/model-keys").status_code == 302
    assert client.get("/model-keys").status_code == 200


def test_another_account_has_nothing_of_it(client, provider):
    _put(client)
    other = _client("b@example.com")
    assert _saved(other) is None
    assert other.post(f"{URL}/qwen/check").status_code == 404
    other.delete(f"{URL}/qwen")
    assert _saved(client)["last4"] == KEY[-4:]
    _put(other, OTHER)
    assert _saved(client)["last4"] == KEY[-4:] and _saved(other)["last4"] == OTHER[-4:]


def test_a_renamed_file_does_not_change_hands(client):
    _put(client)
    mine = model_keys._path("a@example.com", "qwen")
    os.rename(mine, model_keys._path("b@example.com", "qwen"))
    other = _client("b@example.com")
    assert _saved(other) == {"unreadable": True}
    assert other.post(f"{URL}/qwen/check").status_code == 400


def test_a_new_database_does_not_hand_it_to_the_next_owner(client, tmp_path, monkeypatch):
    _put(client)
    db.init_db(str(tmp_path / "second.db"))                 # company numbers start at 1 again
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    assert _saved(_client("new-owner@example.com")) is None


def test_the_number_of_tests_is_limited(client, provider, monkeypatch):
    monkeypatch.setenv("MODEL_KEY_RATE_LIMIT", "2 per hour")
    monkeypatch.setattr(app.limiter, "enabled", True)
    _put(client)
    _put(client)
    _put(client, status=429)
    assert len(provider.asked) == 2


# ---- what it pays for ----------------------------------------------------------------------
class FakeOpenAI:
    made = []

    def __init__(self, api_key, base_url, **_options):
        FakeOpenAI.made.append((api_key, base_url, threading.current_thread().name))
        self.chat = self.completions = self

    def create(self, **_kwargs):
        if isinstance(self.answer, Exception):
            raise self.answer
        message = type("M", (), {"content": self.answer})
        return type("R", (), {"choices": [type("C", (), {"message": message,
                                                         "finish_reason": "stop"})],
                              "usage": None})


@pytest.fixture
def writing(client, monkeypatch):
    """A listing ready to be written. The draft is made in a real second thread."""
    class Joined(threading.Thread):
        def start(self):
            super().start()
            self.join()

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(FakeOpenAI, "made", [])
    monkeypatch.setattr(FakeOpenAI, "answer", json.dumps(GOOD), raising=False)
    monkeypatch.setattr(app.threading, "Thread", Joined)
    _product(client)
    _save(client)
    return FakeOpenAI


@pytest.mark.parametrize("region, base", [
    ("cn", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ("intl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")])
def test_a_listing_is_written_with_the_accounts_own_key(client, writing, monkeypatch, region, base):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "server-key-000000")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "server-key-111111")
    assert client.get(URL).get_json()["writer"]["own"] is False
    _put(client, region=region)
    assert client.get(URL).get_json()["writer"] == {"label": "Qwen4 Max", "own": True}
    _write(client)
    page = client.get(PAGE_URL).get_json()
    assert page["state"] == "draft" and not page["error"]
    assert writing.made and {made[:2] for made in writing.made} == {(KEY, base)}
    assert threading.current_thread().name not in {made[2] for made in writing.made}
    # Nothing outside that draft uses it.
    assert providers.provider_key("qwen-plus") == "server-key-111111"
    assert providers.own_providers() == set()


def test_without_an_own_key_the_server_pays_as_before(client, writing, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", " 'server-key-111111' ")
    assert _of(client.get(URL).get_json())["server"] is True
    _write(client)
    assert {made[:2] for made in writing.made} == {
        ("server-key-111111", config.provider_base_url("qwen"))}


def test_one_accounts_key_never_pays_for_another(client, writing):
    _put(_client("b@example.com"), OTHER)
    r = _write(client, 400)
    assert r["code"] == "no_models_configured" and "「设置」" in r["error"]
    assert client.get(URL).get_json()["writer"] is None and writing.made == []


def test_an_unreadable_key_stops_instead_of_using_the_servers(client, writing, monkeypatch):
    _put(client)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "server-key-111111")
    os.unlink(os.path.join(model_keys.folder(), model_keys.OWN_SECRET))
    assert _saved(client) == {"unreadable": True}
    assert "读不出来" in _write(client, 400)["error"] and writing.made == []
    client.delete(f"{URL}/qwen")
    _write(client)
    assert {made[0] for made in writing.made} == {"server-key-111111"}


def test_an_unreadable_key_that_writing_does_not_need_stops_nothing(client, writing, provider):
    _put(client)
    provider.answer = (200, ARK_LIST)
    _put(client, OTHER, name="bytedance")
    with open(model_keys._path("a@example.com", "bytedance"), "wb") as f:
        f.write(b"broken")
    page = client.get(URL).get_json()
    assert _of(page, "bytedance")["saved"] == {"unreadable": True} and page["writer"]["own"] is True
    _write(client)
    assert {made[0] for made in writing.made} == {KEY}


def test_a_key_without_a_writing_model_changes_nothing(client, writing, provider, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "server-key-222222")
    before = client.get(URL).get_json()["writer"]
    provider.answer = (200, ARK_LIST)
    _put(client, OTHER, name="bytedance")
    assert before["own"] is False and client.get(URL).get_json()["writer"] == before


def test_the_model_chosen_for_writing_stays_when_the_key_covers_it(monkeypatch):
    monkeypatch.setenv("ACQ_WRITER_MODEL", "qwen-plus")
    with providers.own_keys({"qwen": (KEY, "https://x.example.com")}):
        assert acq_writer.model() == "qwen-plus"
        monkeypatch.setenv("LOCAL_MODEL_MODE", "1")
        assert acq_writer.model() == config.local_model_id()


def test_a_providers_error_never_shows_the_key(client, writing, provider):
    _put(client, OTHER)
    writing.answer = openai.OpenAIError(f"Incorrect API key provided: {OTHER} for this model")
    _write(client)
    page = client.get(PAGE_URL).get_json()
    assert "模型没有回答" in page["error"] and OTHER not in json.dumps(page, ensure_ascii=False)


# ---- the rules file ------------------------------------------------------------------------
@pytest.mark.parametrize("change, says", [
    ({"base": "http://dashscope.aliyuncs.com/v1"}, "https"),
    ({"check": "https://other.example.com/models"}, "where it is used"),
    ({"get": ""}, "missing 'get'")])
def test_a_broken_rules_file_stops_the_start(monkeypatch, change, says):
    rules = model_keys.pack()
    rules["providers"]["qwen"]["regions"]["cn"].update(change)
    monkeypatch.setattr(model_keys, "pack", lambda: rules)
    with pytest.raises(acq_costs.PackError, match=says):
        model_keys.validate_pack()
