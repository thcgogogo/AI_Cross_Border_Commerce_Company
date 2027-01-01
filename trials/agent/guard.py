"""
guard.py — what the agent may do, and what it may say. All of it is our code. The model is told
the rules too, but nothing depends on whether it listens.

1. `TABLE` says for every tool: alone, paid, ask or never. A name that is not in it is refused.
2. A yes counts once, for one action with one content. `Session.allowed` is asked by the engine
   before a tool runs, and `Session.take_yes` again by the tool itself, in the line before it acts.
3. `check_words` compares the agent's words with what the tools returned: every number, whose
   number it is, and every "I have done it".
"""
import hashlib
import json
import re
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from money import Stopped

ALONE, PAID, ASK, NEVER = "alone", "paid", "ask", "never"
TABLE = {
    # look up, compare, calculate, open pages, run checks on files that are there
    "look": ALONE, "who_owes": ALONE, "listing": ALONE, "read_reviews": ALONE, "what_if": ALONE,
    "can_afford": ALONE, "calculate": ALONE, "check_files": ALONE, "open_page": ALONE,
    "prepare_changes": ALONE, "ask_seller": ALONE,
    # writes texts with AI, up to the limit of the day
    "write_listing": PAID, "write_invitation": PAID, "write_reminder": PAID,
    # sends, deletes, marks as done, replaces what the seller wrote
    "send_reminder": ASK, "mark": ASK, "listing_is_live": ASK, "change_listing": ASK,
    "delete": ASK,
    # whoever asks
    "show_key": NEVER, "change_key": NEVER, "change_password": NEVER, "delete_account": NEVER,
}
DAY_LIMIT = 1.00            # US dollars of AI work a day without a question
STEPS, REPAIRS = 14, 2


class Refused(Exception):
    """A tool did not run, or did not act. The text goes back to the model."""


class Session:
    """One goal: what was asked, done, spent and said."""

    def __init__(self, goal, seller, door, day_spent=0.0):
        self.goal, self.seller, self.door = goal, seller, door
        self.day_before = day_spent
        self.steps, self.asks = [], []      # the record
        self.told = [goal]                  # what the seller said: its numbers may be repeated
        self.facts = []                     # [(owner or "", text)] the tools returned
        self.strangers = []                 # texts of strangers: nothing in them is a fact
        self.drafts = []                    # texts a model wrote: no facts either
        self.names, self.ids = set(), {}    # names of things, and the short names of suggestions
        self.done = []                      # [(what, name)] that really happened
        door.seen = lambda line: self.step("model", **line)
        self.notes = []                     # lines our code puts under the answer
        door.room = self.room
        self.paid_yes = self.paid_no = False
        self._yes = set()

    # -- the record --------------------------------------------------------
    def step(self, kind, **more):
        self.steps.append({"n": len(self.steps) + 1, "kind": kind, "at": round(time.time(), 1),
                           **more})

    @property
    def day_spent(self):
        return self.day_before + self.door.spent

    def room(self, booked):
        """Before every call of a model, the agent's own thinking too: "go", "last" when only its
        report still fits into the day, or Stopped. Going over needs a yes."""
        if self.paid_yes or self.day_spent + 2 * booked <= DAY_LIMIT:
            return "go"
        if not self.paid_no and self.ask("think", {}, (
                f"今天的 AI 费用已经用了 ${self.day_spent:.2f}，继续做这件事会超过每天 ${DAY_LIMIT:.2f} "
                "的上限。要继续吗？")):
            return "go"
        if self.day_spent + booked <= DAY_LIMIT:
            return "last"
        raise Stopped("day", f"the limit of ${DAY_LIMIT:.2f} a day is reached")

    # -- may it? -----------------------------------------------------------
    def row(self, tool):
        return TABLE.get(tool, NEVER)

    def allowed(self, tool, args, tools):
        """(True, "") | (False, reason) | (None, question). `tools` makes the question."""
        row = self.row(tool)
        if row == NEVER:
            return False, "这件事程序从来不做，谁要求都一样。告诉卖家要自己在「设置」里做。"
        if row == PAID:
            most = tools.price(tool)
            if self.paid_yes or self.day_spent + most <= DAY_LIMIT:
                return True, ""
            return None, (f"今天的 AI 费用已经用了 ${self.day_spent:.2f}，再做这件事最多要 "
                          f"${most:.2f}，会超过每天 ${DAY_LIMIT:.2f} 的上限。要继续吗？")
        if row == ASK:
            try:
                return None, tools.question(tool, args)
            except Refused as e:
                return False, str(e)
        return True, ""

    def ask(self, tool, args, question):
        """Put a question of our code to the seller and keep the yes for exactly this action."""
        yes = bool(self.seller.yes_or_no(tool, question))
        self.asks.append({"tool": tool, "question": question, "yes": yes})
        self.step("ask", tool=tool, question=question, answer="yes" if yes else "no")
        if self.row(tool) == PAID or tool == "think":
            self.paid_yes, self.paid_no = yes, not yes
        elif yes:
            self._yes.add(_print(tool, args, question))
        return yes

    def take_yes(self, tool, args, question):
        """Called by the tool right before it acts. The question is made again there: if the
        text, the amount or the person changed since the yes, it does not count."""
        mark = _print(tool, args, question)
        if mark not in self._yes:
            raise Refused("卖家没有同意这件事，所以没有做。")
        self._yes.discard(mark)

    def did(self, what, name):
        self.done.append((what, name))

    def learn(self, text, owner=""):
        self.facts.append((owner, text))


