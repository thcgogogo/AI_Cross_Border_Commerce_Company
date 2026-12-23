"""
test_discover_rules.py — 发现新品 step 4: 能不能卖.

  - Every question says which papers it needs, with an official page and the day it was checked;
    a rule nobody looked at for 180 days is marked as old.
  - 先别卖, 先办证, 还不知道 and 没发现问题, and what they do to the answer of the idea.
  - Recalls: only the word is sent, only after a click; a word inside another one does not
    count; a search that fails says so and never says that there are no recalls.

The recall website is a stand-in that copies the layout of a real answer. Network-free. Run
from the project root:

    .venv/bin/python -m pytest tests/test_discover_rules.py -v
"""
import itertools
import json
import os
import sys
from datetime import date, timedelta

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, db, disc_candidates, disc_rules,  # noqa: E402
                        operator_items)
from agent_team import disc_rules_engine as engine  # noqa: E402
from agent_team.models import DiscCandidate, Run  # noqa: E402
from tests.test_discover_trends import TODAY, _client, fresh  # noqa: E402,F401

URL = "/api/acquisition/discover"
PACK = disc_rules.pack()
QUESTIONS = {q["key"]: q for q in PACK["questions"]}
IDEA = {"name": "Portable blender", "branded": "yes", "words": "portable blender",
        "price": "25", "product_cost": "5", "freight_cost": "1.25", "delivery_cost": "4",
        "fee_pct": "15", "keep_profit": "5", "click_cost": "0.80", "first_batch": "300",
        "one_off_cost": "800", "lead_weeks": "12"}
CLEAR = {"copy": "no", "patent": "no", "trademark": "clear", "children": "no",
         "button_battery": "no", "electronic": "no", "skin": "no", "pests": "no"}


def _ok(r, status=200):
    assert r.status_code == status, r.get_json()
    return r.get_json()


def _add(client, **changes):
    return _ok(client.post(URL, json={**IDEA, **changes}))["candidate"]


def _answer(client, idea, answers, status=200):
    out = _ok(client.post(f"{URL}/{idea['id']}/rules", json={"answers": answers}), status)
    return out["candidate"] if status == 200 else out


def _rules(client, answers, **changes):
    return _answer(client, _add(client, **changes), answers)["rules"]


# ---- the questions ------------------------------------------------------------------------
def test_every_question_names_its_papers_and_an_official_page(fresh):  # noqa: F811
    rules = _add(_client())["rules"]
    assert [q["key"] for q in rules["questions"]] == list(QUESTIONS) and len(QUESTIONS) == 8
    official = ("https://www.cpsc.gov/", "https://www.fcc.gov/", "https://www.fda.gov/",
                "https://www.epa.gov/", "https://www.uspto.gov/", "https://sell.amazon.com/",
                "https://sellercentral.amazon.com/",
                "https://www.law.cornell.edu/cfr/")                  # the text of the law
    for q in rules["questions"]:
        assert q["needs"] and q["links"] and q["checked"] >= "2026-12-24" and not q["old"]
        assert all(url.startswith(official) for _name, url in q["links"])
        assert q["code"] is None and q["on"] is None


@pytest.mark.parametrize("key, papers, says", [
    ("children", "儿童产品证书（CPC）", "认可的实验室"), ("button_battery", "纽扣电池的安全证书", "UL 4200A"),
    ("electronic", "FCC 授权", "没有 FCC 授权之前不能卖"), ("skin", "FDA 化妆品登记", "FDA 不发证书"),
    ("pests", "EPA 注册或工厂编号", "EPA 注册")])
def test_papers_come_first(fresh, key, papers, says):  # noqa: F811
    client = _client()
    idea = _add(client)
    got = _answer(client, idea, {**CLEAR, key: "yes"})["rules"]
    assert (got["answer"], got["title"], got["reason"]) == ("papers", "先办证", f"开卖前要办：{papers}。")
    assert says in next(q["needs"] for q in got["questions"] if q["key"] == key)
    done = _answer(client, idea, {**CLEAR, key: "done"})["rules"]
    assert done["answer"] == "go" and "不等于安全" in done["reason"] and "没有侵权" in done["reason"]


