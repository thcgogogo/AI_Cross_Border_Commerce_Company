"""
test_owner_watch.py — the owner of the site hears of a fault before a seller has to say so
(owner_watch.py): one email, and "Problems" on /owner.

  - Each kind of fault reaches the owner: work that failed or was cut off, timed work that stopped,
    email that stopped, a disk that is nearly full, a message of a seller.
  - At most one email an hour for the whole site, over several processes and a restart. A fault that
    lasts comes again after a week, and an alert that could not be sent causes no other alert.
  - Nothing is sent when all is well, or for a fault that only the seller can put right.
  - The email holds counts and kinds: no account, file, text of an error or of a message.
  - What failed is shown for an account whose usage records are off, and to nobody but the owner.

Mail goes to a pretend server on this computer. Network-free, no real model. From the project root:

    .venv/bin/python -m pytest tests/test_owner_watch.py -v
"""
import json
import os
import sys
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_drafts, config, db, delivery, marks, metrics_store as ms,  # noqa: E402
                        operator_digest, owner_watch)
from agent_team.models import (ACQ_LISTING, ACQ_VIDEOS, RUN_FAILED, RUN_KIND_ACQ_DRAFT,  # noqa: E402
                               RUN_KIND_REPORT, RUN_SUCCEEDED, AcqDraft, Delivery, Run,
                               ScheduledJob, SchedulerHeartbeat, UsageEvent)
from tests.test_access import OWNER, SELLER, ask, company_of, owner, seller  # noqa: E402,F401
from tests.test_account_mail import post  # noqa: E402,F401
from tests.test_run_repair import start as cut_off  # noqa: E402
from tests.test_usage_records import site, switch  # noqa: E402,F401

SECRET = "sk-secret-of-a-seller customers.xlsx"
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)


@pytest.fixture(autouse=True)
def healthy(monkeypatch):
    """A disk that is half full, and an app that started long ago."""
    monkeypatch.setattr(owner_watch, "_STARTED", datetime.utcnow() - DAY)
    disk(monkeypatch, 50)


def disk(monkeypatch, percent):
    monkeypatch.setattr(owner_watch.shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=100 * 10**9, used=percent * 10**9, free=(100 - percent) * 10**9))


@pytest.fixture
def look(post, seller):  # noqa: F811
    """Rounds of the watch at a time of our own: `look(minutes)` later. Gives the alerts so far."""
    begin = datetime.utcnow()
    owner_watch.patrol(here=True, now=begin)            # the first one only notes where to begin

    def at(minutes, here=True):
        owner_watch.patrol(here=here, now=begin + timedelta(minutes=minutes))
        return post.to(OWNER)
    at.begin = begin
    return at


def failed_run(error, email=SELLER, kind=RUN_KIND_REPORT, job="f1"):
    run_id = ms.create_run(company_of(email), SECRET, kind=kind)
    os.makedirs(os.environ["MEMORY_DIR"], exist_ok=True)
    with open(os.path.join(os.environ["MEMORY_DIR"], f"{job}.json"), "w", encoding="utf-8") as fh:
        json.dump({"run_id": run_id, "status": "error", "error": error}, fh)
    ms.finish_run(run_id, RUN_FAILED, report_path=job)
    return run_id


def shown(client):
    return ask(client, "GET", "/api/owner/problems")


def beat(ago):
    marks.put("scheduler", datetime.utcnow() - ago)


# ---- each kind of fault ---------------------------------------------------------------------------
def test_nothing_is_sent_while_all_is_well(look):
    ms.finish_run(ms.create_run(company_of(SELLER), "goal"), RUN_SUCCEEDED)
    for minutes in (5, 60, 60 * 24, 60 * 24 * 8):
        assert look(minutes) == []


def test_work_that_failed(look):
    failed_run(f"RuntimeError: {SECRET}")
    failed_run(f"ValueError: {SECRET}", job="f2")
    failed_run(f"LLMError: {SECRET}", kind="ar", job="f3")
    (mail,) = look(5)
    text = mail.get_content()
    assert "Work that failed: Report (2)" in text and "https://shop.example.com/owner" in text
    for private in ("sk-", "customers", SELLER, "RuntimeError", "b@"):
        assert private not in text + mail["Subject"]
    assert len(look(70)) == 1                             # told once


