"""
test_two_sellers.py — nobody can look at, change, delete or start what belongs to somebody else.

Two sellers have the same shop: the same products, files, chats and reports. Then every request the
app knows is sent with what belongs to the first one, by the second seller, by the owner of the
site, by a blocked seller and by a visitor.

  - Whatever they send, every row and file of the first seller stays as it was, no answer holds a
    word of theirs, and nothing is paid with their key or sent to their address.
  - The same request must work for the seller it belongs to. So a refusal is about whose it is and
    not about a mistake in the request, and the check cannot fall asleep.
  - A request that is not in the lists below fails `test_every_request_is_in_one_list`, which says
    what to add.

Network-free, no real model, every key is made up. Run from the project root:

    .venv/bin/python -m pytest tests/test_two_sellers.py -v
"""
import hashlib
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import anthropic
import httpx
import openai
import pytest
from PIL import Image
from sqlalchemy import select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (account_data, agent_store, config, db, delivery, file_pickup,  # noqa: E402
                        fusion_attachments, metrics_store as ms, model_keys, operator_items)
from agent_team import models as m  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from tests import (test_acquisition_ads as ads, test_acquisition_creators as creators,  # noqa: E402
                   test_acquisition_listing as listing, test_acquisition_outreach as outreach,
                   test_acquisition_traffic as traffic, test_discover as discover,
                   test_discover_ideas as ideas, test_discover_market as market,
                   test_discover_trends as trends, test_sellers_pay as pay,
                   test_studio_videos as videos, test_usage_records as records)

OWNER, FIRST, SECOND, BLOCKED = (f"{name}@example.com" for name in "abcd")
MARK = {FIRST: "purple-elephant", SECOND: "green-giraffe"}      # in everything the seller typed
KEY = {FIRST: "sk-made-up-of-the-first-0001", SECOND: "sk-made-up-of-the-second-02"}
HOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={}"
ASIN, ITEM, PASSWORD = "B0ABCD1234", outreach.ITEM, "password1"
TODAY = operator_items.business_today()
# Tables whose rows of an account grow by whatever that account does, also when it is refused.
DIARY = {"audit_log", "usage_events", "usage_model_calls", "sales_totals"}


# ---------------------------------------------------------------------------
# A server with two shops that look the same
# ---------------------------------------------------------------------------
class Post:
    """Stands in for the mail server and for the groups of 企业微信."""

    def __init__(self):
        self.sent = []                  # the address, or the webhook

    def email(self, to, *_a, **_k):
        self.sent.append(to)
        return True, None

    def group(self, webhook, *_a, **_k):
        self.sent.append(webhook)
        return True, None


def _no_network(*_args, **_kwargs):
    raise AssertionError("a test may not use the network")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch, home = pytest.MonkeyPatch(), tmp_path_factory.mktemp("two") / "site"
    before = set(threading.enumerate())
    home.mkdir()
    try:
        yield _world(patch, home)
    finally:
        _wait_for_threads(before)
        patch.undo()


def _world(patch, home):
    db.init_db(str(home / "brain.db"))
    for name in ("DATA_DIR", "UPLOAD_DIR", "OUTPUT_DIR", "MEMORY_DIR"):
        patch.setenv(name, str(home / name.lower()))
        if hasattr(app, name):
            patch.setattr(app, name, str(home / name.lower()))
    patch.setenv("PICKUP_DIR", str(home / "pickup"))
    patch.setattr(ms, "DATA_DIR", str(home / "data_dir"))
    patch.setattr(ms, "UPLOADS_DIR", str(home / "data_dir" / "uploads"))
    patch.setattr(ms, "REPORTS_DIR", str(home / "data_dir" / "reports"))
    patch.setattr(app, "CUSTOMERS", CustomerStore())
    patch.setattr(app.limiter, "enabled", False)
    patch.setenv("SIGNUP_ALLOWED_EMAILS", ",".join((FIRST, SECOND, BLOCKED)))
    patch.setenv("SELLERS_PAY_FOR_AI", "1")
    patch.setenv("EVOLVER_ENABLED", "1")
    patch.setenv("MI_SEARCH_BACKEND", "mock")
    for name, p in config.PROVIDERS.items():
        if name != "ollama":
            patch.setenv(p["env_key"], pay.server_key(name))
    patch.setattr(file_pickup, "SETTLE_SECONDS", 0)
    wire, post = pay.Wire(), Post()
    patch.setattr(openai, "OpenAI", wire.openai)
    patch.setattr(anthropic, "Anthropic", wire.claude)
    patch.setattr(delivery, "send_email", post.email)
    patch.setattr(delivery, "send_wechat_webhook", post.group)
    patch.setattr(httpx, "stream", _recalls(httpx.Client))
    patch.setattr(httpx, "get", _no_network)
    patch.setattr(model_keys, "_accepted", lambda *_a: True)
    tools = home.parent / "tools"
    tools.mkdir()
    for name in ("ffmpeg", "ffprobe"):
        (tools / name).write_text(videos.STAND_IN.format(python=sys.executable), encoding="utf-8")
        (tools / name).chmod(0o755)
        patch.setenv(f"{name.upper()}_PATH", str(tools / name))

    clients = {email: records.sign_up(email) for email in (OWNER, FIRST, SECOND, BLOCKED)}
    shops = {email: _furnish(clients[email], email, patch) for email in (FIRST, SECOND)}
    invited = _ok(clients[OWNER].post("/api/owner/invitations", json={"email": "new@example.com"}))
    with db.session_scope() as s:
        shops[FIRST].invited = s.query(m.AccountLink.id).filter_by(email="new@example.com").one()[0]
        s.query(m.Account).filter_by(email=BLOCKED).one().status = m.ACCOUNT_SUSPENDED
    out = SimpleNamespace(home=home, wire=wire, post=post, clients=clients, shops=shops,
                          visitor=app.app.test_client(), patch=patch, backup=home.parent / "backup")
    out.cookies = {email: _cookie(c) for email, c in clients.items()}
    _keep(out)
    return out


def _recalls(client):
    def stream(method, url, **kwargs):
        def answer(_request):
            return httpx.Response(200, json=[])
        return client(transport=httpx.MockTransport(answer)).stream(method, url, **kwargs)
    return stream


def _ok(r, status=200):
    assert r.status_code == status, r.get_data(as_text=True)[:500]
    return r.get_json()


def _csv(header, *rows, name="f.csv"):
    return io.BytesIO(ads._csv(header, rows)), name


def _photo(name="front.jpg", top=200):
    out = io.BytesIO()
    image = Image.new("RGB", (900, 900), (238, 238, 236))
    image.paste((30, 80, 170), (300, top, 600, 800))
    image.save(out, "JPEG")
    return io.BytesIO(out.getvalue()), name


def _clip(name="a.mov"):
    body = b"\0\0\0\x18ftypqt  " + name.encode() + json.dumps(videos.said()).encode()
    return io.BytesIO(body), name


