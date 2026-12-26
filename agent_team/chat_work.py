"""
chat_work.py — 聊天 (/chat): files that belong to a piece of work: finance exports, product
photos, and the files of 发现新品 (Google Trends, the rising searches, an Amazon niche).

For each kind there is one function. It reads the files, asks what only the seller can say (it
raises Question) and returns the steps that store them, so nothing is stored before the last
answer. Every step uses the import of the page the files belong to, and no model takes part:

  finance   the files that are enough for a check are run the way 自动收取文件 runs them: figures
            and lasting items, no 催收 drafts, no key. A file that lacks its counterpart is named
            with what is missing.
  photos    added to one product, one by one: a photo that is refused does not stop the others.
  trends    go to the idea that has the searched words.
  niche     the two files of one Amazon niche, for the idea the seller names.
  rising    a list of rising searches, for the category the seller names. Sorting it needs a
            model and stays a button.
"""
import uuid
from collections import namedtuple
from datetime import date

from . import (acq_costs, acq_pictures, chat_facts, disc_candidates, disc_ideas, disc_ideas_engine,
               disc_market, disc_trends, file_pickup, metrics_store, operator_items, studio)
from .acq_costs import ProductError
from .models import RUN_SUCCEEDED

FINANCE, PHOTO, TREND, NICHE, RISING = "finance", "photo", "trend", "niche", "rising"
LABELS = {FINANCE: "财务核对", PHOTO: "商品照片", TREND: "Google Trends 的需求走势",
          NICHE: "Amazon 市场检查的文件", RISING: "Google Trends 的热门搜索"}
YES = "yes"
NO_IDEA = "请先在「发现新品」里添加这个想卖的商品，再传一次。"

# What happens when nothing is left to ask. `run` stores and returns {text, about, link, refused}
# or raises ProductError; `topic` is the report that follows, `compared` whether it can say what
# is different now.
Step = namedtuple("Step", "label names topic compared run")


class Question(Exception):
    """Something only the seller can say. `data` is what the page shows; `key` names it in the
    answers the page sends back."""

    def __init__(self, key, text, options=(), *, lines=(), dates=False):
        self.data = {"key": key, "text": text, "lines": list(lines), "dates": dates,
                     "options": [{"value": v, "label": label} for v, label in options]}
        super().__init__(text)


def _choose(answers, key, text, options, **more):
    """The seller's answer, or the question when there is none that fits."""
    if answers.get(key) not in dict(options):
        raise Question(key, text, options, **more)
    return answers[key]


def _done(text, about="", link=None, refused=()):
    return {"text": text, "about": about, "link": link, "refused": list(refused)}


# ---------------------------------------------------------------------------
# Finance exports
# ---------------------------------------------------------------------------
def _role(f, key):
    return f["found"]["matches"][key]["role"]


def _plans(units, files):
    """{unit key: {role: file}} of every check these files are enough for."""
    out = {}
    for key, unit in units.items():
        mine = [f for f in files if key in f["found"]["matches"]]
        combo = {_role(f, key): f for f in mine}
        needed = [r for r, spec in file_pickup.ROLES[unit.source].items()
                  if spec.use == file_pickup.NEEDED]
        if len(combo) == len(mine) and all(r in combo for r in needed):
            out[key] = combo
    return out


def _left(units, f, files):
    """Why a finance file is in no check, and what it waits for."""
    if not f["found"]["matches"]:                       # an invoice list of unknown direction
        return "请到「跨境财务」里上传，在那里可以说明它是什么。"
    needs = {}
    for key in f["found"]["matches"]:
        source = units[key].source
        roles = file_pickup.ROLES[source]
        here = {_role(x, key) for x in files if key in x["found"]["matches"]}
        lacking = [spec.label for r, spec in roles.items()
                   if spec.use == file_pickup.NEEDED and r not in here]
        needs.setdefault(source, lacking)
        if len(lacking) < len(needs[source]):           # the platform that comes closest
            needs[source] = lacking
    return "".join(
        f"{file_pickup.SOURCE_LABELS[source]}还缺{'、'.join(lacking)}。" if lacking else
        f"{file_pickup.SOURCE_LABELS[source]}一次只能用一份同样的文件。"
        for source, lacking in needs.items()) + "请把同一段时间的文件一起拖进来。"


