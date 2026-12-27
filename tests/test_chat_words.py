"""
test_chat_words.py — 聊天 (/chat): what forty questions to a real model showed to be wrong.

  - The model knows what each button opens and may name no other; it cannot say that the app
    sends something, that "the others" make money, or that something further down is the most
    urgent.
  - A misspelt name finds the closest one, and the page says so. Another number is never close.
  - "The first one" is the first thing the seller sees under the last answer.
  - An order number the seller typed may be repeated, and the app's own reason is printed word for
    word. A refused answer hears about every figure at once.
  - A label is not said twice, and two things with one name each say which they are.
  - A true answer stays: the app's own sentence ends by itself, and stands with its name when the
    words before it are about something else.
  - Advice goes no further than the app's. A name that is not where the model looked is looked for
    in the other places. The price at which a product stops losing money is worked out.
  - The app's own count of things has a number too, and may only be used for what it counts.
  - Alibaba's refusals are explained in the seller's words, for every feature that writes.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_chat_words.py -v
"""
import json
import os
import re
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import (acq_costs, acq_writer, chat_agent, chat_facts, config,  # noqa: E402
                        model_keys)
from tests import test_acquisition_ads as ads  # noqa: E402
from tests.test_chat import (LOOK, OWN, _ask, _coded, _company, _home, _last, _say, _seen, _text,  # noqa: E402, F401
                             client, key, new, use)

RULES = chat_facts.pack()


def _wrong(text, seen):
    return chat_agent.problems(_coded(text, seen), seen, RULES)


def _printed(text, seen):
    return "".join(words for _kind, words in chat_agent.parts(_coded(text, seen), seen))


def _shop(client, name="瑜伽垫", **changes):
    """The same product on TikTok Shop."""
    r = client.post("/api/acquisition/products", json={
        **ads.PRODUCT, "platform": "tiktok", "product_id": "1729384756102938475", "name": name,
        **changes})
    assert r.status_code == 200, r.get_json()


def _made(**figures):
    """Figures without a report: {label: value}."""
    seen = chat_agent.Seen()
    for n, (label, value) in enumerate(figures.items(), 1):
        seen.figures[f"F{n}"] = {"label": label, "value": value, "trend": "", "earns": None, "of": None}
    return seen


# ---- 1. sentences that are not true --------------------------------------------------------
def test_the_model_is_told_what_each_button_opens(client):
    _shop(client)
    titles, messages = (chat_facts.look(_company(), t, "") for t in ("titles", "messages"))
    for report, kind in ((titles, "listing"), (messages, "outreach")):
        seen = chat_agent.Seen()
        seen.add(report)
        label = (report["work"] or report["items"][0]["work"])["label"]
        assert f"按钮「{label}」：{RULES['buttons'][kind]}" in seen.blocks[0]
        assert label in seen.buttons
        assert chat_agent.problems(f"点「{label}」按钮。", seen, RULES) == []
    assert "程序不会发送" in RULES["buttons"]["outreach"]


@pytest.mark.parametrize("text", [
    "点「发送邀请」按钮。", "点击发送邀请按钮来联系他。", "点下面的发送按钮。", "程序会自动发给达人。",
    "程序可以帮你停掉它。", "消息需要你自己写。", "标题只能由你自己写。"])
def test_no_button_that_is_not_there(client, text):
    assert _wrong(text, _seen())


@pytest.mark.parametrize("text", [
    "点「已做」按钮。", "写好后自己复制到 TikTok 里发送。", "程序不会发送，要你自己发。",
    "消息可以让 AI 写，也可以自己写。", "点「写消息」，写好再发送。"])
def test_what_the_buttons_do_can_be_said(client, text):
    assert _wrong(text, _seen()) == []


@pytest.mark.parametrize("text, fine", [
    ("先停{yoga mat}，其余的词都在赚钱。", False), ("先停{yoga mat}。其他词是赚的。", False),
    ("先停{yoga mat}，别的词都很正常。", False), ("其余的词访问在上升。", False),
    ("先停{yoga mat}，其他词先不动。", True), ("另外{good mat}在赚钱。", True),
    ("别的平台没算过。{good mat}在赚钱。", True)])
def test_nothing_is_known_about_the_others(client, text, fine):
    assert (_wrong(text, _seen()) == []) is fine


def test_only_the_first_is_the_most_urgent(client):
    seen = _seen()
    first, second = (item["name"] for _r, item in list(seen.items.values())[:2])
    assert _wrong("最急的是{%s}。" % first, seen) == []
    assert _wrong("最急的是{%s}和{%s}。" % (first, second), seen) == []
    assert any("排在最前面" in w for w in _wrong("最急的是{%s}。" % second, seen))
    assert any("排在最前面" in w for w in _wrong("先看{%s}，{%s}最值钱。" % (first, second), seen))