def _finance(word):
    """The files of each finance check, with something wrong in each."""
    return {
        "recon": ("/api/recon/run", lambda: {
            "platform_key": "generic", "period": "2026-06",
            "platform_file": _csv(
                ["交易时间", "交易号", "商户订单号", "状态", "订单金额", "结算金额", "手续费"],
                ["2026-06-01", "WX1", f"{word}-1", "SUCCESS", "100.00", "100.00", "0.60"],
                ["2026-06-02", "WX2", f"{word}-2", "SUCCESS", "70.00", "70.00", "0.40"]),
            "bank_file": _csv(["交易日期", "收入金额"], ["2026-06-03", "99.40"]),
            "ledger_file": _csv(["商户订单号", "下单时间", "订单金额"],
                                [f"{word}-1", "2026-06-01", "100.00"],
                                [f"{word}-9", "2026-06-01", "55.00"])}),
        "ar": ("/api/ar/run", lambda: {
            "format_key": "通用", "period": "2026-06",
            "invoices_file": _csv(["发票号", "客户编号", "客户名称", "到期日", "金额"],
                                  [f"INV-{word}", "C1", f"{word} 公司", "2026-05-01", "5000"]),
            "payments_file": _csv(["流水号", "客户编号", "收款日期", "收款金额"],
                                  ["P9", "C2", "2026-06-30", "100"])}),
        "threeflow": ("/api/crossborder/threeflow/run", lambda: _papers(word)),
    }


def _papers(word):
    return {
        "period": "2026-06",
        "orders_file": _csv(["订单号", "卖方", "买方", "金额", "币种", "数量", "日期"],
                            [f"{word}-1", "甲公司", word, "1000", "USD", "10", "2026-06-10"],
                            [f"{word}-2", "甲公司", word, "900", "USD", "9", "2026-06-01"]),
        "receipts_file": _csv(["订单号", "收款主体", "收款金额", "币种", "收款日期"],
                              [f"{word}-1", "甲公司", "1000", "USD", "2026-06-20"]),
        "customs_file": _csv(["报关单号", "订单号", "经营单位", "成交金额", "数量", "报关日期"],
                             ["BG1", f"{word}-1", "甲公司", "1000", "10", "2026-06-12"]),
        "invoices_file": _csv(["发票号", "订单号", "销售方", "价税合计", "数量", "开票日期"],
                              ["FP1", f"{word}-1", "乙公司", "800", "10", "2026-06-11"])}


def _furnish(client, email, patch):
    """A shop with something of every kind in it. Returns what its things are called: the numbers
    and names that a request can hold."""
    word, wait = MARK[email], (lambda job: pay.finished(client, job))
    account = app.CUSTOMERS.find_by_email(email)
    company = ms.get_or_create_company(email)
    x = SimpleNamespace(email=email, word=word, account=account["id"], company=company)
    model_keys._store(email, "qwen", "cn", KEY[email], True)

    def post(url, body=None, status=200, **options):
        return _ok(client.post(url, **({"json": body} if body is not None else {}), **options), status)

    # The company and what it knows.
    post("/api/company-brain/profile", {"company_name": word, "industry": "", "business_desc": word})
    post("/api/company-brain/branding", data={
        "wechat_webhook": HOOK.format(word), "logo": _photo("logo.jpg")})
    x.term = post("/api/company-brain/glossary", {"term": word, "definition": word})["glossary"][0]["id"]
    x.preference = post("/api/company-brain/preferences", {"instruction": word})["preferences"][0]["id"]
    post("/api/uploads", data={"files": [
        _csv(["日期", "销售额", "店铺"], ["2026-06-01", "100", word], name=f"{word}{n}.csv")
        for n in ("", "-2")]})
    x.upload, x.second_upload = ms.list_files(ms.latest_upload_dir(company))

    # A report, and what hangs on it.
    x.job = post("/api/run", data={"goal": f"{word} 周报", "files": _csv(
        ["日期", "销售额"], ["2026-06-01", "100"])})["job_id"]
    x.run = wait(x.job)["run_id"]
    os.makedirs(os.path.join(app.OUTPUT_DIR, x.job), exist_ok=True)
    with open(os.path.join(app.OUTPUT_DIR, x.job, "made.txt"), "w", encoding="utf-8") as f:
        f.write(word)
    x.feedback = post("/api/feedback", {"run_id": x.run, "vote": "down", "section_title": "结论",
                                        "comment": f"以后先写 {word}"})["id"]
    x.schedule = post("/api/scheduled-jobs", {
        "name_cn": word, "cron_expr": "0 8 * * mon", "goal_template": word, "source_mode": "fixed_files",
        "fixed_file_paths": [x.upload], "delivery_channels": ["email"]})["job_id"]

    # The finance checks, and one problem of each.
    for name, (url, data) in _finance(word).items():
        started = post(url, data=data())
        done = wait(started["job_id"])
        assert done["status"] == "done", done
        setattr(x, name, done["run_id"])
    x.exception = _ok(client.get("/api/recon/exceptions"))["exceptions"][0]["id"]
    x.ar_flag = _ok(client.get("/api/ar/flags"))["flags"][0]["id"]
    x.paper = _ok(client.get("/api/crossborder/threeflow/flags"))["flags"][0]["id"]
    post("/api/cash/settings", {"assumptions": {"buffer_cny": 50000}, "manual_inputs": {
        "opening_balances": {"CNY": 30000, "USD": 0}}})
    x.cash = wait(post("/api/cash/run", {})["job_id"])["run_id"]
    pinned = _papers(word)
    pinned.update(name=word, cron="0 9 * * mon", channels="email")
    x.pinned = post("/api/crossborder/threeflow/schedule", data=pinned)["job_id"]
    x.pinned_file = ms.get_scheduled_job(x.pinned)["fixed_file_paths"][0]["path"]
    ms.save_mi_watchlist(company, {"platforms": ["amazon"], "markets": ["US"], "category": word,
                                   "active": True})
    ms.upsert_mi_pool("2026-06-21", {"period_label": "2026-06-21", "items": [], "sections": {}})
    x.news = wait(post("/api/market-intel/run", {})["job_id"])["run_id"]
    x.reminder, x.sent_reminder, x.unsure_reminder = (
        ms.record_dunning_draft(company, f"{word}-{n}", "reminder", draft_body=word, amount=500,
                                run_id=x.ar)["id"] for n in range(3))
    post(f"/api/ar/dunning/{x.sent_reminder}/mark-sent", {"body": word})
    with db.session_scope() as s:
        s.get(m.DunningMessage, x.unsure_reminder).state = m.DUNNING_STATE_UNKNOWN
        found = s.query(m.OperatorItem).filter_by(company_id=company, state=m.ITEM_OPEN).order_by(
            m.OperatorItem.id).limit(3).all()
        assert len(found) == 3, "the finance checks made too few lasting problems"
        x.item, x.closed, x.held = (i.id for i in found)
        found[1].state, found[1].closed_at = m.ITEM_CLOSED_BY_DATA, datetime.utcnow()
        found[2].state, found[2].held_by_run_id = m.ITEM_HELD, x.recon
    file_pickup.save_job(company, enabled=True)
    with open(os.path.join(file_pickup.folder(company), f"{word}.csv"), "w", encoding="utf-8") as f:
        f.write(word)

    # An import that broke off in the middle.
    x.importing = hashlib.sha256(word.encode()).hexdigest()[:12]
    app._persist_import_job({
        "job_id": x.importing, "company_id": company, "customer_id": x.account, "status": "error",
        "total": 1, "done": 1, "cost": 0.0, "_inputs": [(f"{word}.csv", word)], "_onboarding": False,
        "files": [{"name": f"{word}.csv", "status": "error", "metrics": 0}]})

    # 获客: the same products, reports and creators in both shops.
    x.product = post("/api/acquisition/products", {**ads.PRODUCT, "name": word})["product"]["id"]
    x.tiktok = post("/api/acquisition/products", {**creators.PRODUCT, "name": word})["product"]["id"]
    ads._ads(client, ads._line(f"{word} mat", 40, 0), ads._line("yoga mat", 60, 3))
    traffic._traffic(client, traffic._row(1000, 70))
    traffic._traffic(client, traffic._row(2000, 140), period=traffic.WAS)
    creators._send(client, creators._orders(word, 14, 12) + creators._new())
    page = _ok(client.get("/api/acquisition"))
    waiting = {i.get("term"): i["key"] for i in page["actions"]["items"]}
    x.suggestion = waiting.pop(f"{word} mat")       # a search that only this shop has
    post("/api/acquisition/actions", {"keys": list(waiting.values())[:1], "decision": "later"})
    with db.session_scope() as s:
        x.action = s.query(m.AcqAction.id).filter_by(company_id=company).first()[0]
    outreach._facts(client)
    outreach._add(client, f"{word}\nquiet-{word}")
    x.creator, x.quiet = outreach._id(client, word), outreach._id(client, f"quiet-{word}")
    outreach._call(client, f"/{x.quiet}/text", {"text": outreach.GOOD.replace("yogajane", f"quiet-{word}")})
    outreach._call(client, f"/{x.quiet}/sent")

    # 商品素材.
    x.studio = post("/api/studio/products", {"platform": "amazon", "name": word})["product_id"]
    _ok(client.post(listing.URL, data={**listing.CURRENT, "facts": f"{word}\n厚度：6 mm",
                                       "supplier": "6 mm thick TPE yoga mat"}))
    photos = f"/api/acquisition/pictures/amazon/{ASIN}"
    x.photo = _ok(client.post(f"{photos}/photos", data={"photo": _photo()}))["photos"][0]["id"]
    post(f"{photos}/photos/{x.photo}", {"angle": "front", "marks": False})
    post(f"{photos}/photos/{x.photo}/outline", {"ok": True})
    x.clip = _ok(client.post(f"/api/studio/videos/amazon/{ASIN}/clips",
                             data={"clip": _clip(f"{word}.mov")}))["clips"][0]["id"]

    # 发现新品.
    x.idea = post("/api/acquisition/discover", {**discover.FORM, "name": word})["candidate"]["id"]
    market._upload(client, {"id": x.idea}, market._products(), market._terms())
    post(f"/api/acquisition/discover/{x.idea}/test", {"product_id": "B0TEST9999", "start": str(TODAY)})
    x.list = ideas._paste(client, f"{ideas.WORDS}\n{word} +90%")["lists"][0]["id"]
    page = ideas._products(client, "portable blender", category=ideas.PETS)
    x.sorted = next(i["id"] for i in page["lists"] if i["category"] == ideas.PETS)

    # Talking.
    chat = post("/api/chat/ready", {"topic": "today"})
    x.chat = chat["id"]
    post("/api/messages", {"text": word, "page": "/chat"})
    with db.session_scope() as s:
        x.message = s.query(m.SupportMessage.id).filter_by(account_id=x.account).first()[0]

    # Goals of the agent in each state, made by hand: no model has to answer for them.
    x.done = _goal(x, m.AGENT_DONE, steps=[{"n": 1, "kind": "do", "tool": "mark", "ok": True, "text": word,
                                            "undo": {"kind": "action", "id": x.action}}])
    x.paused, x.working = _goal(x, m.AGENT_PAUSED, why="manual"), _goal(x, m.AGENT_WORKING)
    x.question = {"id": f"q{company}", "mark": f"sign-{word}"}
    x.waiting = _goal(x, m.AGENT_WAITING, steps=[{"n": 1, "kind": "ask", "tool": "ask_seller", "text": word}],
                      ask={**x.question, "kind": "text", "question": word, "tool": "ask_seller",
                           "step": 1, "changed": False})

    # Fusion and what it learned. The rows are made by hand: a seller cannot reach it.
    x.talk = ms.create_fusion_conversation(x.account, title=word)
    ms.append_fusion_message(x.talk, "user", word)
    x.attached = _attach(x, word)
    with db.session_scope() as s:
        s.add_all([m.ExperienceConsent(company_id=company, enabled=True),
                   m.ExperienceStep(company_id=company, run_id=x.run, step="write", workflow="report",
                                    **_rest(m.ExperienceStep, {"company_id", "run_id", "step", "workflow"}))])
        learned = m.ExperiencePrinciple(company_id=company, workflow="report", step="write",
                                        digest=word, content=_principle(word))
        s.add(learned)
        s.flush()
        x.learned = learned.id
        s.add(m.ExperienceUse(company_id=company, run_id=x.run, principle_id=learned.id))
    return x