@pytest.mark.parametrize("answers, reason", [
    ({"copy": "yes"}, "商品上有别人的品牌、标志、角色或图案。"),
    ({**CLEAR, "patent": "found"}, "查到了一样的外观专利。"),
    ({**CLEAR, "trademark": "found", "children": "yes"}, "你的品牌名已经有人注册，要先换一个名字。"),
    ({"copy": "yes", "patent": "found"}, "商品上有别人的品牌、标志、角色或图案；查到了一样的外观专利。")])
def test_someone_elses_brand_stops_it(fresh, answers, reason):  # noqa: F811
    client = _client()
    idea = _answer(client, _add(client), answers)
    assert (idea["rules"]["title"], idea["rules"]["reason"]) == ("先别卖", reason)
    assert idea["verdict"] == {"answer": "no", "label": "先别卖", "reasons": [reason]}


def test_an_open_question_is_never_an_all_clear(fresh):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert idea["rules"]["answer"] == "unknown" and idea["rules"]["left"] == 8
    got = _answer(client, idea, {**CLEAR, "skin": "", "children": "yes", "patent": "todo"})["rules"]
    assert got["answer"] == "unknown" and got["left"] == 1
    assert got["reason"] == ("开卖前要办：儿童产品证书（CPC）。还没查：外观专利。"
                             "「能不能卖」还有 1 个问题没有回答。")


def test_the_brand_question_is_for_own_brands(fresh):  # noqa: F811
    client = _client()
    idea = _add(client, branded="no")
    keys = [q["key"] for q in idea["rules"]["questions"]]
    assert "trademark" not in keys and len(keys) == 7
    tip = idea["rules"]["tips"][0]
    assert "This product does not have a brand name" in tip["text"] and tip["links"]
    unbranded = {k: v for k, v in CLEAR.items() if k != "trademark"}
    assert _answer(client, idea, unbranded)["rules"]["answer"] == "go"
    _answer(client, idea, CLEAR, 400)                                # not asked here
    own = _ok(client.post(f"{URL}/{idea['id']}", json=IDEA))["candidate"]["rules"]
    assert own["tips"] == [] and own["left"] == 1                    # the others are kept


def test_answers_are_kept_with_their_day(fresh, monkeypatch):  # noqa: F811
    client = _client()
    idea = _add(client)
    first = date(2026, 12, 24)
    monkeypatch.setattr(operator_items, "business_today", lambda: first)
    _answer(client, idea, {"trademark": "clear", "copy": "no"})
    monkeypatch.setattr(operator_items, "business_today", lambda: first + timedelta(days=3))
    got = _answer(client, idea, {"trademark": "clear", "copy": "yes"})["rules"]
    on = {q["key"]: q["on"] for q in got["questions"] if q["on"]}
    assert on == {"trademark": "2026-12-24", "copy": "2026-12-27"}
    got = _answer(client, idea, {"trademark": ""})["rules"]            # opened again
    assert {q["key"] for q in got["questions"] if q["code"]} == {"copy"}
    listed = client.get(URL).get_json()["candidates"][0]
    assert listed["rules"] == got and listed["costs_at"] == idea["costs_at"]


@pytest.mark.parametrize("answers", [None, [], "x", {"copy": "maybe"}, {"unknown": "no"}])
def test_a_strange_answer_is_refused(fresh, answers):  # noqa: F811
    client = _client()
    idea = _add(client)
    assert "刷新页面" in _answer(client, idea, answers, 400)["error"]
    assert client.get(URL).get_json()["candidates"][0]["rules"]["left"] == 8


def test_an_old_rule_is_marked(monkeypatch):
    day = date(2026, 12, 24)
    for days, old in ((180, False), (181, True)):
        monkeypatch.setattr(operator_items, "business_today", lambda d=days: day + timedelta(days=d))
        view = disc_rules.view({}, False, [])
        assert {q["old"] for q in view["questions"] + view["tips"] if q["checked"] == "2026-12-24"} == {old}


# ---- the answer of the idea ------------------------------------------------------------------
def _check(answer, **more):
    return {"answer": answer, "title": f"T-{more.get('name', '')}", "reason": more.get("name", ""),
            "started": more.get("started", True)}


