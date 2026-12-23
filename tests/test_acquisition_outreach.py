"""
test_acquisition_outreach.py — AI 获客 step 6: 邀请与样品跟进.

  - The design doc's days: one reminder after 3, closed 3 later; a sample's check-in after 14
    and 样品落空 after 30.
  - An order from a new post shows that something was posted; an old video does not.
  - The weekly invitation quota: Sunday's refresh, one creator once, no quota for creators who
    answered or already sold something.
  - A stand-in model invents a claim, a number and a quote: the checks catch all three. The
    commission can never be more than the product's limit.
  - One run per message, interrupted runs, no model key, encryption, one company's data.

Network-free: the model is always a stand-in. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition_outreach.py -v
"""
import csv
import io
import itertools
import json
import os
import sys
from datetime import date, datetime, timedelta

import pytest
from cryptography.fernet import Fernet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, acq_listing, acq_outreach, acq_writer, db,  # noqa: E402
                        operator_items)
from agent_team import acq_outreach_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import AcqCreator, AcqDraft, Run  # noqa: E402

PACK, WORDS = acq_outreach.pack(), acq_listing.pack()
RULES = PACK["rules"]
TODAY = operator_items.business_today()
ITEM = "1729384756012345678"
# The design doc's example: $25 price, $14 of other costs, $5 to keep, so at most 24%.
PRODUCT = {"platform": "tiktok", "product_id": ITEM, "name": "瑜伽垫", "currency": "USD",
           "price": "25", "product_cost": "6", "shipping_cost": "4.25", "fee_pct": "15",
           "keep_profit": "5", "stock": "50"}
FACTS = ["6 mm thick TPE yoga mat, 72 x 24 inches", "不含乳胶", "20% recycled TPE",
         "Comes with 1 carry strap"]
GOOD = ("Hi @yogajane! We make a 6 mm TPE yoga mat, 72 x 24 inches and latex-free, with a carry "
        "strap. You'd earn 15% commission on each order, and we'd love to send you a free sample. "
        "If you're interested, just reply here!")
URL = "/api/acquisition/outreach"
_ids = itertools.count(576461413038000001)


# ---------------------------------------------------------------------------
# Who to write to: the design doc's days
# ---------------------------------------------------------------------------
def _who(state, **change):
    return {"state": state, "last_contact_on": None, "reminders": 0, "delivered_on": None,
            "posted_on": None, "unanswered": 1, **change}


@pytest.mark.parametrize("reminders,days,stage,step,due", [
    (0, 0, "contacted", None, 3), (0, 2, "contacted", None, 3),
    (0, 3, "contacted", "reminder", None), (0, 40, "contacted", "reminder", None),
    (1, 2, "contacted", None, 3), (1, 3, "no_reply", None, None)])
def test_no_reply(reminders, days, stage, step, due):
    sent = TODAY - timedelta(days=days)
    found = engine.follow(_who("contacted", last_contact_on=sent, reminders=reminders),
                          TODAY, RULES)
    assert found == {"stage": stage, "step": step, "due": due and sent + timedelta(days=due)}


@pytest.mark.parametrize("asked,days,stage,step,due", [
    (0, 13, "sampled", None, 14), (0, 14, "sampled", "checkin", None),
    (0, 29, "sampled", "checkin", None), (1, 20, "sampled", None, 30),
    (0, 30, "lost", None, None), (1, 30, "lost", None, None)])
def test_a_sample_without_a_video(asked, days, stage, step, due):
    came = TODAY - timedelta(days=days)
    found = engine.follow(_who("sampled", delivered_on=came, reminders=asked), TODAY, RULES)
    assert found == {"stage": stage, "step": step, "due": due and came + timedelta(days=due)}


def test_five_messages_without_a_reply_are_the_most():
    who = _who("contacted", last_contact_on=TODAY - timedelta(days=3), unanswered=5)
    assert engine.follow(who, TODAY, RULES)["stage"] == "no_reply"


@pytest.mark.parametrize("state", ["contacted", "replied", "sampled"])
def test_a_new_post_ends_the_follow_up(state):
    who = _who(state, last_contact_on=TODAY - timedelta(days=9), posted_on=TODAY,
               delivered_on=TODAY - timedelta(days=40))
    assert engine.follow(who, TODAY, RULES) == {"stage": "selling", "step": None, "due": None}


def _sold(ago, content="v2", product=ITEM, kind="Video"):
    return {"product_id": product, "content_id": content, "content_type": kind,
            "first": TODAY - timedelta(days=ago)}


