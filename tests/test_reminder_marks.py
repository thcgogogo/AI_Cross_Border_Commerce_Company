"""
test_reminder_marks.py — a payment reminder (催收) that leaves the app holds no 【1】, the marks by which
the app checks its figures, and every figure is still checked.

  - The fixed letter, the letter of one model and that of the council come out without marks. What
    helps the customer stays: due date, days overdue, how many invoices.
  - The checks still see the marks. Python also finds an amount, a date or an invoice number that is
    not in the facts, which the checking model is not told about. The seller is warned.
  - Drafts of older versions lose their marks when they are next read, in the table too, so the text
    shown, copied, sent and compared is one. What was sent stays as it was sent.

Mail goes to a pretend server on this computer. Network-free, no real model. From the project root:

    .venv/bin/python -m pytest tests/test_reminder_marks.py -v
"""
import os
import re
import sys
from datetime import datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import ar_orchestrator, db, dunning, metrics_store as ms, providers  # noqa: E402
from agent_team import workflow_chassis  # noqa: E402
from agent_team.memory import SharedMemory  # noqa: E402
from agent_team.models import DunningMessage  # noqa: E402
from tests.test_access import (OWNER, SELLER, ask, company_of, owner, seller, sign_in)  # noqa: E402,F401
from tests.test_account_mail import post  # noqa: E402,F401
from tests.test_ar_dunning import _csv  # noqa: E402
from tests.test_own_mailbox import STRANGER, WEBHOOK, group, mark, now, url  # noqa: E402,F401
from tests.test_usage_records import site  # noqa: E402,F401
from tests.test_workflow_fusion import _reply, owned  # noqa: E402,F401

INVOICES = [["INV-001", "C1", "甲公司", "2026-05-20", "1500"],
            ["INV-002", "C1", "甲公司", "2026-06-10", "800.50"],
            ["XS【2026】015", "C2", "3M贸易", "2026-06-20", "500"]]
LINES = {"C1": ["逾期发票 INV-001 ¥1,500.00（到期日 2026-05-20，已逾期 41 天）",
                "逾期发票 INV-002 ¥800.50（到期日 2026-06-10，已逾期 20 天）",
                "应收合计 ¥2,300.50（2 张逾期发票）"],
         "C2": ["逾期发票 XS【2026】015 ¥500.00（到期日 2026-06-20，已逾期 10 天）",
                "应收合计 ¥500.00（1 张逾期发票）"]}
OLD = "贵司逾期发票 INV-001 ¥1,500.00【1】（到期日 2026-05-20，已逾期 41 天），应收合计 ¥1,500.00 【2】。"
NEW = "贵司逾期发票 INV-001 ¥1,500.00（到期日 2026-05-20，已逾期 41 天），应收合计 ¥1,500.00。"
MARK = re.compile(r"【\s*(?:\d{1,3}|N)\s*】")


class Model:
    """Pretends to be the one model of a seller: it quotes the facts as it is told, marks and all.
    `change` is what it gets wrong, `verdict` what it answers when it checks the figures."""

    def __init__(self, change=lambda text: text, verdict="[]"):
        self.change, self.verdict, self.checked = change, verdict, []

    def complete(self, system_prompt, user_content, **_how):
        if "数字核验助手" in system_prompt:
            self.checked.append(user_content)
            return self.verdict
        if "催收对象" not in user_content:
            return "# 应收账款账龄报告"
        facts = user_content.split("===\n")[1].split("\n\n")[0]
        return self.change(f"尊敬的客户：\n\n以下款项已逾期，烦请安排付款。\n{facts}\n\n如已付款，请忽略本提醒。")