def test_the_limit_is_not_the_point_of_loss(client):
    seen = _seen("costs")
    assert any("留出了" in w for w in _wrong("{瑜伽垫}每单最多花{瑜伽垫:每单最多花}，超过就会亏。", seen))
    assert _wrong("{瑜伽垫}每单最多花{瑜伽垫:每单最多花}，超过它，赚的就比你想要的少。", seen) == []
    assert _wrong("{瑜伽垫}每单最多花{瑜伽垫:每单最多花}，超过它不一定亏。", seen) == []
    assert RULES["topics"]["costs"]["tell"] in seen.blocks[0]


def test_now_is_not_before(client):
    seen = _made(访客="820 人", 之前的访客="1,600 人")
    assert chat_agent.problems("从之前的访客{F2}降到{F1}。", seen, RULES) == []
    assert any("不是之前的" in w for w in chat_agent.problems("之前的访客{F1}。", seen, RULES))


# ---- 2. misspelt names ----------------------------------------------------------------------
@pytest.mark.parametrize("typed, close", [
    ("yoga mta", "yoga mat"), ("yoga matt", "yoga mat"), ("chaep mat", "cheap mat"),
    ("goood mat", "good mat"), ("Yoag Mat", "yoga mat")])
def test_a_misspelt_name_finds_the_closest(client, typed, close):
    report = chat_facts.look(_company(), "ads", typed)
    assert report["found"] and [i["name"] for i in report["items"]] == [close]
    assert report["headline"].startswith(f"没有找到「{typed}」，名字最接近的是「{close}」：")
    assert f"请确认「{close}」是不是你要问的。" in report["notes"]
    assert report["items"][0]["verdict"] in report["headline"]


@pytest.mark.parametrize("typed", ["umbrella", "mta", "瑜伽砖", "1234", "blue yoga towel", "mats 20cm"])
def test_what_is_not_close_is_not_found(client, typed):
    report = chat_facts.look(_company(), "ads", typed)
    assert report["found"] is False and report["items"] == []


def test_a_name_that_is_there_is_never_corrected(client):
    ads._ads(client, ads._line("yoga mats", 40, 0), ads._line("yoga mat", 40, 0))
    report = chat_facts.look(_company(), "ads", "yoga mats")
    assert report["headline"].startswith("yoga mats") or "最接近" not in report["headline"]
    assert [i["name"] for i in report["items"]] == ["yoga mats"]


def test_another_number_is_another_thing():
    rows = [{"ref": "SO-10288"}, {"ref": "SO-10289"}, {"ref": "stand 4 pack"}]
    names = lambda r: (r["ref"],)
    find = lambda about: chat_facts._search(rows, about, names, lambda r: ())
    assert find("SO-10287") == ([], "") and find("stadn 5 pack") == ([], "")
    assert find("stadn 4 pack") == ([rows[2]], "stand 4 pack")
    assert find("OS-10288") == ([rows[0]], "SO-10288")


def test_several_things_can_be_the_closest():
    rows = [{"n": "steel bottle 1l"}, {"n": "Steel Bottle blue"}, {"n": "steel"}]
    found, close = chat_facts._search(rows, "steel bottel", lambda r: (r["n"],), lambda r: ())
    assert found == rows[:2] and close == "steel bottle"


def test_slips_are_counted():
    for a, b, n in (("mat", "mat", 0), ("mta", "mat", 1), ("matt", "mat", 1), ("mt", "mat", 1),
                    ("bottel", "bottle", 1), ("botel", "bottle", 2), ("abcd", "wxyz", 3)):
        assert min(chat_facts._slips(a, b, 2), 3) == n, (a, b)


def test_thousands_of_names_take_no_time():
    rows = [{"n": f"{a} {b} {c} for home"} for a in "red blue green black white".split()
            for b in [f"thing{chr(97 + i)}{chr(97 + j)}" for i in range(26) for j in range(26)]
            for c in ("large", "small")]
    start = time.monotonic()
    chat_facts._search(rows, "gren thingab lage", lambda r: (r["n"],), lambda r: ())
    assert len(rows) > 6000 and time.monotonic() - start < 3


# ---- 3. "the first one" ---------------------------------------------------------------------
def test_the_first_one_is_the_first_on_the_page(client, use):
    use(LOOK, _say("先看这些词。"))
    page = _ask(client)
    names = [i["name"] for i in _last(page)["answer"]["topics"][0]["items"]]
    for asked, name in (("第一个词呢？", names[0]), ("第2个怎么办？", names[1]),
                        ("那最后一个呢", names[-1])):
        fake = use({"do": "cannot"})
        page = _ask(client, asked, page["id"])
        assert f"是 {json.dumps(name)}：看数据时 about 写它" in fake.asked[0][1], asked