def _goal(x, state, **record):
    call = {"id": "c1", "type": "function", "function": {"name": "ask_seller", "arguments": "{}"}}
    messages = [{"role": "user", "content": x.word}]
    memory = {"messages": messages, "session": {"told": [x.word]}, "pending": [call] if record.get("ask") else [],
              "started": None, "yes": None, "turn": 0, "calls": 0, "stale": 0, "found": False, "repairs": 0,
              "extra": 0, "no_more": False, "closing": None}
    goal = agent_store.create(x.company, x.account, x.word, {
        "plan": x.word, "steps": [], "ask": None, "report": None, "why": None, "doing": None, **record}, memory)
    assert state == goal.state or agent_store.save(goal, state)
    return goal.id


def _principle(word):
    from agent_team import crypto
    return crypto.encrypt_string(json.dumps({"principle": f"write {word} first", "triples": [
        [word, "comes", "first"]]}))


def _rest(table, given):
    """A value for every other column that must have one."""
    out = {}
    for c in table.__table__.columns:
        if c.name not in given and not c.nullable and c.default is None and not c.primary_key:
            kind = str(c.type)
            out[c.name] = datetime.utcnow() if "DATE" in kind else 1 if "INT" in kind else "x"
    return out


def _attach(x, word):
    from werkzeug.datastructures import FileStorage
    file = FileStorage(io.BytesIO(word.encode()), filename="note.txt")
    return fusion_attachments.accept_attachment(x.account, x.talk, "note.txt", file)["id"]


# ---------------------------------------------------------------------------
# What a request is, for the seller whose things it names
# ---------------------------------------------------------------------------
def ask(_path="", /, body=None, form=None, query=None, quiet=False, status=None, **where):
    """One way to send a request. `where` says which of a shop's things stands in each place of
    the address; `body`, `form` and `query` are made from the shop. `quiet`: a stranger gets an
    ordinary answer, only with nothing in it. `status`: what a seller gets who asks for the own
    thing, when it is not a success, and why is said beside it."""
    return SimpleNamespace(where=where, body=body, form=form, query=query, quiet=quiet, status=status)


def also(*ways):
    """Several things of a shop that one request can name."""
    return ways


def same(value):
    """The same for every shop."""
    return lambda x: value


ORDERS = same({"label": "已核实"})
ON_ASIN = {"platform": lambda x: "amazon", "product_id": lambda x: ASIN}
PICTURES = "/api/acquisition/pictures/<platform>/<product_id>"
VIDEOS = "/api/studio/videos/<platform>/<product_id>"
IDEA = "/api/acquisition/discover/<int:candidate_id>"
IDEAS = "/api/acquisition/discover/ideas"
DUNNING = "/api/ar/dunning/<int:msg_id>"
TALK = "/api/fusion/conversations/<int:conversation_id>"
GOAL = "/api/agent/goals/<int:run_id>"
WHO = "/api/acquisition/outreach/<int:creator_id>"
of_run = {"run_id": lambda x: x.run}