@pytest.fixture
def shop(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(ms, "REPORTS_DIR", str(tmp_path / "reports"))
    return tmp_path


def _files(tmp):
    invoices = _csv(tmp, "inv.csv", ["发票号", "客户编号", "客户名称", "到期日", "金额"], INVOICES)
    payments = _csv(tmp, "pay.csv", ["流水号", "客户编号", "收款日期", "收款金额"],
                    [["P9", "C9", "2026-06-30", "100"]])           # the day the files reach
    return {"invoices": (invoices, "inv"), "payments": (payments, "pay")}


def _letters(tmp, llm):
    """{customer: the stored draft} of one whole run."""
    cid = ms.get_or_create_company("boss@x.example", company_name="Shop")
    run = ms.create_run(cid, "应收", kind="ar")
    ar_orchestrator.AROrchestrator(
        SharedMemory("marks", store_dir=str(tmp / "mem"), goal="应收"), _files(tmp),
        format_key="通用", company_id=cid, run_id=run, llm=llm).run()
    return {m["customer_key"]: m for m in ms.list_dunning_messages(cid)}


def _stored(number):
    """What is in the table: (draft_body, edited_body, state)."""
    with db.session_scope() as s:
        m = s.get(DunningMessage, number)
        return m.draft_body, m.edited_body, m.state


# ---------------------------------------------------------------------------
# New letters
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("writer", ["no_model", "one_model"])
def test_a_new_letter_has_no_marks(shop, monkeypatch, writer):
    if writer == "no_model":
        monkeypatch.setattr(workflow_chassis, "run_models", lambda *a, **k: None)
    letters = _letters(shop, Model() if writer == "one_model" else None)
    assert set(letters) == set(LINES)
    for customer, lines in LINES.items():
        letter = letters[customer]
        assert not MARK.search(letter["body"]) and letter["audit_warning"] == ""
        assert [line for line in lines if line not in letter["body"]] == []
        assert "应收台账" not in letter["body"] and "ar_aging_engine" not in letter["body"]
        assert _stored(letter["id"]) == (letter["body"], None, "draft")
        assert len(letter["facts"]) == len(lines)                 # where each figure is from is kept


def test_the_letter_of_the_council_has_no_marks(owned, tmp_path, monkeypatch):  # noqa: F811
    """Its strict check needs the marks, and falls back to the fixed letter without them."""
    company, run, memory = owned

    def gateway(model, messages, **_how):
        if "严格的数字核验助手" in messages[0]["content"]:
            return _reply("[]")
        return _reply("请安排付款。\n" + "\n".join(facts["facts_block"]))
    monkeypatch.setattr(providers, "gateway_chat", gateway)
    invoices = [{"invoice_no": n, "open_balance": float(amount), "due_date": due, "dpd": 20, "overdue": True}
                for n, _c, _name, due, amount in INVOICES[:2]]
    facts = dunning.build_account_facts({"customer_name": "甲公司"}, invoices, "urge")
    ar = ar_orchestrator.AROrchestrator(memory, {}, company_id=company, run_id=run)
    body, warning = ar._write_dunning_draft(facts, {})
    assert body.startswith("请安排付款。") and "【3】" in body and warning == ""
    assert [s["outcome"] for s in ar.llm.trace] == ["fused", "fused"]
    draft = ms.record_dunning_draft(company, "C1", "urge", run_id=run, draft_body=body)
    assert not MARK.search(draft["body"]) and "INV-002 ¥800.50（到期日 2026-06-10" in draft["body"]


@pytest.mark.parametrize("text, clean", [
    ("¥500.00【1】（到期日", "¥500.00（到期日"),
    ("¥500.00 【1】，请", "¥500.00，请"),
    ("¥500.00【1】【2】。", "¥500.00。"),
    ("¥500.00【1、2】和 ¥3【 12 】", "¥500.00和 ¥3"),
    ("- 【1】逾期 ¥5 【2】 元\n第二行【3】", "- 逾期 ¥5 元\n第二行"),
    ("¥500.00【N】", "¥500.00"),
    ("INV1 ¥5【1】 INV2 ¥6 【2】", "INV1 ¥5 INV2 ¥6"),
    ("【催款通知】XS【2026】015，第【2026-06】期", "【催款通知】XS【2026】015，第【2026-06】期"),
    ("没有标记  的文字\r\n\n [1] ", "没有标记  的文字\r\n\n [1] "),
    ("", "")],
    ids=["before_detail", "space", "two", "list", "lines", "letter", "between", "no_marks", "untouched", "empty"])
def test_only_the_marks_go(text, clean):
    assert dunning.without_marks(text) == clean
    assert dunning.without_marks(clean) == clean


# ---------------------------------------------------------------------------
# The figures
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("right, wrong, told", [
    ("¥1,500.00", "¥1,600.00", "1,600.00"),
    ("¥2,300.50", "¥2,300.05", "2,300.05"),
    ("2026-05-20", "2026-05-02", "2026-05-02"),
    ("2026-05-20", "2026年5月2日", "2026-05-02"),
    ("INV-002", "INV-020", "INV-020"),
    ("41 天", "14 天", "14"),
    ("烦请安排付款", "请在 7 日内付款，另加 ¥88 滞纳金", "88")],
    ids=["amount", "total", "date", "chinese_date", "invoice", "days", "invented"])
def test_a_wrong_figure_is_named_to_the_seller(shop, right, wrong, told):
    letter = _letters(shop, Model(lambda text: text.replace(right, wrong)))["C1"]
    assert wrong in letter["body"]                                # flagged, never changed in silence
    assert "请人工确认" in letter["audit_warning"] and f"- {told}\n" in letter["audit_warning"]


def test_another_way_to_write_a_figure_is_no_mistake(shop):
    def rewrite(text):
        for a, b in (("¥1,500.00", "1500 元"), ("2026-05-20", "2026年5月20日"), ("2026-06-10", "2026/6/10"),
                     ("逾期发票 INV-001", "1. 逾期发票 INV-001"), ("逾期发票 INV-002", "2、逾期发票 INV-002")):
            text = text.replace(a, b)
        return text
    letters = _letters(shop, Model(rewrite))
    assert "1500 元" in letters["C1"]["body"] and "2026/6/10" in letters["C1"]["body"]
    assert [m["audit_warning"] for m in letters.values()] == ["", ""]
    named = {"customer_name": "3M贸易", "facts_block": ["逾期发票 007 ¥500.00【1】（到期日 2026-06-20）"]}
    assert dunning.unknown_figures("3M贸易：发票 007，500 元，2026-06-20", named) == []
    assert dunning.unknown_figures("发票 7", named) == ["7"]         # a number that is a name is no amount


def test_the_checking_model_still_sees_the_marks_and_is_still_heard(shop):
    model = Model(verdict='["¥9.99"]')
    letters = _letters(shop, model)
    checked = [text for text in model.checked if "以下款项已逾期" in text]
    assert len(checked) == 2 and all("【1】" in text and "【2】" in text for text in checked)
    assert any("- 1,500.00\n" in text for text in checked)
    assert all("- ¥9.99\n" in m["audit_warning"] for m in letters.values())


def test_when_the_model_cannot_check_python_still_does(shop):
    letters = _letters(shop, Model(lambda text: text.replace("INV-002", "INV-020"), verdict="no idea"))
    assert "本次未完成数字核验" in letters["C1"]["audit_warning"]
    assert "- INV-020\n" in letters["C1"]["audit_warning"]
    assert "本次未完成数字核验" in letters["C2"]["audit_warning"] and "请人工确认" not in letters["C2"]["audit_warning"]


# ---------------------------------------------------------------------------
# Drafts of older versions
# ---------------------------------------------------------------------------
def _old(email=SELLER, customer="C1", state="draft", draft_body=OLD, edited_body=None, **more):
    """A row as an older version left it, marks and all."""
    number = ms.record_dunning_draft(company_of(email), customer, "reminder", draft_body="x", amount=1500)["id"]
    with db.session_scope() as s:
        s.query(DunningMessage).filter_by(id=number).update(
            {"state": state, "draft_body": draft_body, "edited_body": edited_body, **more})
    return number


@pytest.mark.parametrize("state, edited", [("draft", None), ("edited", "改过：" + OLD), ("approved", None)],
                         ids=["draft", "edited", "approved"])
def test_an_old_draft_is_cleaned_when_it_is_read(seller, state, edited):  # noqa: F811
    number = _old(state=state, edited_body=edited)
    (shown,) = ask(seller, "GET", "/api/ar/dunning")["messages"]
    assert shown["body"] == ("改过：" + NEW if edited else NEW) and shown["state"] == state
    assert _stored(number) == (NEW, edited and "改过：" + NEW, state)
    before = now(number)
    assert ask(seller, "GET", "/api/ar/dunning")["messages"] == [before]
    # The text on the page is the stored one, so the seller can mark it as sent.
    assert mark(seller, number, shown["body"])["message"]["body"] == shown["body"]


def test_nothing_that_leaves_has_marks(owner, seller, post, group):  # noqa: F811
    ms.merge_profile(company_of(SELLER), {"wechat_webhook": WEBHOOK})
    ask(owner, "POST", url(_old(OWNER), "send"), {"channel": "email", "to": STRANGER})
    assert "¥1,500.00（到期日" in post.last(STRANGER) and not MARK.search(post.last(STRANGER))
    ask(seller, "POST", url(_old(), "send"), {"channel": "wechat"})
    assert group == [(WEBHOOK, NEW)]


def test_a_text_that_the_seller_saves_loses_them_too(seller):  # noqa: F811
    """Pasted from the report on the same page, where every figure has a mark."""
    number = _old()
    answer = ask(seller, "POST", url(number, "edit"), {"body": "请付款：" + OLD})["message"]
    assert answer["body"] == "请付款：" + NEW == _stored(number)[1]
    mark(seller, number, answer["body"])


@pytest.mark.parametrize("state", ["sent", "dismissed", "sending", "unknown"])
def test_what_went_out_or_may_have_stays_as_it_was(seller, state):  # noqa: F811
    number = _old(state=state, sent_at=datetime(2026, 6, 1) if state == "sent" else None)
    (shown,) = ask(seller, "GET", "/api/ar/dunning")["messages"]
    assert shown["body"] == OLD and _stored(number) == (OLD, None, state)


def test_an_old_text_that_is_open_again_is_cleaned(seller):  # noqa: F811
    lost = _old(customer="C1", state="unknown")
    back = ask(seller, "POST", url(lost, "reconcile"), {"received": False})["message"]
    assert back["state"] == "approved" and back["body"] == NEW == _stored(lost)[0]
    sent = _old(customer="C2", state="sent", channel="by_hand", sent_at=datetime(2026, 6, 1))
    back = ask(seller, "POST", url(sent, "undo-sent"))["message"]
    assert back["state"] == "draft" and back["body"] == NEW == _stored(sent)[0]


def test_a_page_that_was_open_during_the_update(seller):  # noqa: F811
    """It still shows the marks. If the seller sent that text, that is what the record says; once the
    draft was cleaned, the page is told to look again."""
    first, second = _old(customer="C1"), _old(customer="C2")
    assert mark(seller, first, OLD)["message"]["body"] == OLD == _stored(first)[0]
    now(second)
    assert mark(seller, second, OLD, 409)["code"] == "text_changed"
    mark(sign_in(SELLER), second, NEW)


def test_cleaning_never_changes_what_was_sent_a_moment_ago(seller, monkeypatch):  # noqa: F811
    """Another tab marks it as sent between the reading and the cleaning."""
    number, clean = _old(), dunning.without_marks

    def meanwhile(text):
        monkeypatch.setattr(dunning, "without_marks", clean)
        assert ms.mark_dunning_sent(company_of(SELLER), number, OLD)
        return clean(text)
    monkeypatch.setattr(dunning, "without_marks", meanwhile)
    shown = now(number)
    assert shown["state"] == "sent" and shown["body"] == OLD == _stored(number)[0]