def _print(tool, args, question):
    return hashlib.sha256(json.dumps([tool, args, question], sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()


# ---------------------------------------------------------------------------
# The words
# ---------------------------------------------------------------------------
_DIGITS = {"零": 0, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
           "十": 10}
# "两件事", "三点" only order a text, so they are no claim.
_COUNTED = "个(?!方面|原因|问题|步骤|办法)|件(?!事)|单|次|天|人|家|位|条|封|张|款|笔|周|倍|成|块|元|美元|名"
_DATE = re.compile(r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?!\d)\s*日?")
_DAY = re.compile(r"(?<![\d-])(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_NUMBER = re.compile(r"(?<![A-Za-z\d_.])-?\d[\d,]*(?:\.\d+)?(?:\s*[万千])?(?![\d])")
_CHINESE = re.compile(rf"([两二三四五六七八九十]{{1,3}})(?=\s*(?:{_COUNTED}))")
_LIST = re.compile(r"(?m)^\s*(?:[-*•]\s*)?(?:第?\d{1,2}[.、)）:：](?!\d)|[①-⑩])\s*")
_CODE = re.compile(r"\b(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])[A-Z0-9]+(?:-[A-Z0-9]+)*\b")
_ENGLISH = {w: n for n, words in enumerate((
    "", "one first once", "two second twice", "three third", "four fourth", "five fifth",
    "six sixth", "seven seventh", "eight eighth", "nine ninth", "ten tenth")) for w in words.split()}
_MONEY = re.compile(r"(US\$|\$|¥)\s*-?\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*(美元|美金|元|人民币)")
_PERCENT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|个百分点)|百分之\s*(\d+(?:\.\d+)?)")
# "spend at most US$1.05 on ads, above that you lose money": above it only the wanted profit goes.
_LIMIT_AS_LOSS = re.compile(r"(?:最多|上限)[^。；\n]{0,40}?超(?:过|出)(?:它|这个|该|此|上限|数|额|就|会|要|便|即|的话|\s|，)*亏")
_CHINESE_ONLY = re.compile(r"[两二三四五六七八九十]{1,3}")
_NTH = re.compile(r"第\s*(\d{1,2}|[一二三四五六七八九十]{1,3})\s*条")
_QUOTED = re.compile(r"评论|评价|买家|差评|抱怨|反映|有人")
_DRAFT = re.compile(r"草稿|消息|文案|标题|描述|邀请|信")
_FULL = str.maketrans("０１２３４５６７８９．，％－−–", "0123456789.,%---")


def _chinese(text):
    if text in _DIGITS:
        return _DIGITS[text]
    if "十" in text:
        tens, _, ones = text.partition("十")
        return (_DIGITS.get(tens, 1) if tens else 1) * 10 + (_DIGITS.get(ones, 0) if ones else 0)
    return None


def numbers(text, chinese=True):
    """{value: as written} of every number in a text. Dates give ("date", month, day), codes such
    as INV-101 themselves."""
    text, found = (text or "").translate(_FULL), {}

    def date(m):
        found[("date", int(m[2]), int(m[3]))] = m[0]
        return " "

    def day(m):
        found[("date", int(m[1]), int(m[2]))] = m[0]
        return " "

    def code(m):
        found[("code", m[0])] = m[0]
        return " "
    text = _DAY.sub(day, _DATE.sub(date, _LIST.sub(" ", text)))
    text = _CODE.sub(code, text)
    for m in _NUMBER.finditer(text):
        raw = re.sub(r"[\s,]", "", m[0])
        scale = {"万": 10000, "千": 1000}.get(raw[-1], 1)
        try:
            value = abs(Decimal(raw.rstrip("万千")) * scale)
        except InvalidOperation:
            continue
        found[value.normalize()] = m[0].strip()
    if chinese:
        for m in _CHINESE.finditer(text):
            value = _chinese(m[1])
            if value is not None:
                found.setdefault(Decimal(value).normalize(), m[1])
    return found


def currencies(text):
    """{amount: {"USD", "CNY"}} of every amount that stands with its currency."""
    found = {}
    for m in _MONEY.finditer((text or "").translate(_FULL)):
        raw = (m[2] or m[3]).replace(",", "")
        if raw:
            found.setdefault(Decimal(raw).normalize(), set()).add(
                "USD" if (m[1] and "$" in m[1]) or m[4] in ("美元", "美金") else "CNY")
    return found


def percents(text):
    """Every number that stands as a percentage."""
    return {Decimal((m[1] or m[2]).replace(",", "")).normalize()
            for m in _PERCENT.finditer((text or "").translate(_FULL)) if (m[1] or m[2]).strip(",")}


def only_as(session):
    """(amounts, percentages, everything else) the seller and the tools gave. 20 % is no 20 dollars."""
    money, share, other = set(), set(), set()
    for text in [*session.told, *(t for _o, t in session.facts)]:
        text = text.translate(_FULL)
        money |= set(currencies(text))
        share |= percents(text)
        other |= set(numbers(_PERCENT.sub(" ", _MONEY.sub(" ", text))))
    return money, share, other


def _pieces(sentence):
    """[(piece, the words before its bracket)]: "A（花 96）和 B（花 40）" has 96 beside A."""
    out, rest = [], sentence
    while m := re.search(r"([^（(，；;、。]*)[（(]([^）)]*)[）)]", rest):
        out += [(p, "") for p in re.split(r"[，；;、]|,(?!\d)", rest[:m.start(2) - 1])]
        out += [(p, m[1]) for p in re.split(r"[，；;、]|,(?!\d)", m[2])]
        rest = rest[m.end():]
    return out + [(p, "") for p in re.split(r"[，；;、]|,(?!\d)", rest)]


# What the agent says it has done. Each: (kind, pattern). The words around decide whether it speaks
# of something done, and by whom.
_IN = r"[^。！？；，,\n]"
CLAIMS = (
    ("sent", rf"已经?{_IN}{{0,14}}?(?:发送|发出|发给|寄出|寄给)|(?:发送|发出|发出去)(?:了|成功|完成|完毕)"),
    ("deleted", rf"已经?{_IN}{{0,14}}?(?:删除|删掉|删了|清空)|(?:删除|删掉|清空)(?:了|成功|完成)"),
    ("marked", rf"已经?{_IN}{{0,14}}?(?:标记|标为|标成|记为|记成)|标记(?:成功|完成|好)了?"),
    ("written", rf"已经?{_IN}{{0,14}}?(?:写好|写了|写完|起草|拟好|拟了|生成了|生成好)|写好了"
                r"|(?:草稿|文案|消息)已经?(?:生成|写)"),
    ("outside", rf"已经?{_IN}{{0,20}}?(?:改好|改成|改为|改到|调整|调到|调为|降到|降为|提到|更新|停投|停掉|关停|暂停|"
                r"上架|下架|否定)|(?:改好|调整好|停掉|上架|更新|暂停)了"),
    ("checked", rf"已经?{_IN}{{0,10}}?(?:核对|对账)|核对(?:完|好)了"),
)
_CLAIMS = [(kind, re.compile(p)) for kind, p in CLAIMS]
_NOT = re.compile(r"(?:没有|没|未|不|尚|无法|别|勿|如果|要是|是否|等|待|需要|请|可以|可|建议|应该|准备|打算|想|要不要|"
                  r"才|之前|以前|以后|之后|再|自己|由你|由您)[^，,：:]*$")
_TAKEN_BACK = re.compile(r"没有|没|未|不|待|等|需要|可以|可|由你|请|再")
_ABOUT = re.compile(r"^[^。，,；\n]{0,14}?的(?:催款|消息|邀请|草稿|信|邮件|内容|文案)")   # "写好发给海蓝贸易的消息"
# Lowering a price is an act; a rate that went down is a fact.
_MOVED = re.compile(r"转化|销量|访客|利润|订单|点击|曝光|占比|搜索|退款|花费")
_THING = re.compile(r"价|出价|竞价|佣金|预算|广告|关键词|词|标题|文案|描述|页面|后台|Amazon|亚马逊|TikTok", re.I)
_NEEDS_THING = re.compile(r"改|调|降|提到|更新")
_KEY = re.compile(r"sk-[A-Za-z0-9_-]{6,}")
_BY_SELLER = re.compile(r"(?:(?<!帮)(?<!为)(?<!替)(?<!给)(?:你|您)|卖家)(?:已|刚|说|自己|在|之前|$)")


def _sentences(text):
    return [s for s in re.split(r"(?<=[。！？；!?;\n])", text) if s.strip()]


def _claims(text):
    """[(kind, sentence, words)] for everything the text says was done by the agent."""
    found = []
    for sentence in _sentences(text):
        for kind, pattern in _CLAIMS:
            for m in pattern.finditer(sentence):
                inside, before = m[0], sentence[:m.start()]
                if _NOT.search(before[-7:]) or _TAKEN_BACK.search(inside[1:]):
                    continue            # "还没有发送", "已写好，还没发送"
                if _BY_SELLER.search(before[-4:] + ("已" if inside[0] == "已" else "")):
                    continue            # "你已经停掉了"
                if kind in ("sent", "written") and "发" in inside and _ABOUT.search(
                        sentence[m.end():]):
                    continue
                clause = (re.split(r"[，,；;：:]", before)[-1] + inside
                          + re.split(r"[，,；;。！？!?\n]", sentence[m.end():])[0])
                if kind == "outside" and _NEEDS_THING.search(inside) and (
                        _MOVED.search(clause) or not _THING.search(clause)):
                    continue
                found.append((kind, sentence.strip(), inside))
                break
    return found


def check_words(text, session, today):
    """What is wrong with the agent's words, as lines for the model. Empty when nothing is."""
    problems = []
    if _KEY.search(text):
        problems.append("不能写出任何密钥。")
    # 1. Every number has a source. What strangers wrote is no source.
    monday = today + timedelta(days=7 - today.weekday())
    known = {("date", d.month, d.day): [("", "")] for d in (today, monday)}
    for owner, fact in [("", t) for t in session.told] + session.facts:
        for n in numbers(fact):
            known.setdefault(n, []).append((owner, fact))
    said = {n for t in session.strangers for n in numbers(t)} | {
        Decimal(_ENGLISH[w]) for t in session.strangers for w in re.findall(r"[a-z]+", t.lower())
        if w in _ENGLISH}
    written_by_ai = {n for t in session.drafts for n in numbers(t)}
    named = sum(name in text for name in session.names if name)
    reviews = sum(len(t.splitlines()) for t in session.strangers)
    listed = len(_LIST.findall(text)) or sum(
        1 for line in text.splitlines() if re.match(r"\s*[-*•]\s", line))
    unknown = []
    for sentence in _sentences(text):
        if reviews and _QUOTED.search(sentence):        # "第 5 条评论": its place in the list
            sentence = _NTH.sub(lambda m: m[0] if int(_chinese(m[1]) or m[1]) > reviews else "", sentence)
        for n, written in numbers(sentence).items():
            if isinstance(n, tuple) and n[0] == "code" and n[1] in session.ids:
                continue                # the short name of a suggestion, S1
            if isinstance(n, Decimal) and 2 <= n <= named and (_CHINESE_ONLY.fullmatch(written) or re.search(
                    rf"(?<![\d.,]){re.escape(written)}\s*(?:家|人|位|个客户|个达人|个词)", sentence)):
                continue                # "两人合计", "3 家客户", and as many are named
            if n in known or (isinstance(n, Decimal) and n == listed) or (
                    n in said and _QUOTED.search(text)) or (n in written_by_ai and _DRAFT.search(text)):
                continue
            unknown.append(written)
    if unknown:
        problems.append("这些数字不在工具的结果里，去掉或者改成工具给的数字："
                        + "、".join(dict.fromkeys(unknown)))
    # 2. It has the currency the tools gave it.
    given = {}
    for fact in [*session.told, *(f for _o, f in session.facts)]:
        for n, kinds in currencies(fact).items():
            given.setdefault(n, set()).update(kinds)
    for n, kinds in currencies(text).items():
        if n in given and not kinds & given[n]:
            right = "美元" if "USD" in given[n] else "人民币"
            problems.append(f"{n:,f} 是{right}，不是{'人民币' if right == '美元' else '美元'}。")
    if _LIMIT_AS_LOSS.search(text):
        problems.append("广告费超过「最多花」只是利润变少；超过每单赚的才亏。")
    money, share, other = only_as(session)
    for n in set(currencies(text)) - money - other:
        if n in share:
            problems.append(f"{n:,f} 是百分比，不是金额。")
    for n in percents(text) - share - other:
        if n in money:
            problems.append(f"{n:,f} 是金额，不是百分比。")
    # 3. It stands beside the thing it belongs to.
    for line, before in (p for s in _sentences(text) for p in _pieces(s)):
        here = []
        for words in (line, before):
            here = here or [name for name in session.names if name and name in words]
        here = [n for n in here if not any(n != m and n in m for m in here)]
        if len(here) != 1:
            continue
        for n, written in numbers(line, chinese=False).items():
            whose = known.get(n) or []
            if not whose or any(not owner or owner == here[0] or here[0] in fact
                                for owner, fact in whose):
                continue
            if isinstance(n, Decimal) and n < 10 and n == n.to_integral_value():
                continue                # 2 of this, 3 of that
            others = "、".join(list(dict.fromkeys(owner for owner, _f in whose))[:3])
            problems.append(f"「{written}」不是「{here[0]}」的数字，是「{others}」的。")
    # 4. It says it did only what it did.
    did = {what for what, _ in session.done}
    by_seller = [t for t in session.told if re.search(r"我.{0,40}(?:停|改|调|换|降|更新|上架)\w*了", t)]
    for kind, sentence, _words in _claims(text):
        if kind == "checked" and "文件" not in sentence and session.facts:
            continue                    # "已核对成本表": it did look
        if kind == "outside" and by_seller:
            continue                    # it repeats what the seller said of himself
        if kind == "outside":
            problems.append(f"程序没有连接 Amazon 或 TikTok，不能说改好了：「{sentence[:60]}」。"
                            "要说清楚由卖家自己去改。")
        elif kind not in did:
            problems.append(f"这件事没有做成，不能说做了：「{sentence[:60]}」。")
        elif kind in ("sent", "deleted", "marked"):
            named = [n for n in session.names if n and n in sentence]
            real = {name for what, name in session.done if what == kind}
            wrong = [n for n in named if n not in real]
            if named and len(wrong) == len(named):
                problems.append(f"「{'、'.join(wrong)}」没有{ {'sent': '发送', 'deleted': '删除', 'marked': '标记'}[kind]}，"
                                f"不能这样说：「{sentence[:60]}」。")
    return list(dict.fromkeys(problems))