# 1. They name one thing of one seller, by its number or its name. Everybody else is refused, and
#    the seller it belongs to is not.
THEIRS = {
    "POST /api/acquisition/actions": ask(body=lambda x: {
        "keys": [x.suggestion], "decision": "done"}),
    "DELETE /api/acquisition/actions/<int:action_id>": ask(action_id=lambda x: x.action),
    f"POST {IDEA}": ask(candidate_id=lambda x: x.idea, body=lambda x: {**discover.FORM, "name": "neu"}),
    f"DELETE {IDEA}": ask(candidate_id=lambda x: x.idea),
    f"POST {IDEA}/costs": ask(candidate_id=lambda x: x.idea),
    f"POST {IDEA}/launches": ask(candidate_id=lambda x: x.idea, body=same({"launched": "50", "succeeded": "1"})),
    f"POST {IDEA}/market": ask(candidate_id=lambda x: x.idea, form=lambda x: {
        "files": [(io.BytesIO(market._products(updated="21.12.2026")), "p.csv"),
                  (io.BytesIO(market._terms(updated="21.12.2026")), "t.csv")]}),
    f"DELETE {IDEA}/market": ask(candidate_id=lambda x: x.idea),
    f"POST {IDEA}/recalls": ask(candidate_id=lambda x: x.idea, body=same({"word": "blender"})),
    f"POST {IDEA}/rules": ask(candidate_id=lambda x: x.idea, body=same({"answers": {"copy": "no"}})),
    f"POST {IDEA}/test": ask(candidate_id=lambda x: x.idea, body=lambda x: {
        "product_id": "B0TEST8888", "start": str(TODAY)}),
    f"DELETE {IDEA}/test": ask(candidate_id=lambda x: x.idea),
    f"POST {IDEA}/trends": ask(candidate_id=lambda x: x.idea, form=lambda x: {"files": _trend()}),
    f"DELETE {IDEAS}/<int:list_id>": ask(list_id=lambda x: x.list),
    f"POST {IDEAS}/<int:list_id>/sort": ask(list_id=lambda x: x.list),
    f"POST {IDEAS}/<int:list_id>/word": ask(list_id=lambda x: x.list, body=same(
        {"word": "neck fan", "kind": "product"})),
    f"POST {IDEAS}/<int:list_id>/trends": ask(list_id=lambda x: x.sorted, form=lambda x: {"files": _trend()}),
    f"POST {WHO}": ask(creator_id=lambda x: x.quiet, body=same({"to": "replied"})),
    f"DELETE {WHO}": ask(creator_id=lambda x: x.creator, quiet=True),
    f"POST {WHO}/draft": ask(creator_id=lambda x: x.creator),
    f"POST {WHO}/text": ask(creator_id=lambda x: x.creator, body=same({"text": "Hi"})),
    f"POST {WHO}/sent": ask(creator_id=lambda x: x.creator),
    f"DELETE {WHO}/sent": ask(creator_id=lambda x: x.quiet),
    "POST /api/acquisition/products/<int:product_id>": ask(
        product_id=lambda x: x.product, body=same({**ads.PRODUCT, "name": "neu"})),
    "DELETE /api/acquisition/products/<int:product_id>": ask(product_id=lambda x: x.product),
    "POST /api/acquisition/products/<int:product_id>/tiktok": ask(
        product_id=lambda x: x.tiktok, body=same({"commission_pct": "10", "creator_share_pct": "50"})),
    "POST /api/acquisition/creators/samples": ask(body=lambda x: {
        "creator": x.word, "product": x.tiktok, "samples": "2"}),
    f"POST {PICTURES}/photos/<photo_id>": ask(**ON_ASIN, photo_id=lambda x: x.photo, body=same({"angle": "back"})),
    f"DELETE {PICTURES}/photos/<photo_id>": ask(**ON_ASIN, photo_id=lambda x: x.photo),
    f"POST {PICTURES}/photos/<photo_id>/outline": ask(**ON_ASIN, photo_id=lambda x: x.photo,
        body=same({"ok": False})),
    f"DELETE {PICTURES}/photos/<photo_id>/outline": ask(**ON_ASIN, photo_id=lambda x: x.photo),
    "GET /api/acquisition/pictures/photo": ask(query=lambda x: {
        "platform": "amazon", "product_id": ASIN, "photo_id": x.photo}),
    f"DELETE {VIDEOS}/clips/<clip_id>": ask(**ON_ASIN, clip_id=lambda x: x.clip),
    "GET /api/studio/videos/clip": ask(query=lambda x: {
        "platform": "amazon", "product_id": ASIN, "clip_id": x.clip}),
    "POST /api/studio/products/<platform>/<product_id>": ask(
        platform=same("amazon"), product_id=lambda x: x.studio, body=same({"name": "neu"})),
    "DELETE /api/studio/products/<platform>/<product_id>": ask(
        platform=same("amazon"), product_id=lambda x: x.studio),
    f"POST {DUNNING}/edit": ask(msg_id=lambda x: x.reminder, body=same({"body": "neu"})),
    f"POST {DUNNING}/approve": ask(msg_id=lambda x: x.reminder),
    f"POST {DUNNING}/dismiss": ask(msg_id=lambda x: x.reminder),
    f"POST {DUNNING}/send": ask(msg_id=lambda x: x.reminder, body=same({"channel": "wechat"})),
    f"POST {DUNNING}/mark-sent": ask(msg_id=lambda x: x.reminder, body=lambda x: {"body": x.word}),
    f"POST {DUNNING}/undo-sent": ask(msg_id=lambda x: x.sent_reminder),
    f"POST {DUNNING}/reconcile": ask(msg_id=lambda x: x.unsure_reminder, body=same({"received": True})),
    "POST /api/ar/flags/<int:flag_id>/classify": ask(flag_id=lambda x: x.ar_flag, body=same({"label": "已确认"})),
    "POST /api/recon/exceptions/<int:exc_id>/classify": ask(exc_id=lambda x: x.exception,
        body=same({"label": "已核对"})),
    "POST /api/crossborder/flags/<int:flag_id>/classify": ask(flag_id=lambda x: x.paper, body=ORDERS),
    "POST /api/today/items/<int:item_id>/decide": ask(item_id=lambda x: x.item,
        body=lambda x: {"action": _action(x)}),
    "POST /api/today/items/<int:item_id>/snooze": ask(item_id=lambda x: x.item, body=same({"days": 3})),
    "POST /api/today/items/<int:item_id>/undo": ask(item_id=lambda x: x.closed),
    "POST /api/today/held/<int:run_id>/confirm": ask(run_id=lambda x: x.recon),
    "POST /api/today/held/<int:run_id>/reject": ask(run_id=lambda x: x.recon),
    "GET /api/today/history": ask(query=lambda x: {"item": x.item}),
    "GET /api/chat/<int:conversation_id>": ask(conversation_id=lambda x: x.chat),
    "DELETE /api/chat/<int:conversation_id>": ask(conversation_id=lambda x: x.chat),
    "GET /api/chat/<int:conversation_id>/pdf": ask(conversation_id=lambda x: x.chat,
        query=lambda x: {"turn": x.chat}),
    "POST /api/chat/ready": ask(body=lambda x: {"topic": "costs", "chat": x.chat}),
    "POST /api/chat/ask": ask(body=lambda x: {"question": "哪些广告在浪费钱？", "chat": x.chat}),
    "POST /api/agent/goals": ask(body=lambda x: {
        "text": "好的", "ask": x.question["id"], "mark": x.question["mark"]}),
    f"GET {GOAL}": ask(run_id=lambda x: x.done),
    f"DELETE {GOAL}": ask(run_id=lambda x: x.done),
    f"POST {GOAL}/answer": ask(run_id=lambda x: x.waiting, body=lambda x: {
        "ask": x.question["id"], "mark": x.question["mark"], "text": "neu"}),
    f"POST {GOAL}/stop": ask(run_id=lambda x: x.working),
    f"POST {GOAL}/pause": ask(run_id=lambda x: x.working, body=same({"things": ["listing:neu"]})),
    f"POST {GOAL}/go-on": ask(run_id=lambda x: x.paused),
    f"POST {GOAL}/steps/<int:number>/undo": ask(run_id=lambda x: x.done, number=same(1)),
    "POST /api/chat/files": ask(form=lambda x: {"chat": str(x.chat), "files": (
        io.BytesIO(ads._csv(ads.OLD, [ads._line("neu", 10, 1), ads.TAIL])), "terms.csv")}),
    "GET /api/company-brain/import/<job_id>": ask(job_id=lambda x: x.importing),
    "POST /api/company-brain/import/<job_id>/retry": ask(job_id=lambda x: x.importing),
    "POST /api/company-brain/glossary/update": ask(quiet=True, body=lambda x: {
        "id": x.term, "term": "neu", "definition": "neu"}),
    "POST /api/company-brain/glossary/delete": ask(quiet=True, body=lambda x: {"id": x.term}),
    "POST /api/company-brain/preferences/toggle": ask(quiet=True,
        body=lambda x: {"id": x.preference, "active": False}),
    "POST /api/company-brain/preferences/delete": ask(quiet=True, body=lambda x: {"id": x.preference}),
    "POST /api/company-brain/experience": also(
        ask(body=lambda x: {"action": "principle", "principle_id": x.learned, "enabled": False}),
        ask(body=lambda x: {"action": "correct", "feedback_id": x.feedback, "step": "write"}),
        ask(body=lambda x: {"action": "rate", "applied": True, "run_id": x.run, "step": "write",
                            "principle_id": x.learned, "helpful": True})),
    "DELETE /api/company-brain/experience": ask(body=lambda x: {"principle_id": x.learned}),
    "POST /api/feedback": ask(body=lambda x: {"run_id": x.run, "vote": "up", "section_title": "结论"}),
    "POST /api/feedback/save-preference": ask(body=lambda x: {"id": x.feedback}),
    "POST /api/scheduled-jobs": ask(body=lambda x: {
        "name_cn": "neu", "cron_expr": "0 8 * * mon", "source_mode": "fixed_files",
        "fixed_file_paths": [x.upload]}),
    "POST /api/scheduled-jobs/update": also(
        ask(body=lambda x: {"id": x.schedule, "name_cn": "neu"}),
        # The own schedule, with a file of the other shop.
        ask(body=lambda x: {"id": x.asks.schedule, "source_mode": "fixed_files",
                            "fixed_file_paths": [x.second_upload]})),
    "POST /api/scheduled-jobs/delete": ask(body=lambda x: {"id": x.pinned}),
    "GET /api/status/<job_id>": ask(job_id=lambda x: x.job),
    "GET /api/files/<job_id>/<path:filename>": ask(job_id=lambda x: x.job, filename=same("made.txt")),
    "GET /api/reports/<int:run_id>": ask(**of_run),
    "GET /api/reports/<int:run_id>/download": ask(**of_run),
    "GET /api/recon/result/<int:run_id>": ask(run_id=lambda x: x.recon),
    "GET /api/recon/ledger/<int:run_id>": ask(run_id=lambda x: x.recon),
    "GET /api/recon/exceptions": ask(quiet=True, query=lambda x: {"run_id": x.recon}),
    "GET /api/ar/result/<int:run_id>": ask(run_id=lambda x: x.ar),
    "GET /api/ar/ledger/<int:run_id>": ask(run_id=lambda x: x.ar),
    "GET /api/ar/flags": ask(quiet=True, query=lambda x: {"run_id": x.ar}),
    "GET /api/ar/dunning": ask(quiet=True, query=lambda x: {"run_id": x.ar}),
    "GET /api/crossborder/<kind>/result/<int:run_id>": ask(kind=same("threeflow"), run_id=lambda x: x.threeflow),
    "GET /api/crossborder/<kind>/flags": ask(kind=same("threeflow"), quiet=True,
        query=lambda x: {"run_id": x.threeflow}),
    "GET /api/cash/result/<int:run_id>": ask(run_id=lambda x: x.cash),
    "GET /api/market-intel/result/<int:run_id>": ask(run_id=lambda x: x.news),
    f"GET {IDEAS}/state": ask(query=lambda x: {"list": x.list}),
}