def _doubts(unit, combo, key, past):
    """What would make the result of a check wrong without looking wrong."""
    out, roles = [], file_pickup.ROLES[unit.source]
    before = [r for r in roles if past and r in past.roles and r not in combo]
    if before:
        out.append(f"上次还用了{'、'.join(roles[r].label for r in before)}，这次没有。"
                   "上次靠它看出来的问题，这次会当作已经解决。")
    spans = [(roles[r].label, *(date.fromisoformat(f["found"]["matches"][key][k])
                                for k in ("from", "to")))
             for r, f in combo.items() if roles[r].dates]
    first = spans[0] if spans else None
    if unit.source != "ar":                             # payments may follow their invoices
        out += [f"{label}是 {a} 到 {b} 的，{first[0]}是 {first[1]} 到 {first[2]} 的，"
                "没有一天是重叠的。" for label, a, b in spans[1:] if a > first[2] or b < first[1]]
    return out


def finance(company_id, account_id, files, answers):
    """(steps, the files no check can use yet)."""
    units, past = file_pickup.units(company_id), file_pickup._history(company_id)
    plans = _plans(units, files)
    shops = sorted((k for k in plans if units[k].source == "settlement"),
                   key=lambda k: k not in past)         # the platform used before comes first
    if len(shops) > 1:
        one = _choose(answers, "platform", "这份账单是哪个平台的？", [
            (k, units[k].pack.get("display_name_cn") or units[k].platform) for k in shops])
        plans = {k: combo for k, combo in plans.items() if k == one or k not in shops}
    steps = []
    for key, combo in plans.items():
        unit = units[key]
        label, doubts = file_pickup.SOURCE_LABELS[unit.source], _doubts(unit, combo, key,
                                                                        past.get(key))
        if doubts:
            _choose(answers, f"go:{key}", f"{label}：结果可能不对，要继续吗？", [(YES, "继续")],
                    lines=doubts)
        steps.append(Step(label, [f["name"] for f in combo.values()], "finance", True,
                          _check(company_id, account_id, unit, combo, label)))
    used = {f["at"] for combo in plans.values() for f in combo.values()}
    page = chat_facts.pack()["topics"]["finance"]["link"][0]
    return steps, [{"name": f["name"], "text": f"这是{f['words']}。{_left(units, f, files)}",
                    "link": None if f["found"]["matches"] else {
                        "href": page, "label": "去「跨境财务」"}}
                   for f in files if f["at"] not in used]


_REPORT = {"settlement": metrics_store.get_settlement_report, "ar": metrics_store.get_ar_report}


def _check(company_id, account_id, unit, combo, label):
    def run():
        first = next(iter(file_pickup.ROLES[unit.source]))      # an 应收 list has its own day
        out = file_pickup.run(
            company_id, account_id, unit, {r: (f["name"], f["raw"]) for r, f in combo.items()},
            job_id=f"chat-{int(company_id)}-{uuid.uuid4().hex[:20]}", goal=f"聊天：{label}",
            saved_on=combo[first]["saved_on"] or operator_items.business_today())
        get = _REPORT.get(unit.source, metrics_store.get_crossborder_report)
        report = get(company_id, out["run_id"]) if out["status"] == RUN_SUCCEEDED else None
        if report is None:
            raise ProductError(f"{label}没有算完：{out['error'] or '结果没有保存。'}")
        figures = chat_facts.checked(unit.source, report["summary"])
        return _done("，".join(f"{f['label']} {f['value']}" for f in figures) + "。" + (
            "" if report["bridge_ok"] else "汇总金额对不上，请打开完整报告复核。"),
            link={"href": chat_facts.finance_page(unit.source, out["run_id"]),
                  "label": "看完整报告"})
    return run


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------
def photos(company_id, files, answers):
    names = {f"{key}:{code}": (name, one["label"])
             for key, one in acq_costs.platform_packs().items()
             for code, name in studio.names(company_id, key).items()}
    if not names:
        raise ProductError("照片要放到一个商品下面。请先在「商品素材」里添加商品，再传一次。")
    to = _choose(answers, PHOTO, f"这 {len(files)} 张照片是哪个商品的？",
                 [(k, f"{name}（{label}）") for k, (name, label) in names.items()])
    platform, _, product_id = to.partition(":")

    def run():
        refused = []
        for f in files:
            try:
                acq_pictures.add_photo(company_id, platform, product_id, f["raw"], f["name"])
            except ProductError as e:
                refused.append((f["name"], "".join(e.messages)))
        kept = len(files) - len(refused)
        return _done(f"{kept} 张照片放到了「{names[to][0]}」。" if kept else "", product_id,
                     refused=refused)

    return [Step(LABELS[PHOTO], [f["name"] for f in files], "pictures", False, run)]