@pytest.mark.parametrize("asked", ["第一个月怎么样？", "第一个问题是什么？", "第九个呢？", "它怎么样？"])
def test_what_is_not_the_first_thing(client, use, asked):
    use(LOOK, _say("先看这些词。"))
    page = _ask(client)
    fake = use({"do": "cannot"})
    _ask(client, asked, page["id"])
    assert "看数据时 about 写它" not in fake.asked[0][1]


def test_the_second_of_two_with_one_name(client, use):
    _shop(client)
    use({"do": "look", "topic": "costs"}, _say("看这两个。", "N1", "N2"))
    page = _ask(client, "每单最多花多少？")
    fake = use({"do": "cannot"})
    _ask(client, "第二个呢？", page["id"])
    pointed = next(x for x in fake.asked[0][1].splitlines() if x.startswith("卖家说的"))
    assert '是 "瑜伽垫"' in pointed and re.search(r'这里指 "瑜伽垫（(Amazon|TikTok Shop)）"', pointed)


def test_without_a_list_nobody_is_first(client, use):
    fake = use({"do": "cannot"})
    _ask(client, "第一个呢？")
    assert "卖家说的" not in fake.asked[0][1]


# ---- 4. words that were removed -------------------------------------------------------------
def test_an_order_number_the_seller_typed_may_be_repeated(client):
    seen = _seen()
    seen.question = "SO-10288 和 113-1234567-7654321 怎么了？"
    assert _wrong("SO-10288 要看一下。", seen) == [] == _wrong("so-10288 要看一下。", seen)
    assert _wrong("113-1234567-7654321 要看一下。", seen) == []
    for text in ("SO-10289 要看一下。", "SO-102881 要看一下。", "10288 要看一下。"):
        assert any("不能自己写数" in w for w in _wrong(text, seen)), text
    seen.question = "花了 32 美元，USD32，2026-12-22，对吗？"             # an amount or a date is no code
    for text in ("花了 32 美元。", "花了 USD32。", "2026-12-22 那天。"):
        assert any("不能自己写数" in w for w in _wrong(text, seen)), text


def test_one_order_number_inside_another(client):
    seen = _seen()
    seen.question = "SO-10 和 SO-10-2"
    assert _wrong("SO-10-2 和 SO-10 都要看。", seen) == []


def test_every_figure_is_named_at_once_and_where_it_is(client):
    seen = _seen()
    (wrong,) = [w for w in _wrong("出价 0.60，花了 32.00，一共 77 次。", seen) if "不能自己写数" in w]
    assert all(f"「{n}」" in wrong for n in ("0.60", "32.00", "77"))
    how = next(c for c, f in seen.figures.items() if c[0] == "H" and "0.60" in f["value"])
    assert re.search(r"「0\.60」（在 [^）]*\{%s\}" % how, wrong)
    assert "「77」（" not in wrong


def test_the_apps_reason_is_printed_word_for_word(client, use):
    seen = _seen()
    (name, item), *_ = seen.items.items()
    why, how = (next(c for c, f in seen.figures.items() if f["of"] == name and c[0] == k) for k in "RH")
    use(LOOK, _say(f"先看{{{name}}}。{{{why}}}{{{how}}}", name))
    said = _last(_ask(client))["answer"]["said"]
    printed = "".join(w for _k, w in said)
    assert item[1]["why"] in printed and item[1]["how"] in printed and "。。" not in printed
    assert [k for k, _w in said if k == "quote"] == ["quote"] * 2


def test_a_reason_belongs_to_its_own_item(client):
    seen = _seen()
    reason = next(c for c, f in seen.figures.items() if c[0] == "R" and f["of"] == "N2")
    assert any("对不上" in w for w in chat_agent.problems(f"先看{{N1}}，{{{reason}}}", seen, RULES))


# ---- 5. how it reads ------------------------------------------------------------------------
@pytest.mark.parametrize("label, value, text, reads", [
    ("之前的访客", "1,600 人", "从之前的{F1}降下来", "从之前的访客 1,600 人降下来"),
    ("每单最多花", "US$6.00", "每单最多能花{F1}", "每单最多能花US$6.00"),
    ("佣金最高", "24.0%", "佣金最高能给到{F1}", "佣金最高能给到24.0%"),
    ("佣金", "15%", "佣金分别是{F1}", "佣金分别是15%"),
    ("点击", "64 次", "有{F1}次点击", "有64 次点击"),
    ("点击", "64 次", "{F1}的点击", "64 次的点击"),
    ("退款", "22 件", "{F1}件", "退款 22 件"),
    ("不算广告费每单赚", "US$11.00", "每单赚{F1}", "每单赚（不算广告费）US$11.00"),
    ("进项税额合计", "¥69.00", "销项税额合计{F1}", "销项税额合计（进项）¥69.00"),
    ("花费", "US$1.00", "用了{F1}", "用了花费 US$1.00")])