# 2. The same for Fusion, which on a server is the owner's alone: here everybody may use it.
FUSION = {
    f"GET {TALK}": ask(conversation_id=lambda x: x.talk),
    f"PATCH {TALK}": ask(conversation_id=lambda x: x.talk, body=same({"title": "neu"})),
    f"DELETE {TALK}": ask(conversation_id=lambda x: x.talk),
    f"POST {TALK}/attach": ask(conversation_id=lambda x: x.talk,
        form=lambda x: {"file": (io.BytesIO(b"neu"), "neu.txt")}),
    f"POST {TALK}/handoff": ask(conversation_id=lambda x: x.talk),
    f"GET {TALK}/export": ask(conversation_id=lambda x: x.talk),
    f"GET {TALK}/attachments/<int:attachment_id>/download": ask(
        conversation_id=lambda x: x.talk, attachment_id=lambda x: x.attached),
    "POST /api/fusion/chat": ask(body=lambda x: {
        "conversation_id": x.talk, "text": "neu", "models": ["qwen4-max"]}),
}

# 3. They name nothing, or something that both shops have, such as a product by its ID. Everybody
#    gets and changes only the own.
OWN = {
    "GET /api/me": ask(), "GET /api/agents": ask(), "GET /api/meta": ask(), "GET /api/industries": ask(),
    "GET /api/account/export": ask(),
    "POST /api/account/password": ask(body=same({"password": PASSWORD, "new_password": "password2"})),
    "POST /api/account/delete": ask(body=same({"password": PASSWORD})),
    "GET /api/agent": ask(),
    "POST /api/agent/settings": ask(body=same({"mode": "manual", "limit": 2})),
    "GET /api/acquisition": ask(),
    "GET /api/acquisition/template": ask(),
    "POST /api/acquisition/products": ask(body=same({**ads.PRODUCT, "product_id": "B0NEW12345"})),
    "POST /api/acquisition/products/import": ask(form=lambda x: {"file": _csv(
        ["平台", "商品 ID", "SKU", "币种", "售价", "商品成本", "运费", "平台费率（%）", "每单想留的利润"],
        ["Amazon", ASIN, "", "USD", 26, 6, 4, 15, 5], name="costs.csv")}),
    "GET /api/acquisition/ads": ask(),
    "POST /api/acquisition/ads": ask(form=lambda x: {"files": (
        io.BytesIO(ads._csv(ads.OLD, [ads._line("yoga mat", 90, 1), ads.TAIL])), "terms.csv")}),
    "DELETE /api/acquisition/ads": ask(),
    "GET /api/acquisition/ads/export": ask(),
    "POST /api/acquisition/ads/brand": ask(body=same({"words": "neu"})),
    "GET /api/acquisition/traffic": ask(),
    "POST /api/acquisition/traffic": ask(form=lambda x: {
        "date_from": str(traffic.NOW[0]), "date_to": str(traffic.NOW[1]),
        "files": (io.BytesIO(traffic._csv(traffic.TRAFFIC, [traffic._row(900, 60)])), "r.csv")}),
    "DELETE /api/acquisition/traffic": ask(query=lambda x: {
        "kind": "traffic", "from": str(traffic.NOW[0]), "to": str(traffic.NOW[1])}),
    "GET /api/acquisition/creators": ask(),
    "POST /api/acquisition/creators": ask(form=lambda x: {"files": (
        io.BytesIO(creators._csv(creators._orders(x.word, 2))), "o.csv")}),
    "DELETE /api/acquisition/creators": ask(),
    "GET /api/acquisition/creators/export": ask(),
    "GET /api/acquisition/outreach": ask(), "GET /api/acquisition/outreach/state": ask(),
    "POST /api/acquisition/outreach": ask(body=same({
        "creators": "neu", "product": ITEM, "commission_pct": "10", "sample": False})),
    "POST /api/acquisition/outreach/facts": ask(body=same({"product": ITEM, "facts": "neu"})),
    "POST /api/acquisition/outreach/quota": ask(body=same({"quota": "20"})),
    "GET /api/acquisition/listing": ask(query=same({"product": ASIN})),
    "GET /api/acquisition/listing/state": ask(query=same({"product": ASIN})),
    "POST /api/acquisition/listing/<product_id>": ask(product_id=same(ASIN), form=lambda x: dict(listing.CURRENT)),
    "DELETE /api/acquisition/listing/<product_id>": ask(product_id=same(ASIN)),
    "POST /api/acquisition/listing/<product_id>/draft": ask(product_id=same(ASIN)),
    "POST /api/acquisition/listing/<product_id>/facts": ask(product_id=same(ASIN)),
    # There is no draft yet: a model has to write one first.
    "POST /api/acquisition/listing/<product_id>/text": ask(
        product_id=same(ASIN), body=same({"title": "neu", "highlights": "", "bullets": "neu"}), status=409),
    "POST /api/acquisition/listing/<product_id>/live": ask(product_id=same(ASIN), status=409),
    "GET /api/acquisition/pictures": ask(query=same({"platform": "amazon"})),
    "GET /api/acquisition/pictures/product": ask(query=same({"platform": "amazon", "product_id": ASIN})),
    "GET /api/acquisition/pictures/picture": ask(query=same({
        "platform": "amazon", "product_id": ASIN, "store": "amazon", "at": 0})),
    "GET /api/acquisition/pictures/package": ask(query=same({
        "platform": "amazon", "product_id": ASIN, "store": "amazon"})),
    f"DELETE {PICTURES}": ask(**ON_ASIN),
    f"POST {PICTURES}/photos": ask(**ON_ASIN, form=lambda x: {"photo": _photo("side.jpg", 300)}),
    f"POST {PICTURES}/details": ask(**ON_ASIN, body=same({"unit": "in", "height": "8", "width": "4"})),
    "GET /api/studio": ask(),
    "POST /api/studio/products": ask(body=same({"platform": "amazon", "name": "neu"})),
    "GET /api/studio/videos": ask(query=same({"platform": "amazon"})),
    "GET /api/studio/videos/product": ask(query=same({"platform": "amazon", "product_id": ASIN})),
    # No video has been made.
    "GET /api/studio/videos/file": ask(status=404, query=same({
        "platform": "amazon", "product_id": ASIN, "store": "shopify"})),
    f"DELETE {VIDEOS}": ask(**ON_ASIN),
    f"POST {VIDEOS}/clips": ask(**ON_ASIN, form=lambda x: {"clip": _clip("b.mov")}),
    f"POST {VIDEOS}/make": ask(**ON_ASIN, body=same({"store": "shopify"})),
    "GET /api/acquisition/discover": ask(),
    "POST /api/acquisition/discover": ask(body=same({**discover.FORM, "name": "neu"})),
    f"GET {IDEAS}": ask(),
    f"POST {IDEAS}": ask(form=lambda x: {"category": ideas.PETS, "text": "dog bed +90%"}),
    f"POST {IDEAS}/settings": ask(body=same({"lead_weeks": "8", "branded": "yes"})),
    "GET /api/today": ask(), "GET /api/today/digest": ask(), "GET /api/today/pickup": ask(),
    "POST /api/today/digest": ask(body=same({"enabled": True, "time": "08:30", "channels": ["email"]})),
    "POST /api/today/pickup": ask(body=same({"enabled": True})),
    "POST /api/today/pickup/check": ask(),
    "GET /api/chat": ask(),
    "DELETE /api/chat/start": ask(),
    "GET /api/company-brain/summary": ask(),
    "GET /api/company-brain/profile": ask(),
    "POST /api/company-brain/profile": ask(body=same({"company_name": "neu"})),
    "GET /api/company-brain/branding": ask(),
    "POST /api/company-brain/branding": ask(form=lambda x: {"brand_color": "#112233"}),
    "GET /api/company-brain/logo": ask(),
    "GET /api/company-brain/glossary": ask(),
    "POST /api/company-brain/glossary": ask(body=same({"term": "neu", "definition": "neu"})),
    "GET /api/company-brain/preferences": ask(),
    "POST /api/company-brain/preferences": ask(body=same({"instruction": "neu"})),
    "GET /api/company-brain/experience": ask(),
    "POST /api/company-brain/import/estimate": ask(form=lambda x: {"files": _csv(["日期"], ["2026-06-01"])}),
    "POST /api/company-brain/import": ask(form=lambda x: {"files": _csv(["日期"], ["2026-06-01"])}),
    "POST /api/glossary/confirm": ask(body=lambda x: {"answers": {x.word: "neu"}}),
    "GET /api/cross-border/settings": ask(),
    "POST /api/cross-border/settings": ask(body=same({"mode": "9810"})),
    "GET /api/crossborder/<kind>/config": ask(kind=same("threeflow")),
    "GET /api/crossborder/<kind>/reports": ask(kind=same("threeflow")),
    "POST /api/crossborder/<kind>/run": ask(kind=same("threeflow"), form=lambda x: _papers("neu")),
    "POST /api/crossborder/<kind>/schedule": ask(kind=same("threeflow"), form=lambda x: {
        **_papers("neu"), "name": "neu", "cron": "0 9 * * mon", "channels": "email"}),
    "GET /api/scheduled-jobs": ask(),
    "POST /api/delivery/test": ask(body=same({"channel": "wechat"})),
    "GET /api/uploads/latest": ask(),
    "POST /api/uploads": ask(body=lambda x: {"remove": [f"{x.word}.csv"]}),
    "GET /api/reports": ask(), "GET /api/workflows": ask(),
    "POST /api/run": ask(form=lambda x: {"goal": "neu", "files": _csv(["日期"], ["2026-06-01"])}),
    "GET /api/recon/platforms": ask(), "GET /api/recon/reports": ask(),
    "POST /api/recon/run": ask(form=lambda x: _finance("neu")["recon"][1]()),
    "GET /api/ar/packs": ask(), "GET /api/ar/reports": ask(),
    "POST /api/ar/run": ask(form=lambda x: _finance("neu")["ar"][1]()),
    "GET /api/cash/settings": ask(), "GET /api/cash/reports": ask(),
    "POST /api/cash/settings": ask(body=same({"assumptions": {"buffer_cny": 1}})),
    "POST /api/cash/run": ask(body=same({})),
    "POST /api/cash/solve": ask(body=same({})), "POST /api/cash/scenario": ask(body=same({})),
    "GET /api/market-intel/watchlist": ask(), "GET /api/market-intel/delivery": ask(),
    "GET /api/market-intel/reports": ask(),
    "POST /api/market-intel/watchlist": ask(body=same({"platforms": ["amazon"], "category": "neu"})),
    "POST /api/market-intel/delivery": ask(body=same({"channels": ["email"], "paused": True})),
    "POST /api/market-intel/run": ask(),
    "GET /api/model-keys": ask(),
    "POST /api/model-keys/<provider>": ask(provider=same("qwen"), body=same({
        "region": "cn", "api_key": "sk-made-up-and-new-000000000001"})),
    "POST /api/model-keys/<provider>/check": ask(provider=same("qwen")),
    "DELETE /api/model-keys/<provider>": ask(provider=same("qwen")),
    "GET /api/usage": ask(), "DELETE /api/usage": ask(),
    # Nobody is asked to accept terms on one's own computer.
    "GET /api/terms": ask(), "POST /api/terms": ask(body=same({"version": "2026-01-01"}), status=409),
    "GET /api/storage": ask(), "POST /api/storage/tidy": ask(), "GET /api/work": ask(),
    "POST /api/usage": ask(body=same({"recording": False, "place": "settings"})),
    "POST /api/usage/page": ask(body=same({"path": "/chat"})),
    "GET /api/messages": ask(), "POST /api/messages": ask(body=same({"text": "neu"})),
    "POST /api/messages/read": ask(),
    "GET /api/onboarding/state": ask(), "POST /api/onboarding/start": ask(),
    "POST /api/onboarding/skip": ask(body=same({"step": 1})),
    "POST /api/onboarding/company": ask(body=same({"company_name": "neu"})),
    "POST /api/onboarding/upload": ask(form=lambda x: {"file": _csv(["日期"], ["2026-06-01"])}),
    "POST /api/onboarding/demo-data": ask(),
    "POST /api/onboarding/kpi-confirm": ask(body=same({"kpi_mappings": []})),
    "POST /api/onboarding/generate": ask(),
    "POST /api/onboarding/schedule": ask(body=same({"channels": ["email"]})),
    "GET /api/changelog/state": ask(),
    "POST /api/logout": ask(), "POST /api/logout-all": ask(),
}
OWN_FUSION = {
    "GET /api/fusion/models": ask(), "GET /api/fusion/personas": ask(),
    "GET /api/fusion/conversations": ask(),
    "POST /api/fusion/conversations": ask(body=same({"title": "neu"})),
}