def test_work_that_was_cut_off(look):
    cut_off(silent=61)
    look(5)                                               # ended here, and told in the next round
    (mail,) = look(10)
    assert "Work that failed: Report (1)" in mail.get_content()


def test_a_stopped_worker(look):
    beat(5 * MINUTE)
    assert look(4.5, here=False) == []
    beat(11 * MINUTE)
    (mail,) = look(9, here=False)
    assert "timed work has stopped" in mail.get_content()


def test_a_worker_that_never_ran(look, monkeypatch):
    monkeypatch.setattr(owner_watch, "_STARTED", datetime.utcnow())
    assert look(5, here=False) == []                      # the app may only be first to start
    (mail,) = look(15, here=False)
    assert "timed work has stopped" in mail.get_content()


def test_a_full_disk(look, monkeypatch, owner):  # noqa: F811
    disk(monkeypatch, 91)
    (mail,) = look(5)
    assert "nearly full" in mail.get_content()
    assert shown(owner)["health"]["disk"] == {"ok": False, "text": "91% full, 9.0 GB free."}
    monkeypatch.setenv("DISK_FULL_PERCENT", "95")
    assert shown(owner)["health"]["disk"]["ok"]


def test_a_message_of_a_seller(look, seller):  # noqa: F811
    ask(seller, "POST", "/api/messages", {"text": SECRET})
    (mail,) = look(5)
    assert "New messages from sellers: 1." in mail.get_content()
    assert "sk-" not in mail.get_content()


def test_email_that_stopped_is_told_when_it_is_back(look, post, owner):  # noqa: F811
    post.refuse = "554 no"
    ask(owner, "POST", "/api/owner/mail/test")
    assert shown(owner)["health"]["email"]["ok"] is False
    assert look(5) == [] and look(6 * 60) == []
    post.refuse = None
    (mail,) = look(6 * 60 + 10)
    assert "Email does not work" in mail.get_content()