def test_a_label_is_said_once(label, value, text, reads):
    assert "".join(w for _k, w in chat_agent.parts(text, _made(**{label: value}))) == reads


def test_two_figures_with_one_label():
    seen = _made(佣金="15%")
    seen.figures["F2"] = {**seen.figures["F1"], "value": "12%"}
    assert "".join(w for _k, w in chat_agent.parts("{F1}和{F2}", seen)) == "佣金 15%和12%"


@pytest.mark.parametrize("text, reads", [
    ("数据最近上传于{F1}。", "数据最近上传于2026-12-23（退税）。"),
    ("退税数据最近上传于{F1}。", "退税数据最近上传于2026-12-23。"),
    ("来自{F1}。", "来自退税：最近上传 2026-12-23。")])
def test_the_date_of_the_data_is_said_once(text, reads):
    seen = _made(**{"": "退税：最近上传 2026-12-23"})
    assert "".join(w for _k, w in chat_agent.parts(text, seen)) == reads


def test_two_products_with_one_name_say_which(client):
    _shop(client)
    seen = _seen("costs")
    assert _printed("{N1}和{N2}都可以投。", seen) in (
        "瑜伽垫（Amazon）和瑜伽垫（TikTok Shop）都可以投。", "瑜伽垫（TikTok Shop）和瑜伽垫（Amazon）都可以投。")
    amazon = next(c for c, (_r, i) in seen.items.items() if "Amazon" in i["where"])
    assert chat_agent.parts(f"Amazon 的{{{amazon}}}可以投。", seen)[1] == ["name", "瑜伽垫"]
    assert _printed("{N1}可以投。", _seen("titles")) == "瑜伽垫可以投。"       # only one there


# ---- 6. counts in words ---------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "有两笔逾期。", "两位达人在等。", "三张发票没到。", "两家客户没付。", "等三十分钟。", "几乎全退了。"])
def test_a_count_in_words_is_a_figure(client, text):
    assert any("不能自己写数" in w for w in _wrong(text, _seen()))


@pytest.mark.parametrize("text", [
    "这两笔先收。", "第二个词先停。", "一步一步来。", "这是两回事。", "先看前两位。", "多拍几秒就够了。"])
def test_words_that_only_look_like_a_count(client, text):
    assert _wrong(text, _seen()) == []


# ---- 7. true answers that were removed, and what sixty questions showed ----------------------
def _two(client, topic="ads"):
    """What is in front of the model, and the reason and advice of the first two things."""
    seen = _seen(topic)
    code = {(f["of"], c[0]): c for c, f in seen.figures.items() if c[0] in "RH"}
    return seen, code[("N1", "R")], code[("N1", "H")], code[("N2", "R")], code[("N2", "H")]


@pytest.mark.parametrize("text", [
    "先看{N1}。{R1}另外{N2}也要看，先别急。{R2}",
    "先看{N1}。{R1}{H1}另外还缺一份报告，要补上。",
    "先看{N1}和{N2}。{N1}的{F2}，{R1}{H1} {N2}的{F7}，{R2}{H2}",
    "{N1}要看，{R1}{H1} {N2}要看，{R2}{H2} 没列出的词也可能在亏钱。",
    "先看{N1}。{R1}，{H1}。{N2}先等一等。"])
def test_the_apps_sentence_ends_by_itself(client, text):
    seen, r1, h1, r2, h2 = _two(client)
    spend = [next(c for c, f in seen.figures.items() if f["of"] == n and f["label"] == "花费")
             for n in ("N1", "N2")]
    for name, code in (("{R1}", r1), ("{H1}", h1), ("{R2}", r2), ("{H2}", h2),
                       ("{F2}", spend[0]), ("{F7}", spend[1])):
        text = text.replace(name, "{@%s}" % code)
    text = text.replace("@", "")
    assert chat_agent.problems(text, seen, RULES) == []
    assert "。。" not in "".join(w for _k, w in chat_agent.parts(text, seen))