@pytest.mark.parametrize("profit, allowed, demand, label", [
    ("go", "go", "go", "可以试卖"), ("go", "papers", "go", "先办证"), ("go", "unknown", "go", "可以继续查"),
    ("no", "no", "no", "赚不到"), ("go", "no", "no", "T-R"), ("unknown", "no", "unknown", "T-R"),
    ("go", "papers", "no", "T-D"), ("go", "go", "no", "T-D"), ("unknown", "go", "go", "还不知道"),
    ("go", "papers", "unknown", "还不知道"), ("go", "go", "unknown", "还不知道")])
def test_the_first_check_that_fails_is_the_answer(profit, allowed, demand, label):
    out = disc_candidates.verdict(_check(profit, name="P"), _check(demand, name="D"),
                                  _check(allowed, name="R"))
    assert out["label"] == label
    if out["answer"] != "no":
        assert out["reasons"] == ["P", "D", "R"]
    unasked = disc_candidates.verdict(_check("go", name="P"), _check("go", name="D"),
                                      _check("unknown", name="R", started=False))
    assert (unasked["label"], unasked["reasons"]) == ("可以继续查", ["P", "D"])


def test_the_list_starts_with_what_can_be_tried(fresh, monkeypatch):  # noqa: F811
    client = _client()
    monkeypatch.setattr(disc_candidates.disc_trends, "demand", lambda *_a: {
        "answer": "go", "title": None, "reason": "D", "words": [], "links": [], "until": None})
    ideas = {n: _add(client, name=n) for n in ("open", "stopped", "papers", "clear")}
    _answer(client, ideas["stopped"], {"copy": "yes"})
    _answer(client, ideas["papers"], {**CLEAR, "skin": "yes"})
    _answer(client, ideas["clear"], CLEAR)
    assert [(c["name"], c["verdict"]["label"]) for c in client.get(URL).get_json()["candidates"]] == [
        ("clear", "可以试卖"), ("papers", "先办证"), ("open", "可以继续查"), ("stopped", "先别卖")]


# ---- recalls ---------------------------------------------------------------------------------

def _recall(n, title, products=("Blenders",), days=30, url=None, hazard="The blade can break."):
    """One recall with the fields of a real answer that the app reads, and two it does not."""
    return {"RecallID": n, "RecallDate": f"{TODAY - timedelta(days=days)}T00:00:00", "Title": title,
            "URL": url or f"https://www.cpsc.gov/Recalls/{n}", "Description": "x", "SoldAtLabel": None,
            "Products": [{"Name": p, "Type": None} for p in products],
            "Hazards": [{"Name": hazard, "HazardType": ""}] if hazard else []}


FOUND = [_recall(1, "Acme Recalls Blenders Due to Laceration and Burn Hazards", days=20),
         _recall(2, "Fire Pit Co Recalls Mini Blender Due to Risk of Fire; Sold at Target", days=10)]


@pytest.fixture
def cpsc(monkeypatch):
    """cpsc(answer): what the recall website says from now on. `cpsc.asked` is every request."""
    real, state = httpx.Client, {}
    asked = []

    def handler(request):
        asked.append(request)
        answer = state["answer"]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    def stream(method, url, **kwargs):
        return real(transport=httpx.MockTransport(handler)).stream(method, url, **kwargs)

    monkeypatch.setattr(httpx, "stream", stream)

    def set_answer(answer):
        state["answer"] = answer
    set_answer.asked = asked
    return set_answer


def _search(client, idea, word="blender", status=200):
    return _ok(client.post(f"{URL}/{idea['id']}/recalls", json={"word": word}), status)


def test_recalls_and_their_reasons(fresh, cpsc):  # noqa: F811
    cpsc(FOUND)
    client = _client()
    idea = _add(client)
    client.get(URL)
    assert not cpsc.asked                                            # only after a click
    got = _search(client, idea, " Blender ")["candidate"]["rules"]["recalls"]
    assert got["word"] == "blender" and got["total"] == 2
    assert dict(got["reasons"]) == {"割伤": 1, "烧伤烫伤": 1, "起火": 1}
    assert [x["title"][:4] for x in got["newest"]] == ["Fire", "Acme"]
    assert got["newest"][0]["hazard"] == "The blade can break."
    assert [dict(r.url.params) for r in cpsc.asked] == [
        {"format": "json", "ProductName": "blender"}, {"format": "json", "RecallTitle": "blender"}]
    assert {r.url.host for r in cpsc.asked} == {"www.saferproducts.gov"}
    assert not any(r.content or "cookie" in r.headers for r in cpsc.asked)
    listed = client.get(URL).get_json()["candidates"][0]
    assert listed["rules"]["recalls"] == got and len(cpsc.asked) == 2  # kept, not asked again
    assert listed["verdict"] == idea["verdict"]                      # recalls decide nothing
    with db.session_scope() as session:
        assert session.query(Run).count() == 0