@pytest.mark.parametrize("orders,ago", [
    ([_sold(5)], 5), ([_sold(5), _sold(3, "v3")], 5), ([_sold(30, "v1"), _sold(4)], 4),
    ([_sold(5, kind="LIVE")], 5),
    ([_sold(30)], None),                                        # posted before the sample
    ([_sold(10)], None),                                        # the day it arrived
    ([_sold(5, product="other")], None),
    ([_sold(5), _sold(30, product="other")], None),             # an old video, a new product
    ([_sold(5, kind="Showcase")], None), ([_sold(5, kind="橱窗")], None),
    ([_sold(5, None)], 5), ([_sold(5, None, kind=None)], 5), ([], None)])
def test_which_orders_show_a_new_post(orders, ago):
    found = engine.first_post(orders, ITEM, TODAY - timedelta(days=10), PACK["not_posts"])
    assert found == (None if ago is None else TODAY - timedelta(days=ago))


# ---------------------------------------------------------------------------
# The quota
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("now,start", [
    ("2026-12-20T19:59", "2026-12-13T20:00"),           # Sunday, just before the refresh
    ("2026-12-20T20:00", "2026-12-20T20:00"), ("2026-12-21T03:00", "2026-12-20T20:00"),
    ("2026-12-26T23:59", "2026-12-20T20:00"), ("2027-01-01T00:00", "2026-12-27T20:00")])
def test_the_week_starts_on_sunday(now, start):
    assert engine.week_start(datetime.fromisoformat(now), RULES) == datetime.fromisoformat(start)


def test_the_quota_counts_creators_not_messages():
    now = datetime(2026, 12, 23, 12)
    sent = [("a", now - timedelta(days=2)), ("a", now), ("b", now - timedelta(hours=3)),
            ("c", now - timedelta(days=5))]                      # c: last week
    found = engine.quota(sent, now, 10, RULES)
    assert (found["week"], found["day"], found["left"]) == (2, 2, 8)
    assert found["resets"] == datetime(2026, 12, 27, 20)
    assert engine.quota(sent, now, None, RULES)["left"] == 198   # only TikTok's daily 200
    assert engine.quota(sent, now, 1, RULES)["left"] == 0
    many = [(n, now) for n in range(200)]
    assert engine.quota(many, now, 1000, RULES)["left"] == 0


# ---------------------------------------------------------------------------
# What a message may say
# ---------------------------------------------------------------------------
OFFER = {"commission_pct": "15", "sample": True}


def _check(text, kind="invite", offer=OFFER, facts=FACTS, note="", handle="yogajane",
           language="en", level="must"):
    found = engine.check(text, kind, offer, {"facts": facts, "note": note, "language": language},
                         handle, PACK, WORDS)
    return [p["text"] for p in found if level in (p["level"], "all")]


def test_a_true_message_passes():
    assert _check(GOOD, level="all") == []


@pytest.mark.parametrize("bad,problem", [
    ("It's waterproof.", "「waterproof」不在商品事实里"),                      # a claim
    ("It's SGS-certified.", "「sgs certified」不在商品事实里"),
    ("It's 8 mm thick.", "数字 8 mm 不在商品事实里"),                          # a number
    ("Our last creator made 500 sales.", "数字 500 不在商品事实里"),
    ('Buyers say "the best mat I ever had".', "引用的话不在商品事实里"),        # a quote
    ("Buyers say “it changed my life”.", "引用的话不在商品事实里"),
    ("Customers love it.", "「customers love」"), ("Thousands sold.", "「thousands」"),
    ("Your commission is 20%.", "佣金写成了 20%，你设的是 15%"),
    ("You'd earn 25% on every sale.", "佣金写成了 25%，你设的是 15%"),
    ("You get 15% now and 18% commission later.", "佣金写成了 18%"),
    ("We also pay a flat fee.", "你没有答应过这笔钱"), ("There is a $50 bonus.", "「bonus」"),
    ("Guaranteed income!", "不能保证收入或销量"), ("It will go viral.", "不能保证收入或销量"),
    ("Please leave a positive review.", "不能要求对方说好话"),
    ("Text us on WhatsApp.", "联系方式：「whatsapp」"), ("Mail me: a@b.co", "联系方式"),
    ("See www.zenflex.com", "联系方式"), ("Call +1 (555) 123-4567.", "联系方式"),
    ("Best, [Your Name]", "还有没填的地方：[Your Name]"), ("Hi {name}", "还有没填的地方"),
    ("x" * 300, "超过 500 个")])
def test_the_checks_catch_what_was_made_up(bad, problem):
    found = _check(f"{GOOD} {bad}")
    assert any(problem in p for p in found), found


@pytest.mark.parametrize("text", [
    "It uses 20% recycled TPE, and you'd earn 15% commission.",
    "You'd earn 15% on every order.", "You'd earn 15 percent commission.",
    "We can send you one free sample.", "The sample is free of charge.",
    "We'd ship the sample completely free.", "Feel free to ask anything!",
    "It's not waterproof, so keep it dry.", "It's 72\" x 24\" in size.",
    "Our mat is made for home practice.", "Our friendly team is here to help.",
    "Reply here and we'll send your free yoga mat sample."])