# 4. For the owner of the site alone.
OWNERS = {
    "POST /api/market-intel/collect": ask(),        # searches on the key of the site
    "GET /api/owner/accounts": ask(), "GET /api/owner/problems": ask(), "GET /api/owner/messages": ask(),
    "GET /api/owner/usage": ask(query=lambda x: {"account": x.company}),
    "GET /api/owner/usage/csv": ask(query=same({"table": "accounts"})),
    "GET /api/owner/history": ask(query=lambda x: {"account": x.account}),
    "POST /api/owner/invitations": ask(body=same({"email": "new@example.com"})),
    "DELETE /api/owner/invitations/<int:link_id>": ask(link_id=lambda x: x.invited),
    "POST /api/owner/mail/test": ask(status=409),                                       # no mail server
    "POST /api/owner/accounts/<account_id>/reset-link": ask(account_id=lambda x: x.account),
    "POST /api/owner/accounts/<account_id>/blocked": ask(account_id=lambda x: x.account,
        body=same({"blocked": True})),
    "GET /api/owner/storage": ask(), "GET /api/owner/terms": ask(),
    # On one's own computer there is no limit that could be changed.
    "POST /api/owner/accounts/<account_id>/storage": ask(account_id=lambda x: x.account,
        body=same({"gb": 3}), status=409),
    "POST /api/owner/messages/read": ask(body=lambda x: {"account": x.account}),
    # The pretend model does not translate, so the owner is asked to try again.
    "POST /api/owner/messages/translate": ask(body=lambda x: {"id": x.message}, status=502),
    "POST /api/owner/answers/translate": ask(status=502, body=lambda x: {
        "account": x.account, "text": "Try again."}),
    "POST /api/owner/answers": ask(body=lambda x: {"account": x.account, "text": "再试一次。"}),
}