def test_only_the_word_itself_counts(fresh, cpsc):  # noqa: F811
    cpsc([_recall(1, "Acme Recalls Infant Swings Due to Fall Hazard", ["Infant swings"]),
          _recall(2, "Acme Recalls Heaters Due to Fire Hazard", ["Ceiling Fans"]),
          _recall(3, "Acme Recalls Fan Heaters Due to Fire Hazard", ["Heaters"], days=3700),
          _recall(4, "Acme Recalls Fan-Forced Heaters", [None], hazard="")])
    client = _client()
    got = _search(client, _add(client), "fan")["candidate"]["rules"]["recalls"]
    assert got["total"] == 2 and got["reasons"] == [["起火", 1]]
    assert {x["title"].split()[2] for x in got["newest"]} == {"Heaters", "Fan-Forced"}


def test_only_the_newest_are_listed_with_official_links(fresh, cpsc):  # noqa: F811
    cpsc([_recall(n, f"Recall {n} of Blenders", days=n) for n in range(1, 9)]
         + [_recall(9, "Blender", days=0, url="https:/www.cpsc.gov/x"),
            _recall(10, "Blender", days=0, url="javascript:alert(1)")])
    client = _client()
    got = _search(client, _add(client))["candidate"]["rules"]["recalls"]
    assert got["total"] == 10 and len(got["newest"]) == 5
    assert [bool(x["url"]) for x in got["newest"]] == [False, False, True, True, True]


def test_nothing_found_is_not_a_failure(fresh, cpsc):  # noqa: F811
    cpsc([])
    client = _client()
    got = _search(client, _add(client))["candidate"]["rules"]["recalls"]
    assert got["total"] == 0 and got["newest"] == [] and got["on"] == TODAY.isoformat()


@pytest.mark.parametrize("answer", [
    httpx.ConnectError("no route"), httpx.ReadTimeout("slow"), httpx.Response(500), httpx.Response(302),
    httpx.Response(200, text="<html>Sorry</html>"), httpx.Response(200, json={"error": "x"}),
    [{"RecallID": 1}], ["x"], [_recall(1, None)], [{**_recall(1, "Blender"), "RecallDate": None}]])
def test_a_failed_search_never_says_no_recalls(fresh, cpsc, answer):  # noqa: F811
    client = _client()
    idea = _add(client)
    cpsc(answer)
    error = _search(client, idea, status=502)["error"]
    assert "没有查成" in error and "不等于没有召回" in error
    assert client.get(URL).get_json()["candidates"][0]["rules"]["recalls"] is None
    cpsc(FOUND)
    before = _search(client, idea)["candidate"]["rules"]["recalls"]
    cpsc(answer)
    _search(client, idea, status=502)                                # the last search stays
    assert client.get(URL).get_json()["candidates"][0]["rules"]["recalls"] == before


def test_an_answer_that_is_too_big_is_a_failure(fresh, cpsc, monkeypatch):  # noqa: F811
    small = {**PACK, "recalls": {**PACK["recalls"], "max_megabytes": 0.0001}}
    monkeypatch.setattr(disc_rules, "pack", lambda: small)
    cpsc(FOUND)
    client = _client()
    assert "没有查成" in _search(client, _add(client), status=502)["error"]


def test_an_answer_that_trickles_in_is_a_failure(fresh, cpsc, monkeypatch):  # noqa: F811
    clock = itertools.count(0, 20)                                   # 20 seconds at every look
    monkeypatch.setattr(disc_rules.time, "monotonic", lambda: next(clock))
    cpsc(FOUND)
    client = _client()
    assert "没有查成" in _search(client, _add(client), status=502)["error"]