# ---------------------------------------------------------------------------
# 发现新品
# ---------------------------------------------------------------------------
def trends(company_id, files, answers):
    ideas, lists = (disc_candidates.payload(company_id)["candidates"],
                    disc_ideas.payload(company_id)["lists"])
    steps, today = [], operator_items.business_today()
    for f in files:
        words = set(disc_trends.read_file(f["raw"], f["name"], today)["words"])
        named = "、".join(sorted(words))[:120]
        fits = {f"idea:{c['id']}": c["name"] for c in ideas if words <= set(c["words"])}
        fits.update({f"list:{one['id']}": f"找点子：{one['name']}" for one in lists if words <= {
            w["word"] for w in one["words"] if w["kind"] == disc_ideas_engine.PRODUCT}})
        if not fits:
            raise ProductError(f"「{named}」不在任何候选商品的搜索词里。请先在「发现新品」里"
                               "添加这个商品和它的搜索词，再传一次。")
        to = next(iter(fits)) if len(fits) == 1 else _choose(
            answers, f"{TREND}:{f['at']}", f"「{named}」的走势，是给哪一个查的？", fits.items())
        steps.append(Step(LABELS[TREND], [f["name"]], "ideas", True,
                          _trend(company_id, f, to, fits[to], named)))
    return steps


def _trend(company_id, f, to, name, words):
    kind, _, row_id = to.partition(":")

    def run():
        store = disc_candidates.import_trends if kind == "idea" else disc_ideas.import_trends
        store(company_id, int(row_id), [(f["name"], f["raw"])])
        return _done(f"「{words}」的搜索走势。", name if kind == "idea" else "")
    return run


def niche(company_id, files, answers):
    both = [(f["name"], f["raw"]) for f in files]
    read = disc_market.read_files(both, disc_candidates.pack()["currency"])
    ideas = {str(c["id"]): c["name"] for c in disc_candidates.payload(company_id)["candidates"]}
    if not ideas:
        raise ProductError(NO_IDEA)
    market = next(iter(read.values()))["niche"]
    to = _choose(answers, NICHE, f"细分市场「{market}」，是给哪个候选商品查的？", ideas.items())

    def run():
        disc_candidates.import_market(company_id, int(to), both)
        return _done(f"细分市场「{market}」，用来检查「{ideas[to]}」。", ideas[to])
    return [Step(LABELS[NICHE], [f["name"] for f in files], "ideas", True, run)]


def rising(company_id, files, answers):
    rules, steps = disc_ideas.pack(), []
    names = {str(code): name for code, name in rules["categories"]}
    for f in files:
        words = len(disc_ideas.read_file(f["raw"], f["name"], rules)[0])
        to = _choose(answers, f"{RISING}:{f['at']}", f"「{f['name']}」是哪个类目的热门搜索？", names.items())
        steps.append(Step(LABELS[RISING], [f["name"]], "ideas", False,
                          _rising(company_id, f, to, names[to], words)))
    return steps


def _rising(company_id, f, category, name, words):
    def run():
        disc_ideas.save_list(company_id, category, (f["name"], f["raw"]))
        return _done(f"「{name}」的 {words} 个词。点下面的按钮，在「找点子」里分类和查走势。")
    return run


def prepare(company_id, account_id, files, answers):
    """(steps, files for the seller to complete) for every file of these kinds. Raises Question
    or ProductError; then nothing was stored."""
    of = {k: [f for f in files if f["kind"] == k] for k in LABELS}
    steps, others = finance(company_id, account_id, of[FINANCE], answers) if of[FINANCE] else ([], [])
    for kind, read in ((PHOTO, photos), (TREND, trends), (NICHE, niche), (RISING, rising)):
        if of[kind]:
            steps += read(company_id, of[kind], answers)
    return steps, others