def test_the_apps_sentence_says_whom_it_is_about(client):
    seen, r1, h1, r2, h2 = _two(client)
    one, two = (seen.items[n][1]["name"] for n in ("N1", "N2"))
    say = lambda text: "".join(w for _k, w in chat_agent.parts(text, seen))
    why = lambda code: seen.figures[code]["value"]
    text = "要看{N1}和{N2}。{%s}{%s}{%s}{%s}" % (r1, h1, r2, h2)
    assert chat_agent.problems(text, seen, RULES) == []
    assert say(text) == f"要看{one}和{two}。{one}：{why(r1)}{why(h1)}{two}：{why(r2)}{why(h2)}"
    assert say("先看{N1}。{%s}{%s}" % (r1, h1)) == f"先看{one}。{why(r1)}{why(h1)}"       # clear already
    assert say("先看{N1}。{%s}" % r2) == f"先看{one}。{two}：{why(r2)}"
    assert say("{%s}" % r1) == f"{one}：{why(r1)}"


def test_after_the_apps_sentence_the_words_are_about_its_thing(client):
    seen = _seen()
    of = {i["name"]: c for c, (_r, i) in seen.items.items()}
    why = next(c for c, f in seen.figures.items() if c[0] == "R" and f["of"] == of["good mat"])
    assert chat_agent.problems("先看{%s}。{%s}它在赚钱。" % (of["yoga mat"], why), seen, RULES) == []
    assert any("相反" in w for w in chat_agent.problems(
        "先看{%s}。{%s}它在亏钱。" % (of["yoga mat"], why), seen, RULES))


def test_a_refusal_says_whose_figure_it_is(client):
    seen, r1, _h1, r2, _h2 = _two(client)
    (wrong,) = chat_agent.problems("先看{N1}，{%s}" % r2, seen, RULES)
    assert "{%s} 属于 {N2}" % r2 in wrong


@pytest.mark.parametrize("text, fine", [
    ("没列出的词也可能在亏钱。", True), ("其余的词不能保证都赚钱。", True),
    ("没有列出的词都在赚钱。", False), ("没列出的词都很正常。", False),
    ("没列出的词可能在赚钱。", False), ("保证能赚回来。", False), ("不能保证能赚回来。", True)])
def test_a_warning_about_the_others_is_true(client, text, fine):
    assert (_wrong("先看{N1}。" + text, _seen()) == []) is fine


@pytest.mark.parametrize("text, fine", [
    ("{@mia}先别继续，先查退款。", False), ("{@mia}先停掉。", False), ("{@mia}不要再合作了。", False),
    ("{@mia}不建议继续合作。", False), ("{@mia}先查退款。", True), ("先查{@mia}的退款，再决定要不要继续合作。", True),
    ("{@mia}该不该停掉，要看退款的原因。", True), ("{@mia}不用停掉，先查退款。", True)])
def test_the_advice_goes_no_further_than_the_apps(client, text, fine):
    seen = _seen()
    for name, verdict in (("@mia", "查退款"), ("@new", "数据不足")):
        seen.items[name] = (seen.reports[0], chat_facts._item(name, verdict))
    text = text.replace("{@mia}", "{N1}")
    seen.items["N1"] = seen.items["@mia"]
    assert (chat_agent.problems(text, seen, RULES) == []) is fine
    seen.items["N1"] = seen.items["@new"]
    assert any("不一样" in w for w in chat_agent.problems("{N1}可以暂停了。", seen, RULES))


def test_what_the_app_leaves_alone_is_not_to_be_stopped(client):
    seen = _seen("ads", "rare mat")
    assert seen.items["N1"][1]["verdict"] == "观察"
    assert any("不一样" in w for w in chat_agent.problems("{N1}可以停掉了。", seen, RULES))
    assert chat_agent.problems("{N1}不用停掉，先观察。", seen, RULES) == []


# ---- a name in another place
def test_a_name_is_looked_for_everywhere(client, use, monkeypatch):
    found = {**chat_facts._report("creators", "「@bigdeals」：查退款。", about="bigdeals"), "items": [
        chat_facts._item("@bigdeals", "查退款", where="瑜伽垫")]}
    monkeypatch.setitem(chat_facts.TOPICS, "creators", lambda _c, about: dict(
        found, notes=[]) if about == "bigdeals" else chat_facts._report("creators", "", found=False))
    report = chat_facts.look(_company(), "ads", "bigdeals")
    assert report["elsewhere"] == ["creators"] and report["found"] is False
    assert report["notes"] == ["「bigdeals」在「TikTok Shop 达人」里有。"]
    assert "elsewhere" not in chat_facts.short(report, 3)
    fake = use({"do": "look", "topic": "ads", "about": "bigdeals"},
               {"do": "look", "topic": "creators", "about": "bigdeals"}, _say("{N1}先查退款。", "N1"))
    answer = _last(_ask(client, "bigdeals 是不是该停了"))["answer"]
    assert "请先看 creators，about 不变" in fake.asked[1][1]
    assert [(t["topic"], len(t["items"])) for t in answer["topics"]] == [("creators", 1), ("ads", 0)]
    assert "没有找到" in answer["topics"][1]["headline"]
    assert _text(answer) == "@bigdeals先查退款。"