# 5. For everybody, also without an account: nothing in them is somebody's. Links and codes that open
#    an account are tried in test_access.py and test_account_mail.py.
OPEN = {
    "POST /api/signup", "POST /api/login", "POST /api/invite", "POST /api/link", "POST /api/reset-link",
    "POST /api/forgot", "POST /api/send-code", "POST /api/reset-password", "GET /healthz", "GET /",
    "GET /login", "GET /help", "GET /help/<slug>", "GET /help/terms", "GET /help/terms/en", "GET /changelog", "GET /<path:filename>",
}
# These answer a visitor too: with a list that is the same for everybody, or that nobody is here.
SAYS_LITTLE = {
    "GET /api/me", "GET /api/meta", "GET /api/agents", "GET /api/industries", "GET /api/changelog/state",
    "GET /api/fusion/personas", "POST /api/logout", "POST /api/logout-all",
}


def _ways(*tables):
    """Every request of these lists, once for each way it can be asked."""
    for table in tables:
        for request, ways in table.items():
            for how in ways if isinstance(ways, tuple) else (ways,):
                yield request, how


def _trend():
    values = trends._file_values(trends._latent(1, 4, growth=0.3))[0]
    return [(io.BytesIO(trends._csv({"portable blender": values})), "portable.csv")]


def _action(x):
    from agent_team import operator_today
    page = operator_today.build(x.company)
    found = [i for part in page.values() if isinstance(part, list) for i in part
             if isinstance(i, dict) and i.get("id") == x.item]
    return found[0]["actions"][0]["key"]


# ---------------------------------------------------------------------------
# Asking, and looking at what is left
# ---------------------------------------------------------------------------
def _send(client, request, how, x, asks=None):
    """Send one request about the things of the shop `x`, for the shop that `asks`."""
    method, rule = request.split(" ", 1)
    x.asks = asks or x
    url = re.sub(r"<(?:\w+:)?(\w+)>", lambda found: str(how.where[found[1]](x)), rule)
    options = {}
    if how.query:
        options["query_string"] = how.query(x)
    if how.form:
        options.update(data=how.form(x), content_type="multipart/form-data")
    elif method != "GET":
        options["json"] = how.body(x) if how.body else {}
    before = set(threading.enumerate())
    answer = client.open(url, method=method, **options)
    raw = answer.get_data()
    answer.close()                      # as a server does: some work starts only then
    _wait_for_threads(before)
    return answer, raw


def _wait_for_threads(before):
    """Until all work in the background is done, also that of threads which another one started.
    Python lists a thread from the moment it is being started until its work is over, so one look
    that finds none is enough. `join` would refuse a thread that is only just being started."""
    end = time.monotonic() + 60
    while left := [t for t in threading.enumerate()
                   if t not in before and t.daemon and "Scheduler" not in t.name]:
        assert time.monotonic() < end, left
        time.sleep(0.005)