def test_plain_true_sentences_pass(text):
    assert _check(f"Hi @yogajane! {text}") == []


def test_the_sample_offer_has_to_match():
    without = {"commission_pct": "15", "sample": False}
    assert _check(GOOD, offer=without) == ["你没有选「送免费样品」，不能写样品"]
    short = "Hi! You'd earn 15% commission."
    assert _check(short, offer=without, level="all") == []
    assert _check(short, level="all") == ["没有写可以送样品"]
    assert _check("Hi! We can send a sample.", level="all") == ["没有写佣金 15%"]


def test_a_rate_with_decimals_and_the_creators_name():
    offer = {"commission_pct": "12.5", "sample": False}
    assert _check("You'd earn 12.5% commission.", offer=offer, level="all") == []
    assert _check("You'd earn 12% commission.", offer=offer) == ["佣金写成了 12%，你设的是 12.5%"]
    assert _check("Hi @mia2024, you'd earn 15% commission. Bye mia2024!", handle="mia2024") == []
    assert _check("Hi mia, we sold 2025 mats.", handle="mia") == ["数字 2025 不在商品事实里"]


def test_a_note_supports_numbers_but_no_claims():
    text = "We loved your 10 minute stretch. You'd earn 15% commission. It's waterproof."
    assert _check(text) == ["数字 10 不在商品事实里", "「waterproof」不在商品事实里"]
    assert _check(text, note="10 minute stretch 视频，waterproof") == ["「waterproof」不在商品事实里"]


def test_a_checkin_promises_nothing_new():
    ok = "Hi @yogajane! Did the sample arrive? Tell us if you need anything for your video."
    assert _check(ok, "checkin", None, level="all") == []
    assert _check(ok + " You'd earn 30% commission.", "checkin", None) == [
        "你没有在这里设佣金，不能写", "数字 30 % 不在商品事实里"]


def test_other_languages_say_what_was_not_checked():
    text = "¡Hola @yogajane! Ganarías una comisión del 20% y te enviamos una muestra."
    assert _check(text, language="es") == ["佣金写成了 20%，你设的是 15%"]
    assert any("请自己核对" in p for p in _check(text, language="es", level="hint"))


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")
    client = _client("a@example.com")
    _product(client)
    return client


def _client(email):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": "a", "email": email, "password": "password1"})
    assert r.status_code == 200, r.get_json()
    return client


def _product(client, status=200, **change):
    r = client.post("/api/acquisition/products", json={**PRODUCT, **change})
    assert r.status_code == status, r.get_json()


class Model:
    """Stands in for ModelRouter: gives the prepared answers in turn."""

    def __init__(self, *answers):
        self.answers, self.asked, self.listener = list(answers), [], None

    def complete(self, system, content, model, effort, max_tokens):
        self.asked.append((system, content))
        self.listener(model, 1000, 500)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer, ensure_ascii=False) if isinstance(answer, dict) else answer


@pytest.fixture
def use(monkeypatch):
    """use(answer, ...): the model that answers from now on. The draft is written before the
    click returns, so that a test never waits."""
    class Now:
        def __init__(self, target, kwargs, daemon):
            self.start = lambda: target(**kwargs)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(app.threading, "Thread", Now)

    def use(*answers):
        fake = Model(*({"message": a, "chinese": "中文"} if isinstance(a, str)
                       else a for a in answers))

        def router(listener):
            fake.listener = listener
            return fake

        monkeypatch.setattr(acq_writer, "router", router)
        return fake

    return use


def _call(client, path="", body=None, status=200, method="post"):
    r = getattr(client, method)(f"{URL}{path}", **({} if method == "get" else {"json": body or {}}))
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _page(client):
    return _call(client, method="get")


def _add(client, creators="yogajane", status=200, **change):
    return _call(client, body={"creators": creators, "product": ITEM, "commission_pct": "15",
                               "sample": True, **change}, status=status)


def _facts(client, facts=FACTS, **change):
    return _call(client, "/facts", {"product": ITEM, "facts": "\r\n".join(facts), **change})


def _id(client, creator="yogajane"):
    page = _page(client)
    return next(c["id"] for c in page["today"] + page["waiting"] + page["over"]
                if c["creator"] == creator)


def _find(page, creator="yogajane"):
    """(the list a creator is in, the creator)."""
    return next((part, c) for part in ("today", "waiting", "over") for c in page[part]
                if c["creator"] == creator)


def _sent(client, creator="yogajane", status=200, method="post"):
    return _call(client, f"/{_id(client, creator)}/sent", status=status, method=method)


def _move(client, to, creator="yogajane", status=200, **more):
    return _call(client, f"/{_id(client, creator)}", {"to": to, **more}, status=status)