def test_a_name_that_is_nowhere_has_no_hint(client, use):
    fake = use({"do": "look", "topic": "creators", "about": "雨伞"}, _say("没有找到它。"))
    answer = _last(_ask(client, "雨伞怎么样"))["answer"]
    assert "请先看" not in fake.asked[1][1] and answer["topics"][0]["found"] is False
    assert "elsewhere" in chat_facts.look(_company(), "ads", "雨伞") and not chat_facts.look(
        _company(), "ads", "雨伞")["elsewhere"]


def test_a_product_without_ads_is_known_to_the_cost_sheet(client):
    _shop(client, name="水杯")
    report = chat_facts.look(_company(), "ads", "水杯")
    assert report["found"] is False and "costs" in report["elsewhere"]
    assert "elsewhere" not in chat_facts.look(_company(), "costs", "水杯")


def test_a_broken_place_does_not_cost_the_answer(client, monkeypatch):
    def broken(_company_id, _about):
        raise RuntimeError("no")

    monkeypatch.setitem(chat_facts.TOPICS, "creators", broken)
    assert chat_facts.look(_company(), "ads", "雨伞")["elsewhere"] == []


# ---- the price at which it stops losing money
def _product(**changes):
    return {"product_cost": "5.00", "shipping_cost": "4.00", "fee_pct": "15", "refund_pct": "5", **changes}


def test_the_lowest_price_that_loses_nothing():
    even = acq_costs.even_price(_product())
    assert str(even) == "11.25"                                          # 9 / (1 - 15% - 5%)
    for cost in ("0.01", "3.33", "7.77", "19.99"):
        p = _product(product_cost=cost, keep_profit="0")
        even = acq_costs.even_price(p)
        assert acq_costs._exact({**p, "price": even})[1]["kept"] >= 0
        assert acq_costs._exact({**p, "price": even - acq_costs.CENT})[1]["kept"] < 0
    assert acq_costs.even_price(_product(product_cost="1000"), 1) == 1255        # a whole currency
    assert str(acq_costs.even_price(_product(refund_pct=None))) == "10.59"
    assert acq_costs.even_price(_product(shipping_cost=None)) is None
    assert acq_costs.even_price(_product(fee_pct="95")) is None                  # nothing is left


def test_the_chat_can_say_it(client, use):
    _shop(client, name="手机支架", price="9", product_cost="5", shipping_cost="4")
    item = next(i for i in chat_facts.look(_company(), "costs", "手机支架")["items"])
    assert item["verdict"] == "亏钱" and item["figures"][-1]["label"] == chat_facts.EVEN
    use({"do": "look", "topic": "costs", "about": "手机支架"},
        _say("{N1}至少要卖到{F4}才不亏，这还没有算广告费。", "N1"))
    answer = _last(_ask(client, "手机支架要卖多少钱才不亏"))["answer"]
    assert _text(answer) == "手机支架至少要卖到不算广告费的保本价 US$10.59才不亏，这还没有算广告费。"
    assert chat_facts.EVEN in RULES["topics"]["costs"]["tell"] and [chat_facts.EVEN] == RULES["words"]["even"]


def test_a_price_is_a_condition_and_not_the_state_of_today(client):
    seen = _seen("costs")                                                # this product earns money
    assert _wrong("{瑜伽垫}低于{瑜伽垫:不算广告费的保本价}就会亏钱。", seen) == []
    assert any("相反" in w for w in _wrong("{瑜伽垫}现在亏钱。", seen))
    assert any("相反" in w for w in _wrong("{瑜伽垫}的{瑜伽垫:不算广告费的保本价}，现在就在亏钱。", seen))


# ---- 8. how many there are ------------------------------------------------------------------
CREATORS = "4 个达人需要处理：加大合作 1 个，查退款 2 个，降佣金 1 个。"
FOUR = (("@jane.fit", "加大合作"), ("@bigdeals", "查退款"), ("@mia", "查退款"), ("@lily.home", "降佣金"))


def _head(*headlines, things=()):
    """What the model sees of reports with these conclusions."""
    seen = chat_agent.Seen()
    for headline in headlines:
        report = chat_facts._report("creators", headline, count=1)
        seen.add({**report, "items": [chat_facts._item(name, verdict) for name, verdict in things]})
    return seen


