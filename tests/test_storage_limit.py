"""
test_storage_limit.py — how much room one account may take (agent_team/storage.py).

  - On a server every account has a limit, on one's own computer nobody has, and the owner never.
  - When an account is full, every request of the app that brings a file is refused before anything
    is stored, with a message that says what to do. A new page that takes files cannot be left out.
  - Reading, asking, the copy of the data, deleting and work that is running go on.
  - Many uploads at the same moment do not get past the limit together.
  - Old uploads go with a click of the seller, and nothing that is still needed does.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_storage_limit.py -v
"""
import io
import json
import os
import re
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (account_data, config, file_lock, file_pickup, metrics_store,  # noqa: E402
                        site_owner, storage)
from agent_team.memory import SharedMemory  # noqa: E402
from tests import test_two_sellers as two  # noqa: E402
from tests.test_two_sellers import world  # noqa: E402, F401
from tests.test_usage_records import sign_up, site  # noqa: E402, F401

MB = 1024 * 1024


@pytest.fixture
def server(site, monkeypatch):
    """A server with its owner and one seller, whose limit is 1 MB."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    monkeypatch.setenv("TERMS_OF_USE", "0")
    monkeypatch.setenv("STORAGE_LIMIT_GB", str(1 / 1024))
    owner, seller = sign_up("a@example.com"), sign_up("b@example.com")
    return owner, seller


def _who(email="b@example.com"):
    return app.CUSTOMERS.find_by_email(email)["id"], metrics_store.get_or_create_company(email)


def _csv(size=1000, name="sales.csv"):
    row = b"2026-06-01,100\n"
    return io.BytesIO(b"day,sales\n" + row * (size // len(row))), name


def _send(client, size, name="sales.csv"):
    return client.post("/api/uploads", data={"files": [_csv(size, name)]},
                       content_type="multipart/form-data")


def _fill(size=1.2 * MB, email="b@example.com"):
    """A report of the seller that takes this much room."""
    home = metrics_store.company_reports_dir(_who(email)[1])
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "9999.pdf"), "wb") as f:
        f.write(b"%PDF" + b"0" * int(size))


def _full(answer):
    assert answer.status_code == 413, answer.get_data(as_text=True)[:300]
    said = answer.get_json()
    assert said["code"] == "storage_full"
    return said["error"]


# ---- who has a limit ---------------------------------------------------------------------------
@pytest.mark.parametrize("env, limit, expected", [
    ("", "", None), ("", "3", 3), ("production", "", 2), ("production", "0", None),
    ("production", "0.5", .5), ("production", "two", 2)],
    ids=["own computer", "own computer with a limit", "server", "server without one", "half", "a typing mistake"])
def test_what_the_setting_means(monkeypatch, env, limit, expected):
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setenv("STORAGE_LIMIT_GB", limit)
    assert config.storage_limit_bytes() == (expected and int(expected * 1024 ** 3))


def test_on_the_own_computer_nothing_is_measured(site, monkeypatch):
    client = sign_up("a@example.com")
    monkeypatch.setattr(storage, "measure", lambda *_a: pytest.fail("looked at the files"))
    assert _send(client, 5000).status_code == 200
    assert client.get("/api/storage").get_json() == {"limit": None, "state": "ok"}


def test_the_owner_has_no_limit(server):
    owner, _seller = server
    _fill(email="a@example.com")
    assert _send(owner, 5000).status_code == 200
    room = owner.get("/api/storage").get_json()
    assert room["limit"] is None and room["used"] > MB


# ---- at the limit ------------------------------------------------------------------------------
def test_at_the_limit_an_upload_is_refused_with_what_to_do(server):
    _owner, seller = server
    assert _send(seller, 200_000).status_code == 200
    _fill()
    before = two._belongings(_shop())
    said = _full(_send(seller, 1000, "more.csv"))
    for word in ("1 MB", "设置", "清理", "告诉站点所有者"):
        assert word in said, said
    assert not site_owner.SERVER_WORDS.search(said)
    after = two._belongings(_shop())
    assert _stored(two._different(before, after)) == []
    assert [f["name"] for f in seller.get("/api/uploads/latest").get_json()["files"]] == ["sales.csv"]


def _stored(changed):
    """What of these is more than a record of the request itself."""
    return [n for n in changed if n not in two.DIARY and f"{os.sep}storage{os.sep}" not in n]


def _shop():
    from types import SimpleNamespace
    account, company = _who()
    return SimpleNamespace(account=account, company=company)


def test_a_file_that_would_go_over_is_refused_and_a_smaller_one_is_not(server):
    _owner, seller = server
    _full(_send(seller, int(1.5 * MB)))
    assert _send(seller, 300_000).status_code == 200


def test_the_rest_goes_on_when_it_is_full(server):
    _owner, seller = server
    assert _send(seller, 1000).status_code == 200
    _fill()
    _full(_send(seller, 1000, "more.csv"))
    for path in ("/api/me", "/api/chat", "/api/today", "/api/reports", "/api/uploads/latest",
                 "/api/account/export", "/api/storage?look=1"):
        assert seller.get(path).status_code == 200, path
    assert seller.post("/api/chat/ready", json={"topic": "costs"}).status_code == 200
    assert seller.post("/api/messages", json={"text": "请给我多一些空间"}).status_code == 200
    # A form without a file is no upload, and removing a file never is.
    assert seller.post("/api/company-brain/branding", data={"brand_color": "#112233"},
                       content_type="multipart/form-data").status_code == 200
    assert seller.post("/api/uploads", json={"remove": ["sales.csv"]}).status_code == 200
    assert seller.get("/api/uploads/latest").get_json()["files"] == []


def test_a_timed_report_and_running_work_are_never_refused(server, monkeypatch):
    """They do not come in through a request, so nothing asks for their size."""
    _owner, seller = server
    assert _send(seller, 1000).status_code == 200
    _fill()
    account, company = _who()
    seen = []

    class Team:
        def __init__(self, memory, **_how):
            self.memory = memory

        def run(self):
            seen.append([d["name"] for d in self.memory.documents()])
            self.memory.set_final_report("fertig")

    monkeypatch.setattr(app, "Orchestrator", Team)
    job = metrics_store.create_scheduled_job(company, "Weekly", "0 8 * * mon", delivery_channels=[])
    app._execute_scheduled_job(metrics_store.get_scheduled_job(job), llm=object())
    assert seen == [["sales.csv"]]


def test_a_new_video_waits_until_there_is_room(server):
    _owner, seller = server
    url = "/api/studio/videos/amazon/B0AAAAAAAA/make"
    assert seller.post(url, json={"store": "shopify"}).status_code != 413
    _fill()
    _full(seller.post(url, json={"store": "shopify"}))


# ---- one rule for the whole app ----------------------------------------------------------------
def _brings_a_file(how, x):
    for value in (how.form(x) if how.form else {}).values():
        for one in value if isinstance(value, list) else [value]:
            if isinstance(one, tuple) and hasattr(one[0], "read"):
                return True
    return False


def test_every_request_that_brings_a_file_is_refused_when_it_is_full(world, monkeypatch):
    """The requests are those of test_two_sellers.py, where every new one has to be entered."""
    client, first, wrong, tried = world.clients[two.FIRST], world.shops[two.FIRST], [], set()
    monkeypatch.setenv("STORAGE_LIMIT_GB", str(1 / 1024 ** 2))              # 1 KB
    for request, how in two._ways(two.THEIRS, two.FUSION, two.OWN):
        if not _brings_a_file(how, first):
            continue
        two._back(world)
        two._everybody_may_use_fusion(world, request)
        before = two._belongings(first)
        answer, raw = two._send(client, request, how, first)
        tried.add(request.split(" ")[1])
        if answer.status_code != 413 or b"storage_full" not in raw:
            wrong.append(f"{request}: {answer.status_code} {raw[:100]!r}")
        changed = two._different(before, two._belongings(first))
        if _stored(changed):
            wrong.append(f"{request} stored something: {changed}")
    world.patch.setenv("SELLERS_PAY_FOR_AI", "1")
    assert not wrong, "\n".join(wrong)
    # Every function of the app that reads files was among them.
    with open(app.__file__.replace(".pyc", ".py"), encoding="utf-8") as f:
        source = f.read()
    readers = {name for name, body in re.findall(r"\ndef (\w+)\(.*?\).*?:\n(.*?)(?=\n\S)", source, re.S)
               if "request.files" in body or "_picture_upload(" in body or "_upload_files(" in body}
    asked = {rule.endpoint for rule in app.app.url_map.iter_rules() if rule.rule in tried}
    routes = {rule.endpoint for rule in app.app.url_map.iter_rules()}
    # Forms that are entered there without a file, because a file is only one way to fill them.
    optional = set()
    for endpoint, url, field in (("brain_branding", "/api/company-brain/branding", "logo"),
                                 ("uploads_modify", "/api/uploads", "files"),
                                 ("acquisition_listing", "/api/acquisition/listing", "file"),
                                 ("acquisition_photo_outline", f"/api/acquisition/pictures/amazon/{two.ASIN}"
                                                               f"/photos/{first.photo}/outline", "mask")):
        two._back(world)
        before = two._belongings(first)
        _full(client.post(url, data={field: two._photo()}, content_type="multipart/form-data"))
        assert not _stored(two._different(before, two._belongings(first))), endpoint
        optional.add(endpoint)
    assert not (missing := (readers & routes) - asked - optional), missing


def test_files_come_in_only_where_the_rule_sees_them():
    """Bytes that a page sent in another way than as a form would go past it."""
    with open(app.__file__.replace(".pyc", ".py"), encoding="utf-8") as f:
        source = f.read()
    assert not re.findall(r"request\.(?:stream|get_data|data)\b", source)


# ---- at the same moment ------------------------------------------------------------------------
def test_many_uploads_at_once_do_not_get_past_the_limit_together(server):
    account, company = _who()
    passed, start = [], threading.Barrier(12)

    def send():
        start.wait()
        try:
            passed.append(storage.admit(account, company, 200_000))
        except storage.Full:
            passed.append(None)
    threads = [threading.Thread(target=send) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    kept = [key for key in passed if key]
    assert len(kept) == 5                       # 5 x 200 KB fit into 1 MB
    storage.arrived(company, kept[0])           # nothing was stored after all
    assert storage.admit(account, company, 200_000)


def test_an_upload_that_was_cut_off_gives_its_place_back(server, monkeypatch):
    account, company = _who()
    assert storage.admit(account, company, 900_000)
    with pytest.raises(storage.Full):
        storage.admit(account, company, 900_000)
    monkeypatch.setattr(storage, "UPLOAD_SECONDS", -1)
    state = storage._read(company)
    state["coming"] = {k: [size, 0] for k, (size, _until) in state["coming"].items()}
    storage._write(company, state)
    assert storage.admit(account, company, 900_000)


def test_the_files_are_looked_at_once_for_many_requests(server, monkeypatch):
    _owner, seller = server
    looks, real = [], storage.measure
    monkeypatch.setattr(storage, "measure", lambda *a: looks.append(1) or real(*a))
    for _ in range(5):
        assert seller.get("/api/storage").status_code == 200
    assert len(looks) == 1
    assert _send(seller, 1000).status_code == 200
    assert len(looks) == 1                      # the last look was good enough to let it in
    used = seller.get("/api/storage").get_json()["used"]
    assert len(looks) == 2 and used >= 990


def test_a_look_that_takes_too_long_is_an_answer_and_no_fault(server, monkeypatch):
    _owner, seller = server
    company, real = _who()[1], file_lock.take
    held = storage._alone(company)
    monkeypatch.setattr(file_lock, "take", lambda path, wait=0: real(path, 0))
    try:
        answer = _send(seller, 1000)
    finally:
        held.close()
    assert answer.status_code == 409 and answer.get_json()["error"] == storage.BUSY


# ---- before it is full, and the page -------------------------------------------------------------
def test_the_pages_warn_before_it_is_full(server):
    _owner, seller = server
    assert seller.get("/api/storage").get_json()["state"] == "ok"
    _fill(.85 * MB)
    room = seller.get("/api/storage?look=1").get_json()
    assert room["state"] == "near" and room["limit"] == MB
    assert room["parts"]["reports"] > .8 * MB and sum(room["parts"].values()) == room["used"]
    _fill()
    assert seller.get("/api/storage?look=1").get_json()["state"] == "full"


# ---- clearing old uploads --------------------------------------------------------------------------
def _job(name, status, account, size=100_000):
    memory = SharedMemory(name, owner_account_id=account, store_dir=app.MEMORY_DIR, goal="x")
    memory.set_status(status)
    home = os.path.join(app.UPLOAD_DIR, name)
    os.makedirs(home)
    with open(os.path.join(home, "in.csv"), "wb") as f:
        f.write(b"x" * size)
    return home


def test_a_seller_clears_old_uploads_and_can_go_on(server):
    _owner, seller = server
    account, company = _who()
    done, broken = _job("job-done", "done", account), _job("job-error", "error", account)
    working, waiting = _job("job-running", "running", account), _job("job-waiting", "waiting", account)
    other = _job("job-of-owner", "done", _who("a@example.com")[0])
    for name in ("one.csv", "two.csv", "three.csv"):
        assert _send(seller, 100_000, name).status_code == 200
    _fill(.4 * MB)
    _full(_send(seller, 300_000, "four.csv"))
    room = seller.get("/api/storage?look=1").get_json()
    assert room["old"] >= 200_000
    after = seller.post("/api/storage/tidy")
    assert after.status_code == 200 and after.get_json()["old"] == 0
    assert room["used"] - after.get_json()["used"] == room["old"]
    assert not os.path.exists(done) and not os.path.exists(broken)
    assert os.path.exists(working) and os.path.exists(waiting) and os.path.exists(other)
    # The newest state of the files is complete, and the report is still there.
    assert [f["name"] for f in seller.get("/api/uploads/latest").get_json()["files"]] == [
        "one.csv", "three.csv", "two.csv"]
    assert os.path.exists(os.path.join(metrics_store.company_reports_dir(company), "9999.pdf"))
    assert _send(seller, 100_000, "four.csv").status_code == 200


def test_files_of_a_timed_report_are_kept(server):
    _owner, seller = server
    _account, company = _who()
    assert _send(seller, 5000, "pinned.csv").status_code == 200
    pinned = metrics_store.list_files(metrics_store.latest_upload_dir(company))[0]
    metrics_store.create_scheduled_job(company, "Weekly", "0 8 * * mon", source_mode="fixed_files",
                                       fixed_file_paths=[pinned])
    assert _send(seller, 5000, "later.csv").status_code == 200
    assert seller.post("/api/storage/tidy").status_code == 200
    assert os.path.exists(pinned)


def test_changing_the_file_box_does_not_store_the_files_again(server):
    _owner, seller = server
    assert _send(seller, 300_000).status_code == 200
    before = seller.get("/api/storage?look=1").get_json()["used"]
    for n in range(4):
        assert _send(seller, 100, f"small{n}.csv").status_code == 200
    assert seller.get("/api/storage?look=1").get_json()["used"] - before < 20_000


def test_where_the_disk_has_no_second_names_the_file_is_copied(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_text("same")

    def refuse(*_a):
        raise OSError("another disk")
    monkeypatch.setattr(os, "link", refuse)
    storage.second_name(str(source), str(target))
    assert target.read_text() == "same" and os.stat(target).st_nlink == 1


# ---- the owner ----------------------------------------------------------------------------------------
def test_the_owner_sees_everybody_and_gives_one_account_more(server):
    owner, seller = server
    _fill()
    _full(_send(seller, 1000))
    rooms = {r["email"]: r for r in owner.get("/api/owner/storage").get_json()["rooms"]}
    assert rooms["b@example.com"]["state"] == "full" and rooms["b@example.com"]["limit"] == MB
    assert rooms["a@example.com"]["limit"] is None and rooms["a@example.com"]["used"] >= 0
    url = f"/api/owner/accounts/{_who()[0]}/storage"
    for wrong in (0, -1, "5", True, 1e9):
        assert owner.post(url, json={"gb": wrong}).status_code == 400
    after = owner.post(url, json={"gb": .01}).get_json()
    assert next(r for r in after["rooms"] if r["email"] == "b@example.com")["own"] == int(.01 * 1024 ** 3)
    assert _send(seller, 1000).status_code == 200
    history = owner.get(f"/api/owner/history?account={_who()[0]}").get_json()["history"]
    assert "You changed the storage limit of b@example.com" in [line["what"] for line in history]
    assert owner.post(url, json={"gb": None}).status_code == 200
    _full(_send(seller, 1000))
    assert seller.post(url, json={"gb": 5}).status_code == 403


def test_the_note_about_the_room_goes_with_the_account(server):
    _owner, seller = server
    assert _send(seller, 1000).status_code == 200
    account, company = _who()
    path = account_data.storage_state(company)
    assert os.path.exists(path)
    assert seller.post("/api/account/delete", json={"password": "password1"}).get_json() == {
        "ok": True, "left": 0}
    assert not os.path.exists(path)


# ---- whose a file is ------------------------------------------------------------------------------------
def test_the_owner_of_a_stored_state_is_found_however_it_was_written(site):
    sign_up("a@example.com")
    account, company = _who("a@example.com")
    SharedMemory("written-by-app", owner_account_id=account, store_dir=app.MEMORY_DIR,
                 goal='quotes "owner_account_id": "somebody else" in the text\n  "owner_account_id": "x"')
    for name, state in (("one-line", {"owner_account_id": account}), ("nobody", {"goal": "x"}),
                        ("somebody", {"owner_account_id": "cus_other"})):
        with open(os.path.join(app.MEMORY_DIR, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(state, f)
    assert account_data._jobs(account, company) == ["one-line", "written-by-app"]
    # The same name with another owner is read again.
    with open(os.path.join(app.MEMORY_DIR, "one-line.json"), "w", encoding="utf-8") as f:
        json.dump({"owner_account_id": "cus_somebody_else"}, f)
    assert account_data._jobs(account, company) == ["written-by-app"]


def test_files_of_the_watched_folder_do_not_count(server):
    account, company = _who()
    before = sum(storage.measure(account, company).values())
    folder = file_pickup.folder(company)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "mine.csv"), "wb") as f:
        f.write(b"x" * 5000)
    assert sum(storage.measure(account, company).values()) == before
