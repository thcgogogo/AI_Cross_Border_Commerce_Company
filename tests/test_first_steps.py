"""
test_first_steps.py — the list on top of 聊天 for somebody who is new (agent_team/first_steps.py).

  - Three things to do, each ticked from what is stored: costs, a first report, a key of one's own.
  - Two of them need no key and bring an answer. A key that was refused is no tick.
  - It is shown once more when all is done, then never again; it can be put away before.
  - Somebody who used the app before this list existed never gets it.
  - The chat page stands without it: it is the only way to every other page.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_first_steps.py -v
"""
import pytest

import app
from agent_team import chat_facts, db, first_steps, metrics_store as ms, model_keys
from agent_team.models import RUN_KIND_REPORT, Metric
from tests import test_acquisition_ads as ads
from tests import test_file_pickup as pickup
from tests.test_access import OWNER, ask, company_of, invite, join, owner, secret  # noqa: F401
from tests.test_chat import OWN, _home, key, new  # noqa: F401
from tests.test_chat_files import _drop, _terms, _adverts
from tests.test_file_pickup import shop  # noqa: F401
from tests.test_usage_records import site  # noqa: F401

ME = "a@example.com"


def ticks(client):
    """{step: done}, or None when there is no list."""
    start = _home(client)["start"]
    return start and {s["step"]: s["done"] for s in start["steps"]}


def costs(client, **more):
    r = client.post("/api/acquisition/products", json={**ads.PRODUCT, **more})
    assert r.status_code == 200, r.get_json()


def figure_from(name):
    """A weekly report that took a figure from a file of this name."""
    company = company_of(ME)
    with db.session_scope() as s:
        s.add(Metric(company_id=company, metric_name="sales", value=1.0, source_file=name,
                     run_id=ms.create_run(company, "周报", kind=RUN_KIND_REPORT)))


def test_an_invited_seller_finds_three_things_to_do(owner):  # noqa: F811
    client = app.app.test_client()
    join(client, secret(invite(owner)))
    start = _home(client)["start"]
    assert [s["step"] for s in start["steps"]] == ["costs", "file", "key"]
    assert not start["finished"] and not any(s["done"] for s in start["steps"])
    assert [("不用密钥" in s["tag"]) for s in start["steps"]] == [True, True, False]
    # The summary of an empty shop says the same, so the page shows only one of them.
    assert start["instead"] and start["also"] == []


def test_each_step_ticks_itself_and_the_list_goes(new, monkeypatch):  # noqa: F811
    assert ticks(new) == {"costs": False, "file": False, "key": False}
    costs(new, product_cost="")
    (first, *_rest) = _home(new)["start"]["steps"]
    assert not first["done"] and "差" in first["half"]
    product = ask(new, "GET", "/api/acquisition")["products"][0]["id"]
    ask(new, "POST", f"/api/acquisition/products/{product}", ads.PRODUCT)
    assert ticks(new) == {"costs": True, "file": False, "key": False}
    _drop(new, _terms(ads._line("yoga mat", 40, 0)), _adverts())
    start = _home(new)["start"]
    assert ticks(new) == {"costs": True, "file": True, "key": False}
    assert not start["instead"]                             # now there is something to say
    model_keys._store(ME, "qwen", "cn", OWN, True)
    last = _home(new)["start"]
    assert last["finished"] and all(s["done"] for s in last["steps"])
    assert _home(new)["start"] is None and _home(new)["start"] is None


def test_a_key_that_does_not_work_is_no_tick(new):  # noqa: F811
    assert not ticks(new)["key"]
    model_keys._store(ME, "qwen", "cn", OWN, False)
    assert not ticks(new)["key"]
    model_keys._store(ME, "bytedance", "cn", OWN, True)     # no feature uses it yet
    assert not ticks(new)["key"]
    model_keys._store(ME, "qwen", "cn", OWN, True)
    assert ticks(new)["key"]


def test_a_key_that_was_refused_later_is_no_tick(new, key, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "1")
    company = company_of(ME)
    ms.merge_profile(company, {first_steps.PROFILE_KEY: True})
    assert ticks(new)["key"]
    model_keys.start_notice(company, "经营周报", "欠费了")
    assert model_keys.standing_notice(company)              # which says it, so the list does not
    assert not ticks(new)["key"]


def test_a_seller_who_only_checks_finance_files_can_put_it_away(new):  # noqa: F811
    assert ticks(new)
    ask(new, "DELETE", "/api/chat/start")
    assert _home(new)["start"] is None
    costs(new)
    assert _home(new)["start"] is None


def _with_costs(client):
    costs(client)


def _with_a_key(_client):
    model_keys._store(ME, "qwen", "cn", OWN, True)


def _with_a_report(_client):
    figure_from("六月销售.xlsx")


@pytest.mark.parametrize("before", [_with_costs, _with_a_key, _with_a_report],
                         ids=["costs", "a key", "a report"])
def test_who_used_the_app_before_never_gets_it(new, before):  # noqa: F811
    before(new)
    assert _home(new)["start"] is None
    model_keys._store(ME, "qwen", "cn", OWN, True)
    assert _home(new)["start"] is None


def test_finance_files_count_as_a_first_report(shop):  # noqa: F811
    seller = shop.client()
    assert ticks(seller) == {"costs": False, "file": False, "key": False}
    shop.drop("应收明细.csv", pickup.unpaid())
    shop.drop("回款.csv", pickup.received())
    shop.check()
    assert ticks(seller)["file"]


def test_the_sample_of_the_report_wizard_is_not_the_sellers_file(new):  # noqa: F811
    assert ticks(new)
    figure_from(first_steps.onboarding.DEMO_FILE_NAME)
    assert not ticks(new)["file"]
    figure_from("六月.xlsx")
    assert ticks(new)["file"]


def test_what_another_seller_has_ticks_nothing(new):  # noqa: F811
    other = ads._client("b@example.com")
    assert ticks(other)
    costs(new)
    assert not ticks(other)["costs"]


def test_a_model_on_this_computer_needs_no_key(new, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LOCAL_MODEL_MODE", "1")
    assert ticks(new) == {"costs": False, "file": False}


def test_the_page_stands_without_the_list(new, monkeypatch):  # noqa: F811
    monkeypatch.setattr(first_steps, "payload", lambda *a: 1 / 0)
    page = _home(new)
    assert page["start"] is None and page["pages"] and page["opening"]["topics"]


def test_a_visitor_cannot_put_anything_away(site):  # noqa: F811
    assert app.app.test_client().delete("/api/chat/start").status_code == 401


def test_every_step_opens_a_page_of_the_app():
    pages = {href for href, _label, _what in chat_facts.pack()["pages"]}
    texts = chat_facts.pack()["start"]
    opens = [texts[s]["open"][0] for s in texts if "open" in texts[s]] + [
        row[2] for row in texts["file"]["files"]]
    assert opens and all(any(o == p or o.startswith(p + "/") for p in pages) for o in opens)