def test_the_apps_counts_come_with_their_own_words():
    seen = _head(CREATORS)
    assert ("个数这样写：「{C1} 个达人需要处理」「加大合作 {C2} 个」「查退款 {C3} 个」「降佣金 {C4} 个」"
            in seen.blocks[0].split("\n"))
    assert [f["value"] for c, f in seen.figures.items() if c[0] == "C"] == ["4 个", "1 个", "2 个", "1 个"]


@pytest.mark.parametrize("text, reads", [
    ("有{C1}个达人需要处理。{N1}建议加大合作。{N2}和{N3}要先查退款原因。{N4}建议降佣金。",
     "有4个达人需要处理。@jane.fit建议加大合作。@bigdeals和@mia要先查退款原因。@lily.home建议降佣金。"),
    ("需要处理的达人有 {C1} 个。", "需要处理的达人有 4 个。"),
    ("有{C1}位达人要处理，其中{C3}个查退款，{C2}个加大合作。", "有4位达人要处理，其中2个查退款，1个加大合作。"),
    ("{N2}和{N3}这{C3}个达人都要查退款。", "@bigdeals和@mia这2个达人都要查退款。"),
    ("加大合作 {C2} 个和查退款 {C3} 个。", "加大合作 1 个和查退款 2 个。"),
    ("查退款的达人：{C3}。", "查退款的达人：2 个。")])
def test_a_count_can_be_said(text, reads):
    seen = _head(CREATORS, things=FOUR)
    assert chat_agent.problems(text, seen, RULES) == []
    assert "".join(words for _kind, words in chat_agent.parts(text, seen)) == reads


@pytest.mark.parametrize("text", [
    "有{C1}个达人在亏钱。", "有{C1}个达人要查退款。", "{C3}个达人需要处理。", "有{C1}个。",
    "{C1}个达人需要处理退款。", "没有{C1}个达人需要处理。", "{C2}个达人不用加大合作。",
    "其他{C1}个达人需要处理。", "{C3}个达人亏钱要查退款。", "最急的{C2}个达人要加大合作。",
    "加大合作的有{C3}个，查退款的有{C2}个。", "加大合作和查退款的有{C3}个。", "{N1}和{N4}这{C3}个达人要查退款。",
    "有{C9}个达人需要处理。", "有C1个达人需要处理。", "有4个达人需要处理。"])
def test_a_count_says_only_what_it_counts(text):
    assert chat_agent.problems(text, _head(CREATORS, things=FOUR), RULES)


@pytest.mark.parametrize("headline, right, wrong", [
    ("4 个商品算出了每单上限，1 个每单都亏，1 个还缺成本。", "有{C2}个商品每单都亏，还有{C3}个商品缺成本。", "有{C1}个商品每单都亏。"),
    ("3 个商品还没有照片，6 个有。", "没有照片的商品有{C1}个。", "有照片的商品有{C1}个。"),
    ("3 个商品有视频，2 个有素材但还没有视频。", "{C1}个商品有视频。", "{C1}个商品还没有视频。"),
    ("今天要联系 2 位达人：发邀请 2 个。", "今天有{C1}位达人待联系，{C2}位要发邀请。", "已经联系了{C1}位达人。"),
    ("5 件事要处理：对账 3 件，应收 2 件。", "有{C1}件事需要处理，应收{C3}件。", "对账有{C3}件。"),
    ("和「保温杯，3 个」有关的搜索词有 5 个，2 个需要处理。", "有关的搜索词有{C1}个，{C2}个需要处理。", "{C1}个有关的搜索词需要处理。")])
def test_counts_of_other_conclusions(headline, right, wrong):
    seen = _head(headline)
    assert chat_agent.problems(right, seen, RULES) == []
    assert "个数只能照抄" in chat_agent.problems(wrong, seen, RULES)[0]


def test_two_reports_that_count_the_same():
    seen = _head("和「A」有关的达人有 5 个，3 个需要处理。", "和「B」有关的达人有 2 个，1 个需要处理。")
    assert "看不出你说的是哪一份" in chat_agent.problems("{C2}个需要处理。", seen, RULES)[0]


def test_every_count_the_app_offers_can_be_used_as_it_is_offered(client):
    offered = 0
    for topic in chat_facts.TOPICS:
        for about in ("", "瑜伽垫", "yoga"):
            seen = _seen(topic, about)
            for figure in [f for c, f in seen.figures.items() if c[0] == "C"]:
                offered += 1
                assert not [p for p in chat_agent.problems(figure["said"] + "。", seen, RULES)
                            if "个数" in p], (topic, figure)
    assert offered > 5