def _write(client, creator="yogajane", status=202):
    out = _call(client, f"/{_id(client, creator)}/draft", status=status)
    return _find(_page(client), creator)[1]["message"] if status == 202 else out


def _later(days):
    """Everything that happened so far was `days` days earlier."""
    with db.session_scope() as s:
        for c in s.query(AcqCreator):
            for field in ("last_contact_on", "sample_delivered_on"):
                if getattr(c, field):
                    setattr(c, field, getattr(c, field) - timedelta(days=days))
        for d in s.query(AcqDraft).filter(AcqDraft.used_at.isnot(None)):
            d.used_at -= timedelta(days=days)


def _orders(client, *rows):
    """Affiliate orders: (creator, days ago, content ID)."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Order ID", "SKU ID", "Creator Username", "Product ID", "Price", "Quantity",
                     "Refunded Quantity", "Order Settlement Status", "Content Type", "Content ID",
                     "Commission Rate", "Currency", "Time Created"])
    for creator, ago, content in rows:
        writer.writerow([str(next(_ids)), "1729384756099999111", creator, ITEM, "25.00", 1, 0,
                         "Settled", "Video", content, "15%", "USD",
                         f"{(TODAY - timedelta(days=ago)).isoformat()} 10:00:00"])
    r = client.post("/api/acquisition/creators", data={
        "files": [(io.BytesIO(out.getvalue().encode()), "orders.csv")]})
    assert r.status_code == 200, r.get_json()


# ---- the list -----------------------------------------------------------------------
def test_an_empty_page(client):
    page = _page(client)
    assert (page["today"], page["waiting"], page["over"], page["orders_to"]) == ([], [], [], None)
    assert page["products"][0]["limit_pct"] == 24.0 and page["products"][0]["cost"] == "US$14.00"
    assert page["quota"]["limit"] is None and page["quota"]["week"] == 0


def test_names_links_and_notes(client):
    page = _add(client, "@YogaJane 做瑜伽教学\r\n\r\nhttps://www.tiktok.com/@fit.tom?lang=en\n"
                        "mia2024, @zoe\nmia2024 喜欢户外")
    assert page["done"] == {"added": 4, "updated": 0, "skipped": []}
    assert [(c["creator"], c["note"]) for c in page["today"]] == [
        ("yogajane", "做瑜伽教学"), ("fit.tom", ""), ("mia2024", "喜欢户外"), ("zoe", "")]
    first = page["today"][0]
    assert first["step"] == "invite" and first["offer"] == {"commission_pct": "15", "sample": True}
    assert client.get("/api/acquisition").get_json()["creators_due"] == 4


@pytest.mark.parametrize("change,problem", [
    ({"creators": " \n"}, "请填写达人用户名"), ({"creators": "jane,备注"}, "不像达人用户名"),
    ({"creators": "a/b"}, "不像达人用户名"), ({"creators": "a " + "x" * 201}, "备注太长"),
    ({"creators": "\n".join(f"c{n}" for n in range(101))}, "一次最多加 100"),
    ({"product": "nope"}, "请选择商品"), ({"commission_pct": "abc"}, "佣金要填 1 到 80"),
    ({"commission_pct": ""}, "佣金要填"), ({"commission_pct": "0.5"}, "佣金要填"),
    ({"commission_pct": "15.125"}, "最多两位小数"),
    ({"commission_pct": "24.1"}, "佣金 24.1% 超过了「瑜伽垫」的上限 24%")])
def test_what_cannot_be_added(client, change, problem):
    assert problem in _add(client, **{"creators": "jane", **change}, status=400)["error"]
    assert _page(client)["today"] == []


def test_the_limit_itself_can_be_offered(client):
    assert _add(client, commission_pct="24")["today"][0]["offer"]["commission_pct"] == "24"


def test_a_product_without_a_limit_cannot_be_offered(client):
    _product(client, product_id="1729384756012345679", name="缺成本", product_cost="")
    _product(client, product_id="1729384756012345680", name="不赚钱", product_cost="16")
    assert "还没填好成本" in _add(client, product="1729384756012345679", status=400)["error"]
    assert "给不了佣金" in _add(client, product="1729384756012345680", status=400)["error"]


def test_the_sku_that_affords_least_sets_the_limit(client):
    _product(client, sku="BIG", product_cost="8")                 # $4 of $25 is 16%
    assert _page(client)["products"][0]["limit_pct"] == 16.0
    assert "上限 16%" in _add(client, commission_pct="20", status=400)["error"]
    _product(client, sku="NEW", product_cost="")
    assert _page(client)["products"][0]["limit_pct"] is None


def test_adding_again_changes_the_offer_until_the_first_message(client, use):
    use(GOOD)
    _facts(client)
    _add(client, "yogajane 瑜伽")
    _write(client)
    page = _add(client, commission_pct="10", sample=False)
    assert page["done"] == {"added": 0, "updated": 1, "skipped": []}
    found = page["today"][0]
    assert found["note"] == "瑜伽" and found["message"]["text"] == GOOD
    assert [p["text"] for p in found["message"]["problems"]][:2] == [
        "佣金写成了 15%，你设的是 10%", "你没有选「送免费样品」，不能写样品"]
    _product(client, product_id="1729384756012345679", name="绑带")
    page = _add(client, product="1729384756012345679")            # a text about another product
    assert page["today"][0]["message"]["text"] == ""
    _sent(client)
    page = _add(client, "yogajane\nzoe")
    assert page["done"] == {"added": 1, "updated": 0,
                            "skipped": [{"creator": "yogajane", "why": "等回复"}]}


# ---- from invitation to closing -------------------------------------------------------
def test_one_reminder_then_closed(client, use):
    reminder = "Hi @yogajane, just a friendly reminder about our yoga mat. Ask us anything!"
    model = use(GOOD, reminder)
    _facts(client)
    _add(client)
    _write(client)
    part, c = _find(_sent(client))
    assert (part, c["label"]) == ("waiting", "等回复")
    assert c["due"] == (TODAY + timedelta(days=3)).isoformat()
    _sent(client, status=409)
    _later(3)
    part, c = _find(_page(client))
    assert (part, c["step"], c["message"]["text"]) == ("today", "reminder", "")
    assert _write(client)["text"] == reminder
    assert GOOD in json.loads(model.asked[1][1].split("上一条消息：\n")[1])
    part, c = _find(_sent(client))
    assert (part, c["reminded"]) == ("waiting", True)
    _later(3)
    part, c = _find(_page(client))
    assert (part, c["label"], c["step"]) == ("over", "没有回复", None)
    assert client.get("/api/acquisition").get_json()["creators_due"] == 0
    # A late reply still counts.
    part, c = _find(_move(client, "replied"))
    assert (part, c["label"]) == ("waiting", "已回复")


def test_a_message_can_be_sent_without_a_model(client):
    _add(client)
    who = _id(client)
    page = _call(client, f"/{who}/text", {"text": "Hi!\r\nYou'd earn 15% commission."})
    assert page["today"][0]["message"]["text"] == "Hi!\nYou'd earn 15% commission."
    assert page["today"][0]["message"]["edited"] is True
    _sent(client)
    _later(3)
    assert _find(_sent(client))[1]["reminded"] is True             # sent without any text here


def test_taking_back_a_mistake(client, use):
    use(GOOD)
    _facts(client)
    _add(client)
    _write(client)
    _sent(client)
    part, c = _find(_sent(client, method="delete"))
    assert (part, c["step"], c["message"]["text"]) == ("today", "invite", GOOD)
    assert _page(client)["quota"]["week"] == 0
    _sent(client, status=409, method="delete")
    _sent(client)
    _later(3)
    _sent(client)
    part, c = _find(_sent(client, method="delete"))
    assert (part, c["step"]) == ("today", "reminder")
    invited = operator_items._business_date(datetime.utcnow()) - timedelta(days=3)
    assert c["last_contact_on"] == invited.isoformat()
    _move(client, "replied")
    assert _find(_page(client))[1]["can_unsend"] is False
    assert _find(_move(client, "contacted"))[1]["step"] == "reminder"
    _move(client, "contacted", status=409)


def test_what_cannot_be_marked(client):
    _add(client)
    for to, status in (("replied", 409), ("posted", 409), ("contacted", 409), ("lost", 400),
                       (None, 400), (["x"], 400)):
        _move(client, to, status=status)
    _call(client, "/999", {"to": "replied"}, 404)
    _call(client, "/999/sent", status=404)
    _call(client, "/999/draft", status=404)
    assert _find(_move(client, "ended"))[:1] == ("over",)


def test_a_new_round_with_the_same_creator(client):
    _add(client, "yogajane 瑜伽")
    for round_ in range(2):
        _sent(client)
        _later(3)
        _sent(client)
        _later(3)
        assert _find(_page(client))[1]["label"] == "没有回复"
        _add(client, "yogajane")
        assert _find(_page(client))[1]["note"] == "瑜伽"
    _sent(client)                                                  # the fifth message
    _later(3)
    assert _find(_page(client))[1]["label"] == "没有回复"            # so no reminder
    assert "TikTok 不让再发" in _add(client)["done"]["skipped"][0]["why"]


# ---- samples ----------------------------------------------------------------------------
def _arrived(client, ago=0, samples="1", status=200, creator="yogajane"):
    return _move(client, "sampled", creator, status, samples=samples,
                 delivered_on=(TODAY - timedelta(days=ago)).isoformat())


def test_a_sample_that_never_became_a_video(client, use):
    use("Hi @yogajane! Did the sample arrive? Tell us if you need anything.")
    _facts(client)
    _add(client)
    _sent(client)
    _move(client, "replied")
    part, c = _find(_arrived(client))
    assert (part, c["label"], c["samples"]) == ("waiting", "等视频", 1)
    # Its cost is in 达人利润榜 from the first day, and is not added again later.
    creators = client.get("/api/acquisition/creators").get_json()
    assert (creators["few"][0]["creator"], creators["few"][0]["profit"]) == ("yogajane", -14.0)
    _later(14)
    part, c = _find(_page(client))
    assert (part, c["step"], c["step_label"]) == ("today", "checkin", "问问样品")
    assert _write(client)["problems"] == []
    part, c = _find(_sent(client))
    assert (part, c["due"]) == ("waiting", (TODAY + timedelta(days=16)).isoformat())
    _later(16)
    part, c = _find(_page(client))
    assert (part, c["label"], c["sample_cost"]) == ("over", "样品落空", "US$14.00")
    creators = client.get("/api/acquisition/creators").get_json()
    assert creators["few"][0]["profit"] == -14.0
    assert _find(_move(client, "posted"))[1]["label"] == "已发视频"


def test_an_order_from_a_new_video_shows_it(client):
    _add(client, "yogajane\nzoe")
    for creator in ("yogajane", "zoe"):
        _sent(client, creator)
        _move(client, "replied", creator)
        _arrived(client, 20, creator=creator)
    _orders(client, ("yogajane", 30, "7300000000000000001"), ("yogajane", 2, "7300000000000000001"),
            ("zoe", 5, "7300000000000000002"))
    page = _page(client)
    assert page["orders_to"] == (TODAY - timedelta(days=2)).isoformat()
    assert _find(page)[1]["step"] == "checkin"                      # her old video still sells
    part, c = _find(page, "zoe")
    assert (part, c["label"], c["posted_on"]) == (
        "over", "已经带货", (TODAY - timedelta(days=5)).isoformat())


def test_a_sample_entered_on_the_creators_table(client):
    row = client.get("/api/acquisition").get_json()["products"][0]["id"]

    def save(status=200, **body):
        r = client.post("/api/acquisition/creators/samples", json={
            "creator": "@Zoe", "product": row, "samples": "2", **body})
        assert r.status_code == status, r.get_json()
        return r.get_json()

    save()                                          # without a day nothing is waited for
    assert _page(client)["waiting"] == []
    for wrong in ("", "2026-13-01", (TODAY + timedelta(days=1)).isoformat(), "2006-01-01"):
        assert "日期" in save(400, delivered_on=wrong)["error"]
    assert "至少填 1" in save(400, samples="0", delivered_on=TODAY.isoformat())["error"]
    save(delivered_on=(TODAY - timedelta(days=15)).isoformat())
    part, c = _find(_page(client), "zoe")
    assert (part, c["step"], c["offer"], c["samples"]) == ("today", "checkin", None, 2)
    save(samples="0")                               # none was sent after all
    assert _find(_page(client), "zoe")[1]["label"] == "已结束"


def test_a_second_sample_starts_the_days_again(client):
    _add(client)
    _arrived(client, 15)
    _sent(client)
    part, c = _find(_arrived(client, 1, "2"))
    assert (part, c["samples"]) == ("waiting", 2)
    assert c["due"] == (TODAY + timedelta(days=13)).isoformat()
    assert c["can_unsend"] is False                 # that message was about the first one
    _later(13)
    assert _find(_page(client))[1]["step"] == "checkin"
    assert _find(_page(client))[1]["message"]["text"] == ""


def test_marking_does_not_change_when_the_samples_were_entered(client):
    _add(client)
    _arrived(client, 1)
    with db.session_scope() as s:
        s.query(AcqCreator).one().updated_at = datetime(2026, 1, 1)
    _move(client, "posted")
    _add(client)
    with db.session_scope() as s:
        c = s.query(AcqCreator).one()
        assert (c.updated_at, c.samples, c.product_id) == (datetime(2026, 1, 1), 1, ITEM)


# ---- the quota ---------------------------------------------------------------------------
def test_the_quota_holds_new_creators_back(client):
    _orders(client, ("known", 20, "7300000000000000001"))
    _add(client, "a1\na2\na3\nknown")
    assert [c["creator"] for c in _page(client)["today"]] == ["known", "a1", "a2", "a3"]
    page = _call(client, "/quota", {"quota": "2"})
    assert [c["creator"] for c in page["today"]] == ["known", "a1", "a2"]
    assert [(c["creator"], c["wait_quota"]) for c in page["waiting"]] == [("a3", True)]
    _sent(client, "known")                                    # needs no quota
    assert _page(client)["quota"]["week"] == 0
    _sent(client, "a1")
    page = _sent(client, "a2")
    assert (page["quota"]["week"], page["quota"]["left"], page["today"]) == (2, 0, [])
    # Forgetting a creator does not give the invitation back.
    page = _call(client, f"/{_id(client, 'a1')}", method="delete")
    assert page["quota"]["week"] == 2 and "a1" not in json.dumps(page)
    with db.session_scope() as s:
        s.query(AcqDraft).filter(AcqDraft.used_at.isnot(None)).update(
            {"used_at": datetime.utcnow() - timedelta(days=7, minutes=1)})
    page = _page(client)                                      # a new week
    assert (page["quota"]["week"], [c["creator"] for c in page["today"]]) == (0, ["a3"])
    assert _call(client, "/quota", {"quota": ""})["quota"]["limit"] is None
    for wrong in ("x", "-1", "2.5", "9999999999"):
        _call(client, "/quota", {"quota": wrong}, 400)


def test_a_creator_who_answered_once_needs_no_quota_again(client):
    _add(client)
    _sent(client)
    assert _page(client)["quota"]["week"] == 1
    _move(client, "replied")
    _move(client, "ended")
    _add(client)
    _later(8)
    _sent(client)
    assert _page(client)["quota"]["week"] == 0


def test_the_quota_keeps_the_brand_words(client):
    client.post("/api/acquisition/ads/brand", json={"words": "zenflex"})
    _call(client, "/quota", {"quota": "5"})
    client.post("/api/acquisition/ads/brand", json={"words": "zenflex, zen"})
    assert _page(client)["quota"]["limit"] == 5
    assert client.get("/api/acquisition/ads").get_json()["brand_words"] == ["zenflex", "zen"]


# ---- the model ------------------------------------------------------------------------------
def test_an_invention_goes_back_once_and_stays_marked(client, use):
    bad = GOOD + " It's waterproof, 9 mm thick, and buyers say \"it changed my life\"."
    model = use(bad, bad)
    _facts(client)
    _add(client)
    found = _write(client)
    assert found["must"] == 3 and len(model.asked) == 2
    for problem in ("「waterproof」不在商品事实里", "数字 9 mm 不在商品事实里", "引用的话不在商品事实里"):
        assert problem in model.asked[1][1]
        assert any(problem in p["text"] for p in found["problems"])
    use(bad, GOOD)
    assert _write(client)["problems"] == []
    use(bad, RuntimeError("down"))
    assert _write(client)["must"] == 3                      # the first draft is kept


def test_what_the_model_is_told(client, use):
    model = use(GOOD)
    _facts(client, language="es")
    _add(client, "yogajane 做瑜伽教学")
    _write(client)
    system, content = model.asked[0]
    assert "用 Spanish 写" in system and "佣金只能写成 15%；可以送免费样品" in system
    assert "500 个字符" in system and "{" not in system.split("只输出 JSON")[0]
    assert "达人：@yogajane" in content and "1. 6 mm thick TPE" in content and "做瑜伽教学" in content
    assert "以前带过" not in content and "a@example.com" not in system + content


def test_the_costs_moving_blocks_the_offer(client, use):
    use(GOOD, GOOD)
    _facts(client)
    _add(client)
    _write(client)
    r = client.get("/api/acquisition").get_json()["products"][0]["id"]
    client.post(f"/api/acquisition/products/{r}", json={**PRODUCT, "product_cost": "10"})
    found = _find(_page(client))[1]["message"]
    assert "佣金 15% 超过了「瑜伽垫」的上限 8%" in found["problems"][0]["text"]
    assert "超过了" in _write(client, status=400)["error"]
    client.delete(f"/api/acquisition/products/{r}")
    assert "成本表里没有这个商品" in _write(client, status=400)["error"]
    assert _find(_sent(client))[0] == "waiting"                    # it was sent all the same


def test_writing_needs_facts_and_a_model(client, use, monkeypatch):
    use()
    _add(client)
    assert "至少写一条商品事实" in _write(client, status=400)["error"]
    _facts(client)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert _write(client, status=400)["code"] == "no_models_configured"


def test_failures_are_shown_and_paid_for(client, use):
    use(RuntimeError("quota exceeded"))
    _facts(client)
    _add(client)
    found = _write(client)
    assert "quota exceeded" in found["error"] and found["state"] == "saved"
    use("")
    assert "没有写出消息" in _write(client)["error"]
    use(GOOD)
    found = _write(client)
    assert found["error"] == "" and found["cost"] > 0 and found["chinese"] == "中文"
    with db.session_scope() as s:
        assert [(r.kind, str(r.status), r.total_cost_yuan > 0) for r in s.query(Run)
                .order_by(Run.id)] == [("acq_draft", "failed", True), ("acq_draft", "failed", True),
                                       ("acq_draft", "succeeded", True)]


def _begin(client):
    with db.session_scope() as s:
        c = s.query(AcqCreator).first()
        found = c.company_id, c.id
    return acq_outreach.begin(*found)


def test_one_run_per_message(client, use):
    use(GOOD)
    _facts(client)
    _add(client)
    who, job = _id(client), _begin(client)
    assert client.get(f"{URL}/state").get_json() == {"writing": [who]}
    assert _find(_page(client))[1]["message"]["state"] == "writing"
    for path, said in (("/draft", "已经在写了"), ("/text", "正在写"), ("/sent", "正在写")):
        assert said in _call(client, f"/{who}{path}", {"text": "x"}, 409)["error"]
    assert _add(client)["done"]["skipped"] == [{"creator": "yogajane", "why": "正在写消息"}]
    acq_outreach.write(**job)
    assert client.get(f"{URL}/state").get_json() == {"writing": []}
    assert _find(_page(client))[1]["message"]["text"] == GOOD


def test_an_interrupted_message_can_be_written_again(client, use):
    use(GOOD, "Late answer")
    _facts(client)
    _add(client)
    old = _begin(client)
    with db.session_scope() as s:
        s.query(AcqDraft).filter_by(kind="invite").one().updated_at = (
            datetime.utcnow() - timedelta(minutes=21))
    assert "没有写完" in _find(_page(client))[1]["message"]["error"]
    assert client.get(f"{URL}/state").get_json() == {"writing": []}
    assert _write(client)["text"] == GOOD
    acq_outreach.write(**old)
    assert _find(_page(client))[1]["message"]["text"] == GOOD


def test_two_clicks_make_one_reminder(client, use):
    use("Hi @yogajane, a friendly reminder!")
    _facts(client)
    _add(client)
    _sent(client)
    _later(3)
    with db.session_scope() as s:
        company = s.query(AcqCreator).one().company_id
    c = acq_outreach._one(company, _id(client))
    assert acq_outreach._open_row(company, c) == acq_outreach._open_row(company, c)
    with db.session_scope() as s:
        assert s.query(AcqDraft).filter_by(kind="reminder").count() == 1


def test_taking_a_creator_off_while_it_writes(client, use):
    use(GOOD)
    _facts(client)
    _add(client)
    job = _begin(client)
    assert _call(client, f"/{_id(client)}", method="delete")["done"] == 1
    acq_outreach.write(**job)
    with db.session_scope() as s:
        assert s.query(AcqCreator).count() == 0
        assert [d.kind for d in s.query(AcqDraft)] == ["facts"]


def test_the_sample_count_outlives_the_contact(client):
    _add(client, "yogajane 瑜伽")
    _arrived(client, 3)
    page = _call(client, f"/{_id(client)}", method="delete")
    assert page["waiting"] == []
    with db.session_scope() as s:
        c = s.query(AcqCreator).one()
        assert (c.samples, c.note, c.sample_delivered_on, c.state) == (1, None, None, "to_contact")


# ---- privacy and settings -------------------------------------------------------------------
def test_companies_are_apart(client):
    _facts(client)
    _add(client)
    who, other = _id(client), _client("b@example.com")
    page = _page(other)
    assert page["today"] == [] and page["products"] == [] and page["quota"]["week"] == 0
    for path, method in ((f"/{who}/sent", "post"), (f"/{who}/draft", "post"),
                         (f"/{who}/text", "post"), (f"/{who}", "post")):
        _call(other, path, {"text": "x", "to": "ended"}, 404, method)
    assert _call(other, f"/{who}", method="delete")["done"] == 0
    assert _find(_page(client))[0] == "today"
    out = app.app.test_client()
    assert out.get(URL).status_code == 401
    assert out.post(f"{URL}/{who}/sent").status_code == 401


def test_texts_and_notes_are_encrypted(client, use, monkeypatch):
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    use(GOOD)
    _facts(client)
    _add(client, "yogajane 做瑜伽教学")
    _write(client)
    _call(client, f"/{_id(client)}/text", {"text": GOOD + " Thanks!"})
    with db.session_scope() as s:
        stored = [s.query(AcqCreator).one().note]
        for d in s.query(AcqDraft):
            stored += [d.facts_json, d.body, d.edited_body]
    for text in filter(None, stored):
        assert "yoga" not in text and "瑜伽" not in text and "commission" not in text
    c = _find(_page(client))[1]
    assert c["note"] == "做瑜伽教学" and c["message"]["text"].endswith("Thanks!")


def test_a_broken_pack_stops_the_start(monkeypatch):
    acq_outreach.validate_pack()
    real = acq_costs.load_yaml
    for change in ({"rules": {}}, {"sample_words": [True]}, {"promises": {"x": [None]}},
                   {"languages": {}}, {"rules": {**RULES, "week_starts": [7, 1]}},
                   {"languages": {False: ["挪威语", "Norwegian"]}}):
        monkeypatch.setattr(acq_costs, "load_yaml", lambda name, c=change: {**real(name), **c})
        with pytest.raises(acq_costs.PackError):
            acq_outreach.validate_pack()