def test_the_group_of_the_owner_is_the_second_way(look, post, owner, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(delivery, "send_wechat_webhook",
                        lambda url, text, **k: sent.append((url, text)) or (True, None))
    ms.merge_profile(company_of(OWNER), {"wechat_webhook": "https://qyapi.weixin.qq.com/hook"})
    post.refuse = "554 no"
    ask(owner, "POST", "/api/owner/mail/test")
    failed_run("RuntimeError: x")
    look(5)
    ((url, text),) = sent
    assert url.startswith("https://qyapi") and "Report (1)" in text and "Email does not work" in text
    look(70)
    assert len(sent) == 1


# ---- how often ---------------------------------------------------------------------------------------
def test_at_most_one_an_hour(look):
    failed_run("RuntimeError: x")
    assert len(look(5)) == 1
    failed_run("RuntimeError: x", job="f2")
    with db.session_scope() as s:
        s.query(Run).filter_by(report_path="f2").update({"finished_at": look.begin + 10 * MINUTE})
    assert len(look(20)) == len(look(60)) == 1
    mails = look(66)
    assert len(mails) == 2 and "Report (1)" in mails[1].get_content()


def test_a_fault_that_lasts_is_told_again_after_a_week(look, monkeypatch):
    disk(monkeypatch, 99)
    assert len(look(5)) == 1
    for days in range(1, 7):
        assert len(look(5 + days * 24 * 60)) == 1
    assert len(look(6 + 7 * 24 * 60)) == 2


def test_a_fault_that_comes_and_goes_does_not_ring_every_hour(look, monkeypatch):
    for n in range(24):                                   # two hours, back and forth
        disk(monkeypatch, 99 if n % 2 else 50)
        mails = look(5 + 5 * n)
    assert len(mails) == 1
    disk(monkeypatch, 50)
    look(3 * 60)
    disk(monkeypatch, 99)
    assert len(look(24 * 60)) == 2                        # a new one the next day is news


def test_a_failed_alert_causes_no_other(look, post):  # noqa: F811
    failed_run("RuntimeError: x")
    post.refuse = "554 no"
    for minutes in range(5, 6 * 60, 5):
        look(minutes)
    with db.session_scope() as s:
        assert s.query(Delivery).filter_by(channel="mail_alert").count() == 1
    post.refuse = None
    (mail,) = look(6 * 60 + 10)
    assert "Report (1)" in mail.get_content() and "Email does not work" not in mail.get_content()


def test_processes_and_a_restart_send_one(look, post, monkeypatch):  # noqa: F811
    """Four that look at the same moment. A restart forgets nothing, because it is in the database."""
    failed_run("RuntimeError: x")
    monkeypatch.setattr(owner_watch, "ROUND", timedelta(0))         # so that all four go on
    now = look.begin + 5 * MINUTE
    threads = [threading.Thread(target=owner_watch.patrol, args=(True, now)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(post.to(OWNER)) == 1


def test_a_mark_is_won_once(site):  # noqa: F811
    now, won = datetime.utcnow(), []
    for until in (now + HOUR, now + 2 * HOUR):
        threads = [threading.Thread(target=lambda: won.append(marks.claim("m", now, until)))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert won.count(True) == 1
    assert marks.claim("m", now + HOUR, now + 2 * HOUR)
    with db.session_scope() as s:
        assert s.query(SchedulerHeartbeat).count() == 1


def test_the_marks_are_no_sign_of_life(site):  # noqa: F811
    marks.put("watch:patrol", datetime.utcnow())
    assert ms.last_scheduler_heartbeat() is None


def test_without_email_nothing_is_lost(seller, owner, monkeypatch):  # noqa: F811
    monkeypatch.delenv("SMTP_HOST", raising=False)
    begin = datetime.utcnow()
    owner_watch.patrol(here=True, now=begin)
    failed_run("RuntimeError: x")
    owner_watch.patrol(here=True, now=begin + 5 * MINUTE)
    assert marks.get("watch:mail") is None                # nobody was told, so nothing counts as told
    found = shown(owner)
    assert found["health"]["email"]["ok"] is None and len(found["failed"]) == 1


# ---- the seller's own matter ------------------------------------------------------------------------
@pytest.mark.parametrize("error", ["KeyRefused: 你的密钥无效", "这个文件没有「订单号」这一列"],
                         ids=["key", "file"])
def test_a_fault_of_the_sellers_own_is_shown_and_not_sent(look, owner, error):  # noqa: F811
    failed_run(error)
    assert look(5) == []
    (one,) = shown(owner)["failed"]
    assert one["seller"] and "密钥" not in one["why"] and "订单" not in one["why"]


@pytest.mark.parametrize("pays", ["1", "0"], ids=["seller", "site"])
def test_a_draft_a_model_refused_is_the_matter_of_who_pays(look, owner, monkeypatch, pays):  # noqa: F811
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", pays)
    now = datetime.utcnow()
    with db.session_scope() as s:
        s.add(AcqDraft(company_id=company_of(SELLER), kind=ACQ_LISTING, platform="amazon",
                       product_id="B0", state="saved", audit_warning="模型没有回答。" + SECRET,
                       created_at=now, updated_at=now))
    mails = look(5)
    (one,) = shown(owner)["failed"]
    assert one["seller"] is (pays == "1") and len(mails) == (0 if pays == "1" else 1)
    assert "sk-" not in json.dumps(shown(owner))


# ---- "Problems" -----------------------------------------------------------------------------------------
def test_everything_that_failed_is_on_the_page(seller, owner, monkeypatch):  # noqa: F811
    cid = company_of(SELLER)
    now = datetime.utcnow()
    failed_run(f"RuntimeError: {SECRET}")
    failed_run(f"ProviderKeyMissing: {SECRET}", job="f2")
    failed_run("", job="f3")
    broken = ms.create_run(cid, SECRET, kind=RUN_KIND_ACQ_DRAFT)
    ms.finish_run(broken, RUN_FAILED)                     # its reason stands in acq_drafts
    with db.session_scope() as s:
        for kind, facts, warning in (
                (ACQ_LISTING, "{}", "写作时出错了。" + SECRET),
                (ACQ_VIDEOS, json.dumps({"videos": {"amazon": {"error": owner_watch.acq_videos.FAILED}}}), None),
                (ACQ_VIDEOS, json.dumps({"videos": {"amazon": {"error": None}}}), None)):
            s.add(AcqDraft(company_id=cid, kind=kind, platform="amazon", product_id=f"B{warning}",
                           state="saved", facts_json=acq_drafts.crypto.encrypt_string(facts),
                           audit_warning=warning, created_at=now, updated_at=now))
        s.add(ScheduledJob(company_id=cid, name_cn="d", cron_expr="0 8 * * *", source_mode="latest_upload",
                           engine_kind=operator_digest.JOB_KIND, last_status=RUN_FAILED, last_run_at=now))
        s.add(Delivery(run_id=broken, channel="email", status="failed", error=f"SMTPDataError: {SECRET}",
                       created_at=now))
        s.add(Delivery(run_id=broken, channel="wechat", status="failed", error=SECRET, created_at=now))
    found = shown(owner)
    works = sorted((one["work"], one["seller"]) for one in found["failed"])
    assert works == sorted([
        ("Report", False), ("Report", False), ("Report", False), (names_of(ACQ_LISTING), False),
        ("Product video", False), ("Morning summary", False), ("Sending a report by email", False),
        ("Sending a report to a WeCom group", True)])
    assert {one["account"] for one in found["failed"]} == {SELLER}
    assert "sk-" not in json.dumps(found) and "customers" not in json.dumps(found)
    assert not any("一" <= c <= "鿿" for c in json.dumps(found, ensure_ascii=False))


def names_of(kind):
    return owner_watch.usage.pack()["work"][kind]


def test_an_account_that_is_not_recorded_is_seen_too(seller, owner):  # noqa: F811
    switch(seller, False)
    ask(seller, "DELETE", "/api/usage")
    failed_run("RuntimeError: x")
    with db.session_scope() as s:
        assert s.query(UsageEvent).filter_by(company_id=company_of(SELLER)).count() == 0
    assert [one["account"] for one in shown(owner)["failed"]] == [SELLER]


def test_old_failures_leave_the_page(seller, owner):  # noqa: F811
    run_id = failed_run("RuntimeError: x")
    with db.session_scope() as s:
        s.query(Run).filter_by(id=run_id).update({"finished_at": datetime.utcnow() - 15 * DAY})
    assert shown(owner)["failed"] == [] and shown(owner)["days"] == 14


def test_only_the_owner_sees_it(seller, site):  # noqa: F811
    ask(seller, "GET", "/api/owner/problems", status=403)
    ask(app.app.test_client(), "GET", "/api/owner/problems", status=401)


# ---- who looks --------------------------------------------------------------------------------------------
def test_the_job_is_registered_and_the_web_looks_only_beside_a_worker(site, monkeypatch):  # noqa: F811
    jobs = {}
    app.register_system_jobs(SimpleNamespace(add_system_job=lambda name, act, cron: jobs.update({name: (act, cron)})))
    act, cron = jobs["owner-watch"]
    rounds = []
    monkeypatch.setattr(owner_watch, "patrol", lambda *a, **k: rounds.append(k))
    act()
    assert cron == "*/5 * * * *" and rounds == [{"here": True}]
    looked = []
    monkeypatch.setattr(owner_watch, "look_soon", lambda: looked.append(1))
    client = app.app.test_client()
    assert client.get("/healthz").status_code == 200 and looked == []
    monkeypatch.setenv("RUN_SCHEDULER", "0")
    assert client.get("/healthz").status_code == 200 and looked == [1]


def test_a_look_never_holds_up_the_web(monkeypatch):
    begun, go_on, asked = threading.Event(), threading.Event(), []

    def slow(*_a, **_k):
        asked.append(1)
        begun.set()
        go_on.wait(5)
        raise RuntimeError("no")                          # which the log gets, and nobody else
    monkeypatch.setattr(owner_watch, "patrol", slow)
    monkeypatch.setitem(owner_watch._NEXT, "look", 0.0)
    for _ in range(20):                                   # Docker asks every 15 seconds
        owner_watch.look_soon()
    assert begun.wait(5)
    go_on.set()
    assert asked == [1]


@pytest.mark.parametrize("value,used", [("80", 80), ("0", 90), ("101", 100), ("abc", 90), ("", 90)],
                         ids=["80", "zero", "too much", "words", "blank"])
def test_the_limit_of_the_disk(monkeypatch, value, used):
    monkeypatch.setenv("DISK_FULL_PERCENT", value)
    assert config.disk_full_percent() == used