def test_the_count_reaches_the_page(client, use):
    fake = use(LOOK, _say("有3个搜索词需要处理。"), _say("有{C1}个搜索词需要处理。"))
    answer = _last(_ask(client))["answer"]
    head = answer["topics"][0]["headline"]
    assert "（在 {C1}" in fake.asked[2][1] and "照抄程序给的写法" in fake.asked[0][0]
    assert re.search(r"\d+", _text(answer)).group(0) == re.match(r"\d+", head).group(0)


@pytest.mark.parametrize("others", ["未列出的", "没列出的", "没有列出的", "没有显示的", "未被列出的"])
def test_those_not_listed_are_not_the_last_one_named(others):
    seen = _head(CREATORS, things=FOUR)
    seen.items["N4"][1]["figures"].append(chat_facts._figure("利润（未含广告费）", "US$90.00", earns=True))
    text = "有{C1}个达人需要处理。{N4}佣金过高，建议降佣金。注意：" + others + "达人%s，利润没有扣广告费。"
    assert chat_agent.problems(text % "也可能在亏钱", seen, RULES) == []
    assert "你看不全" in chat_agent.problems(text % "都在赚钱", seen, RULES)[0]


# ---- 9. what the provider says when it refuses ----------------------------------------------
FREE = ("Error code: 403 - {'error': {'message': 'Free quota exhausted. To continue accessing the model "
        "on a paid basis, please add funds or disable the \"use free tier only\" mode in the management "
        "console.', 'type': 'insufficient_quota'}}")


@pytest.mark.parametrize("error, says", [
    (FREE, "免费额度用完了"), ("403 AllocationQuota.FreeTierOnly", "免费额度用完了"),
    ("400 Arrearage: Access denied, please make sure your account is in good standing.", "欠费"),
    ("401 invalid_api_key: Incorrect API key provided.", "不认这个密钥"),
    ("403 Model.AccessDenied: Model access denied.", "没有使用这个模型的权限"),
    ("404 model_not_found", "没有这个模型"), ("BudgetLimitExceeded", "预算用完"),
    ("400 data_inspection_failed", "内容审查"),
    ("429 insufficient_quota: You exceeded your current quota", "请求太多"),
    ("429 limit_requests", "请求太多")])
def test_alibabas_refusals_in_plain_words(client, use, error, says):
    use(RuntimeError(error))
    turn = _last(_ask(client))
    assert says in turn["error"] and "模型没有回答" in turn["error"]
    assert not re.search("Error|quota|denied|exceeded", turn["error"], re.I)


def test_a_refusal_after_looking_leaves_the_report(client, use):
    use(LOOK, RuntimeError(FREE))
    answer = _last(_ask(client))["answer"]
    assert "免费额度用完了" in answer["note"] and "程序自己的结论" in answer["note"]
    assert answer["topics"][0]["items"]


def test_an_unknown_error_stays_as_it_is_without_a_key(client, use):
    use(RuntimeError(f"Connection reset, {OWN}"))
    error = _last(_ask(client))["error"]
    assert "Connection reset" in error and OWN not in error


def test_another_provider_keeps_its_own_words():
    name = next(n for n in ("deepseek-v4-pro", "claude-opus-4-8") if config.provider_for(n) != "qwen")
    assert acq_writer._refusal(name, FREE) is None and acq_writer._refusal("qwen-plus", FREE)


def test_the_page_can_link_what_a_refusal_names(client):
    outside = _home(client)["outside"]
    assert outside == model_keys.pages() and set(outside) == {"免费额度", "充值"}
    names, told = _home(client)["names"], json.dumps(acq_costs.load_yaml("model_keys"), ensure_ascii=False)
    assert not set(outside) & set(names) and "「设置」" in told and "设置" in names
    with open(os.path.join(ROOT, "frontend", "js", "views", "chat.js"), encoding="utf-8") as fh:
        page = fh.read()
    assert "linked(turn.error" in page and "linked(answer.note)" in page
    assert 'target="_blank" rel="noopener"' in page


@pytest.mark.parametrize("broken", [
    {"says": ["x"]}, {"says": ["x"], "tell": "请充值", "link": {"充值": "https://x.example"}},
    {"says": ["x"], "tell": "「充值」", "link": {"充值": "http://x.example"}}])
def test_a_broken_refusal_stops_the_start(monkeypatch, broken):
    pack = json.loads(json.dumps(model_keys.pack()))
    pack["providers"]["qwen"]["refusals"] = [broken]
    monkeypatch.setattr(model_keys, "pack", lambda: pack)
    with pytest.raises(acq_costs.PackError):
        model_keys.validate_pack()