def _words(answer, raw):
    """The answer as text, also when it is a packed file."""
    if raw[:2] == b"PK":
        packed = zipfile.ZipFile(io.BytesIO(raw))
        return "".join(name + packed.read(name).decode("utf-8", "ignore") for name in packed.namelist())
    return raw.decode("utf-8", "ignore") + str(answer.headers)


def _digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _belongings(x):
    """Every row and every file of a shop."""
    account = {"id": x.account, "phone": None}
    with db.session_scope() as s:
        out = {table.name: sorted(repr(tuple(row)) for row in s.execute(select(table).where(mine)))
               for table, mine in account_data._tables(account, x.company)}
    paths = [p for _n, p in account_data._places(x.account, x.company)]
    for path in [*paths, *model_keys.files(x.company), file_pickup.folder(x.company)]:
        for inside, full in account_data._files(path):
            out[path + inside] = _digest(full)
    return out


def _fails(answer, how):
    return answer.status_code != how.status if how.status else answer.status_code >= 400


def _different(before, after):
    return sorted(name for name in {*before, *after} if before.get(name) != after.get(name))


def _everything(world):
    """Every row of the database and every file, whosever it is."""
    with db.session_scope() as s:
        out = {t.name: [repr(tuple(row)) for row in s.execute(select(t))]
               for t in db.Base.metadata.sorted_tables}
    for folder, _dirs, names in os.walk(world.home):
        for name in names:
            if not name.startswith("brain.db"):
                out[os.path.join(folder, name)] = _digest(os.path.join(folder, name))
    return out


def _cookie(client):
    with client.session_transaction() as session:
        return dict(session)


def _keep(world):
    db.engine.dispose()
    shutil.copytree(world.home, world.backup)


def _back(world):
    """Everything as it was at the start."""
    db.engine.dispose()
    shutil.rmtree(world.home)
    shutil.copytree(world.backup, world.home)
    for email, client in world.clients.items():
        with client.session_transaction() as session:
            session.clear()
            session.update(world.cookies[email])
    world.wire.calls.clear()
    world.post.sent.clear()


def _everybody_may_use_fusion(world, request):
    world.patch.setenv("SELLERS_PAY_FOR_AI", "0" if "/api/fusion" in request else "1")


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------
def _requests():
    for rule in app.app.url_map.iter_rules():
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            if rule.endpoint != "spa_page":         # the empty page: its data comes from /api
                yield f"{method} {rule.rule}"


def test_every_request_is_in_one_list():
    known, pages = [*THEIRS, *FUSION, *OWN, *OWN_FUSION, *OWNERS, *OPEN], {
        "GET /agents", "GET /fusion", "GET /company-brain"}
    new = sorted(set(_requests()) - set(known) - pages)
    assert not new, (
        "These requests are new. Say in tests/test_two_sellers.py what they name: THEIRS when it is "
        "one thing of one seller (a number in the address, the body or the query), OWN when "
        "everybody gets only the own, OWNERS when it is for the owner of the site: " + ", ".join(new))
    assert not (gone := sorted(set(known) - set(_requests()))), f"no longer in the app: {gone}"
    assert len(known) == len(set(known)), "a request stands in two lists"


def _tried_by_a_stranger(world, request, how, who, client):
    """What is wrong after somebody else sent a request about the things of the first seller."""
    first, me, wrong = world.shops[FIRST], world.shops[SECOND], []
    before = _belongings(first)
    answer, raw = _send(client, request, how, first, me)
    if answer.status_code >= 500 and answer.status_code != 503:
        wrong.append(f"answers {answer.status_code}: {raw[:200]!r}")
    if request in THEIRS or request in FUSION:
        if answer.status_code < 400 and not how.quiet:
            wrong.append(f"is not refused ({answer.status_code})")
    if first.word in _words(answer, raw):
        wrong.append("shows something of the first seller")
    if changed := _different(before, _belongings(first)):
        wrong.append(f"changes something of the first seller: {changed}")
    if KEY[FIRST] in world.wire.keys():
        wrong.append("is paid with the key of the first seller")
    if {FIRST, HOOK.format(first.word)} & set(world.post.sent):
        wrong.append("writes to the first seller")
    return [f"{request} by {who} {what}" for what in wrong], answer


@pytest.mark.parametrize("who", ["another seller", "the owner"])
def test_what_belongs_to_a_seller_stays_with_them(world, who):
    client, wrong = world.clients[SECOND if who == "another seller" else OWNER], []
    for request, how in _ways(THEIRS, FUSION, OWN, OWN_FUSION):
        _back(world)
        _everybody_may_use_fusion(world, request)
        found, answer = _tried_by_a_stranger(world, request, how, who, client)
        wrong += found
        # What names nothing of the first seller has to work for the other one: with a mistake in
        # it, the request would prove nothing.
        if request in OWN and client is world.clients[SECOND]:
            if _fails(answer, how):
                wrong.append(f"{request} does not work for a seller: {answer.status_code} "
                             f"{answer.get_data()[:200]!r}")
    assert not wrong, "\n".join(wrong)


def test_the_same_requests_work_for_the_seller_they_belong_to(world):
    """So that a refusal above means "not yours", and never "there is a mistake in it"."""
    client, first, wrong = world.clients[FIRST], world.shops[FIRST], []
    for request, how in _ways(THEIRS, FUSION):
        _back(world)
        _everybody_may_use_fusion(world, request)
        before = _belongings(first)
        answer, raw = _send(client, request, how, first)
        if answer.status_code >= 400:
            wrong.append(f"{request}: {answer.status_code} {raw[:200].decode('utf-8', 'ignore')}")
        elif request.startswith("GET "):
            if how.quiet and first.word not in _words(answer, raw):
                wrong.append(f"{request}: finds nothing of the seller's own")
        elif not set(_different(before, _belongings(first))) - DIARY:
            wrong.append(f"{request}: changes nothing")
    assert not wrong, "\n".join(wrong)


def test_the_owners_page_is_for_the_owner(world, monkeypatch):
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "1")           # as on a server
    first, wrong = world.shops[FIRST], []
    for request, how in _ways(OWNERS):
        _back(world)
        found, answer = _tried_by_a_stranger(world, request, how, "another seller", world.clients[SECOND])
        wrong += found
        if answer.status_code != 403:
            wrong.append(f"{request} answers a seller with {answer.status_code}")
        answer, raw = _send(world.clients[OWNER], request, how, first)
        if _fails(answer, how):
            wrong.append(f"{request} does not work for the owner: {answer.status_code} {raw[:200]!r}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("who", ["a visitor", "a blocked seller"])
def test_without_an_account_nothing_can_be_read_or_changed(world, who):
    _back(world)
    client, first, wrong = world.visitor, world.shops[FIRST], []
    before = _everything(world)
    for request, how in _ways(THEIRS, FUSION, OWN, OWN_FUSION, OWNERS):
        if who == "a blocked seller":
            client = world.clients[BLOCKED]
            with client.session_transaction() as session:
                session.update(world.cookies[BLOCKED])
        _everybody_may_use_fusion(world, request)
        answer, raw = _send(client, request, how, first)
        if answer.status_code != 401 and request not in SAYS_LITTLE:
            wrong.append(f"{request} by {who}: {answer.status_code}")
        if first.word in _words(answer, raw):
            wrong.append(f"{request} shows {who} something of a seller")
    if changed := _different(before, _everything(world)):
        wrong.append(f"{who} changed {changed}")
    assert not world.wire.calls and not world.post.sent
    assert not wrong, "\n".join(wrong)
