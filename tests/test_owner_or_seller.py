"""
test_owner_or_seller.py — the same fault, told to whoever can do something about it.

  - The owner of the site reads the exact setting. A seller reads that the owner has to do it.
  - 自动收取文件 is a folder on the computer the app runs on: on a server only the owner has it, and a
    seller finds no trace of it. On a computer of one's own everybody has it.
  - A message about a finished check carries the name of that check.
  - An address without encryption says why nobody can sign in there.

Network-free, no real model, no mail. Run from the project root:

    .venv/bin/python -m pytest tests/test_owner_or_seller.py -v
"""
import json
import os
import re

import pytest

import app
from agent_team import (account_data, acq_videos, chat_facts, config, delivery, file_pickup,
                        helpdocs, metrics_store as ms, operator_digest, site_owner)
from agent_team.site_owner import SERVER_WORDS
from tests import test_acquisition_ads as ads
from tests.test_access import ask
from tests.test_sellers_pay import OWNER, SELLER, company, key, site, wire  # noqa: F401
from tests.test_plain_words import CJK

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _source(*path):
    with open(os.path.join(ROOT, "frontend", "js", *path), encoding="utf-8") as fh:
        return fh.read()


def _texts(value):
    """Every Chinese text in an answer."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [t for v in value for t in _texts(v)]
    return [value] if isinstance(value, str) and CJK.search(value) else []


@pytest.fixture
def deployed(site, monkeypatch):  # noqa: F811
    monkeypatch.setenv("APP_ENV", "production")
    return site


@pytest.fixture
def no_tools(monkeypatch):
    monkeypatch.setattr(config, "video_tools", lambda: None)


# ---- one fault, two texts --------------------------------------------------------------------------

def test_the_market_news_that_are_off(deployed):
    for client in (deployed.seller, deployed.owner):
        ask(client, "POST", "/api/market-intel/watchlist",
            {"platforms": ["amazon"], "markets": ["US"], "categories": ["家居"]})
    theirs = ask(deployed.seller, "POST", "/api/market-intel/run", {}, 409)
    assert theirs["code"] == "mi_disabled" and "站点所有者" in theirs["error"]
    assert "MI_ENABLED" in ask(deployed.owner, "POST", "/api/market-intel/run", {}, 409)["error"]
    assert not SERVER_WORDS.search(theirs["error"])


def test_a_test_mail_on_a_site_without_email(deployed):
    theirs = ask(deployed.seller, "POST", "/api/delivery/test", {"channel": "email"})["error"]
    assert "站点所有者" in theirs and not SERVER_WORDS.search(theirs)
    assert ask(deployed.owner, "POST", "/api/delivery/test", {"channel": "email"})["error"] == "SMTP 未配置"


@pytest.mark.parametrize("error, says", [
    ("SMTP 未配置", "还没有设置发邮件"), ("SMTP 发送失败：SMTPServerDisconnected", "邮件服务出了问题"),
    ("SMTP 发送失败：SMTPRecipientsRefused", "检查地址"), ("缺少收件人邮箱", "缺少收件人邮箱"),
    (None, None)], ids=["not set up", "broken", "refused", "no address", "nothing"])
def test_a_mail_that_did_not_go_out(error, says):
    text = delivery.for_seller(error)
    assert text is None if says is None else says in text and not SERVER_WORDS.search(text)


def test_the_morning_mail_shows_a_seller_what_a_seller_can_use(deployed):
    for who, client in ((SELLER, deployed.seller), (OWNER, deployed.owner)):
        cid = company(who)
        ask(client, "POST", "/api/today/digest", {"enabled": True, "time": "08:00", "channels": ["email"]})
        job = operator_digest.get_job(cid)
        ms.record_delivery("email", "failed", job_id=job["id"], error="SMTP 未配置")
        (last,) = ask(client, "GET", "/api/today/digest")["last_deliveries"]
        assert SERVER_WORDS.search(last["error"]) if who == OWNER else "站点所有者" in last["error"]


def test_an_error_that_names_a_setting(deployed):
    error = "请在服务器的 .env 中设置 DEEPSEEK_API_KEY"
    seen = []
    for email in (SELLER, OWNER):
        with app.app.test_request_context():
            app._login_session(app.CUSTOMERS.find_by_email(email))
            seen.append(app._public_run_error(error))
    assert "站点所有者" in seen[0] and not SERVER_WORDS.search(seen[0]) and seen[1] == error


def test_a_column_of_a_file_is_not_taken_for_a_setting(deployed):
    with app.app.test_request_context():
        app._login_session(app.CUSTOMERS.find_by_email(SELLER))
        assert app._public_run_error("文件缺少 ORDER_ID 列") == "文件缺少 ORDER_ID 列"


def test_the_video_page_without_its_tool(deployed, no_tools):
    page = "/api/studio/videos/product?platform=amazon&product_id=B0ABCD1234"
    for client in (deployed.seller, deployed.owner):
        ask(client, "POST", "/api/acquisition/products", ads.PRODUCT)
    theirs = ask(deployed.seller, "GET", page)
    assert theirs["install"] == [] and not theirs["tool"]
    assert any("ffmpeg" in line for line in ask(deployed.owner, "GET", page)["install"])
    with pytest.raises(acq_videos.ProductError) as fault:
        acq_videos._tools(company(SELLER))
    assert "站点所有者" in str(fault.value) and not SERVER_WORDS.search(str(fault.value))


def test_the_place_of_a_pinned_file_is_shown_to_the_owner_only(deployed):
    for who, client in ((SELLER, deployed.seller), (OWNER, deployed.owner)):
        path = os.path.join(app.UPLOAD_DIR, "cbsched", str(company(who)), "orders.csv")
        ms.create_scheduled_job(company(who), "x", "0 8 * * 1", source_mode="fixed_files",
                                fixed_file_paths=[{"role": "orders", "path": path}, path],
                                engine_kind="threeflow")
        (job,) = ask(client, "GET", "/api/scheduled-jobs")["jobs"]
        assert job["fixed_file_paths"] == ([{"role": "orders", "path": path}, path] if who == OWNER
                                           else [{"role": "orders", "path": "orders.csv"}, "orders.csv"])
        # The job itself still knows where its files lie.
        assert ms.get_scheduled_job(job["id"])["fixed_file_paths"][1] == path


def test_what_a_new_seller_opens_names_no_setting(deployed, no_tools):
    """The answers behind the pages of a first visit, on a server."""
    ask(deployed.seller, "POST", "/api/acquisition/products", ads.PRODUCT)
    for path in ("/api/chat", "/api/acquisition", "/api/studio", "/api/today",
                 "/api/studio/videos/product?platform=amazon&product_id=B0ABCD1234",
                 "/api/today/digest", "/api/today/pickup", "/api/model-keys", "/api/scheduled-jobs",
                 "/api/usage", "/api/onboarding/state"):
        found = [t for t in _texts(ask(deployed.seller, "GET", path)) if SERVER_WORDS.search(t)]
        assert not found, (path, found)
    for topic in chat_facts.pack()["topics"]:
        said = _texts(ask(deployed.seller, "POST", "/api/chat/ready", {"topic": topic}))
        assert not [t for t in said if SERVER_WORDS.search(t)], topic


def test_on_a_computer_of_ones_own_everybody_reads_the_setting(site, no_tools):  # noqa: F811
    """There the app is run by whoever uses it, also when two accounts share it."""
    ask(site.seller, "POST", "/api/acquisition/products", ads.PRODUCT)
    ask(site.seller, "POST", "/api/market-intel/watchlist",
        {"platforms": ["amazon"], "markets": ["US"], "categories": ["家居"]})
    assert ask(site.seller, "POST", "/api/delivery/test", {"channel": "email"})["error"] == "SMTP 未配置"
    assert "MI_ENABLED" in ask(site.seller, "POST", "/api/market-intel/run", {}, 409)["error"]
    page = ask(site.seller, "GET", "/api/studio/videos/product?platform=amazon&product_id=B0ABCD1234")
    assert any("ffmpeg" in line for line in page["install"])
    standing = ask(site.seller, "GET", "/api/usage")
    assert standing["runs_site"] and not standing["is_owner"]
    assert not ask(site.seller, "GET", "/api/model-keys")["seller"]


def test_the_pages_hear_from_the_server_who_runs_the_site(deployed):
    for client, runs in ((deployed.seller, False), (deployed.owner, True)):
        assert ask(client, "GET", "/api/usage")["runs_site"] is runs
        assert ask(client, "GET", "/api/model-keys")["seller"] is not runs
        assert ask(client, "GET", "/api/market-intel/watchlist")["seller"] is not runs
    assert "state.usage.runs_site" in _source("errors.js")
    assert "data.seller ?" in _source("views", "model_keys.js")


# ---- the folder on this computer -------------------------------------------------------------------

@pytest.mark.parametrize("env, everyone", [
    ({}, True), ({"APP_ENV": "production"}, False),
    ({"APP_ENV": "production", "PICKUP_FOR_EVERYONE": "1"}, True), ({"PICKUP_FOR_EVERYONE": "0"}, False)],
    ids=["own computer", "server", "server that says so", "computer that says no"])
def test_who_has_the_folder(site, monkeypatch, env, everyone):  # noqa: F811
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert file_pickup.offered(company(OWNER))
    assert file_pickup.offered(company(SELLER)) is everyone


@pytest.fixture
def server(site, monkeypatch):  # noqa: F811
    """A server on which the seller had switched the folder on before."""
    ask(site.seller, "POST", "/api/today/pickup", {"enabled": True})
    monkeypatch.setenv("APP_ENV", "production")
    return site


def test_a_seller_on_a_server_is_refused(server):
    assert ask(server.seller, "GET", "/api/today/pickup") == {"offered": False, "enabled": False}
    for path, body in (("/api/today/pickup", {"enabled": True}), ("/api/today/pickup/check", None),
                       ("/api/scheduled-jobs", {"name_cn": "x", "cron_expr": "*/5 * * * *",
                                                "engine_kind": file_pickup.JOB_KIND})):
        refused = ask(server.seller, "POST", path, body, 403)
        assert refused["code"] == "owner_only" and "「聊天」" in refused["error"]
    job = ms.create_scheduled_job(company(SELLER), "x", "0 8 * * 1")
    ask(server.seller, "POST", "/api/scheduled-jobs/update",
        {"id": job, "engine_kind": file_pickup.JOB_KIND}, 403)


def test_a_folder_that_was_on_is_left_alone_until_it_is_offered_again(server, monkeypatch):
    cid = company(SELLER)
    job = file_pickup.get_job(cid)
    assert job["active"]
    monkeypatch.setattr(file_pickup.os, "scandir", lambda *_a: pytest.fail("the folder was opened"))
    monkeypatch.setattr(file_pickup.os, "listdir", lambda *_a: pytest.fail("the folder was opened"))
    account = app.CUSTOMERS.find_by_email(SELLER)["id"]
    assert not file_pickup.check(cid, account)
    app._execute_scheduled_job(dict(ms.get_scheduled_job(job["id"]), occurrence="1"))
    monkeypatch.undo()
    monkeypatch.setenv("PICKUP_FOR_EVERYONE", "1")
    assert file_pickup.get_job(cid)["active"]


def test_no_page_tells_a_seller_on_a_server_of_the_folder(server):
    seller, owner = (json.dumps([ask(c, "GET", "/api/chat"), ask(c, "GET", "/api/scheduled-jobs")],
                                ensure_ascii=False) for c in (server.seller, server.owner))
    assert "文件夹" not in seller and "自动收取" not in seller
    assert "收文件的文件夹" in owner


def test_the_pages_name_the_folder_only_in_its_own_card():
    folder = os.path.join(ROOT, "frontend", "js", "views")
    named = {name for name in os.listdir(folder)
             if "自动收取" in re.sub(r"(^|\s)//.*", "", _source("views", name), flags=re.M)}
    assert named == {"settings.js"}
    outside = _source("views", "settings.js").partition("function pickupHTML(d)")
    assert "自动收取" not in re.sub(r"(^|\s)//.*", "", outside[0], flags=re.M)
    assert 'd.offered ? pickupHTML(d) : ""' in outside[2]


def test_what_the_model_is_told_of_the_settings_page(server):
    pack = chat_facts.pack_for(company(SELLER))
    told = json.dumps([pack["pages"], pack["places"]], ensure_ascii=False)
    assert "文件夹" not in told and "自动收取" not in told
    assert "自动收取文件" in json.dumps(chat_facts.pack_for(company(OWNER))["places"], ensure_ascii=False)


def test_the_copy_of_the_data_speaks_of_the_folder_only_where_there_is_one(server):
    import zipfile
    said = []
    for who, client in ((SELLER, server.seller), (OWNER, server.owner)):
        with account_data.export(app.CUSTOMERS.find_by_email(who), company(who)) as f:
            said.append(zipfile.ZipFile(f).read("README.txt").decode())
    assert "自动收取文件" not in said[0] and "自动收取文件" in said[1]
    assert "{" not in "".join(said)


# ---- the name of a message -------------------------------------------------------------------------

def _sent(monkeypatch, **more):
    mails, posts = [], []
    monkeypatch.setattr(delivery, "send_email", lambda to, subject, text, *a, **k: (
        mails.append((subject, text)) or (True, None)))
    monkeypatch.setattr(delivery, "send_wechat_webhook", lambda url, text: (
        posts.append(text) or (True, None)))
    return mails, posts


@pytest.mark.parametrize("title", [None, "三流合一核验报告"], ids=["weekly", "a check"])
def test_a_message_carries_the_name_of_its_report(site, monkeypatch, title):  # noqa: F811
    cid = company(SELLER)
    ms.merge_profile(cid, {"wechat_webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=made-up"})
    mails, posts = _sent(monkeypatch)
    run = ms.create_run(cid, "x")
    delivery.deliver_report(company_id=cid, run_id=run, channels=["email", "wechat"],
                            report_markdown="", pdf_path=None, company_name="星河",
                            recipient_email=SELLER, **({"title": title} if title else {}))
    name = title or "经营周报"
    assert mails[0][0] == f"星河 · {name}" and f"本期{name}已生成" in mails[0][1]
    assert f"星河 · {name}" in posts[0]
    for text in (mails[0][1], posts[0]):
        assert ("本周核心结论" in text) is (title is None)
        assert title is None or "周报" not in text


def test_every_scheduled_report_has_a_name_of_its_own():
    source = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    calls = re.findall(r"delivery\.deliver_report\((.*?)\)\n", source, re.S)
    assert len(calls) == 4 and sum("title=" in c for c in calls) == 3      # the fourth is weekly
    names = [e["report_title"] for e in app.crossborder_orchestrator.REGISTRY.values()]
    assert all(CJK.search(n) for n in names)


# ---- an address without encryption -----------------------------------------------------------------

def test_the_pages_learn_whether_a_sign_in_needs_https(site, monkeypatch):  # noqa: F811
    assert ask(site.seller, "GET", "/api/meta")["https_only"] is False
    monkeypatch.setitem(app.app.config, "SESSION_COOKIE_SECURE", True)
    assert ask(app.app.test_client(), "GET", "/api/meta")["https_only"] is True


def test_every_way_to_sign_in_says_so_first():
    errors, join, auth = _source("errors.js"), _source("views", "join.js"), _source("views", "auth.js")
    assert "needsHttps()" in errors.partition("export function loginRequiredHTML")[2][:200]
    before = join.partition("async function load()")[2].partition("api.checkLink")[0]
    assert "needsHttps()" in before and "还没有用掉" in before
    assert "needsHttps()" in auth.partition("export function openLoginModal")[2].partition("\n}")[0]


# ---- help ------------------------------------------------------------------------------------------

def test_help_has_a_part_for_the_owner(site):  # noqa: F811
    client = app.app.test_client()
    page = client.get("/help/site-owner")
    text = page.get_data(as_text=True)
    assert page.status_code == 200 and "FERNET_KEYS" in text and "ffmpeg" in text
    for slug, title in helpdocs.HELP_DOCS:
        shown = client.get(f"/help/{slug}").get_data(as_text=True)
        assert title in shown and 'href="/help/site-owner"' in shown
    assert helpdocs.HELP_DOCS[0][0] == "quickstart" and helpdocs.HELP_DOCS[-1][0] == "site-owner"


def test_settings_named_in_the_owners_help_exist():
    known = "".join(open(os.path.join(ROOT, *p), encoding="utf-8").read() for p in (
        ("agent_team", "config.py"), ("agent_team", "crypto.py"), ("app.py",)))
    named = set(re.findall(r"`([A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9])(?:=[^`]*)?`",
                           helpdocs.load_help_doc("site-owner")))
    assert len(named) > 10 and not [n for n in named if n not in known]


def test_who_is_the_owner(site):  # noqa: F811
    assert site_owner.is_owner(company(OWNER)) and not site_owner.is_owner(company(SELLER))
    assert not site_owner.is_owner(None) and not site_owner.is_owner_email("")