@pytest.mark.parametrize("word", ["", "搅拌机", "a", "x" * 61, "blend%", "a_b", "b&format=xml;", None])
def test_only_a_plain_word_is_sent(fresh, cpsc, word):  # noqa: F811
    cpsc(FOUND)
    client = _client()
    assert "英文商品词" in _search(client, _add(client), word, 400)["error"]
    assert not cpsc.asked


def test_the_word_to_search(fresh, cpsc):  # noqa: F811
    cpsc(FOUND)
    client = _client()
    idea = _add(client)
    assert idea["rules"]["word"] == "portable blender"
    assert _search(client, idea)["candidate"]["rules"]["word"] == "blender"
    assert _add(client, words="")["rules"]["word"] == ""


def test_answers_and_recalls_do_not_undo_each_other(fresh, cpsc):  # noqa: F811
    cpsc(FOUND)
    client = _client()
    idea = _add(client)
    _answer(client, idea, CLEAR)
    assert _search(client, idea)["candidate"]["rules"]["answer"] == "go"
    assert _answer(client, idea, {"copy": "yes"})["rules"]["recalls"]["total"] == 2
    saved = _ok(client.post(f"{URL}/{idea['id']}", json=IDEA))["candidate"]["rules"]
    assert saved["title"] == "先别卖" and saved["recalls"]["total"] == 2


# ---- access and settings ------------------------------------------------------------------------
def test_ideas_belong_to_one_company(fresh, cpsc):  # noqa: F811
    cpsc(FOUND)
    mine, other = _client(), _client("b@example.com")
    idea = _add(mine)
    _answer(other, idea, CLEAR, 404)
    _search(other, idea, status=404)
    assert not cpsc.asked
    for part in ("rules", "recalls"):
        assert app.app.test_client().post(f"{URL}/{idea['id']}/{part}", json={}).status_code == 401
    with db.session_scope() as session:
        assert session.query(DiscCandidate).one().rules_json is None


def test_reasons_come_after_the_product():
    why = lambda title: engine._why(title, PACK["recalls"]["reasons"])
    assert why("Magnet Toys Recalled Due to Fire Hazard") == ["起火"]
    assert why("Fire Pit Recall") == []
    assert why("Dressers Recalled Due Tip-Over and Entrapment Hazards") == ["卡住", "倾倒"]
    assert why("Jewelry Recalled; Violates Federal Lead Limits") == ["铅或有害物质"]


@pytest.mark.parametrize("old, new", [
    ("  - key: patent", "  - key: copy"), ("[found, 查到了, stop]", "[found, 查到了, halt]"),
    ("[found, 查到了, stop]", "[found, 查到了]"), ("    stop: 查到了一样的外观专利\n", ""),
    ("    when: branded", "    when: sometimes"), ("stale_days: 180", "days: 180"),
    ('"https://www.fcc.gov/oet/ea/rfdevice"', '"http://www.fcc.gov/oet/ea/rfdevice"'),
    ('["no", 不会, ok]', "[no, 不会, ok]"),                            # YAML reads a bare no as false
    ("url: https://www.saferproducts.gov", "url: http://www.saferproducts.gov"),
    ("  max_megabytes: 8", "  max: 8"),
    ("47/2.803\"]\n    checked: 2026-12-24", "47/2.803\"]\n    checked: soon")])
def test_broken_pack_stops_the_start(monkeypatch, tmp_path, old, new):
    disc_rules.validate_pack()
    with open(os.path.join(acq_costs.PACKS_DIR, "discover_rules.yaml"), encoding="utf-8") as fh:
        text = fh.read()
    assert old in text
    (tmp_path / "discover_rules.yaml").write_text(text.replace(old, new, 1), encoding="utf-8")
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        disc_rules.validate_pack()


def test_what_is_stored_is_only_what_was_answered_and_found(fresh, cpsc):  # noqa: F811
    cpsc(FOUND)
    client = _client()
    idea = _add(client)
    _answer(client, idea, {"copy": "no"})
    _search(client, idea)
    with db.session_scope() as session:
        kept = json.loads(session.query(DiscCandidate).one().rules_json)
    assert kept["answers"] == {"copy": {"code": "no", "on": TODAY.isoformat()}}
    assert set(kept) == {"answers", "recalls"}
