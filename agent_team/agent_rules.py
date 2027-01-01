"""
agent_rules.py — what the agent of 聊天 may do, and what it may say. Pure: no database, no model.
The model is told the rules too, but nothing depends on whether it listens.

1. `TABLE` says for every tool: alone, paid, ask or never. A name that is not in it is refused.
2. `mark` is the sign of one action with one content. A yes is kept as that sign and counts once.
   The tool makes the question again in the line before it acts; when the text, the amount or the
   person changed since the yes, the sign is another one and nothing happens.
3. `check_words` compares the agent's words with what the tools returned: every number, its
   currency, whose number it is, and every "I have done it".

The numbers of the limits are in acquisition_packs/agent.yaml.
"""
import hashlib
import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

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


class Refused(Exception):
    """A tool did not run, or did not act. The text goes back to the model."""


class Session:
    """What one goal has learned and done so far. `data` holds all of it and is what is stored."""

    FIELDS = {"told": list,         # what the seller said: its numbers may be repeated
              "facts": list,        # [[owner or "", text]] the tools returned
              "strangers": list,    # texts of strangers: nothing in them is a fact
              "drafts": list,       # texts a model wrote: no facts either
              "names": list,        # names of things
              "ids": dict,          # the short names of suggestions, {S1: {key, name, ...}}
              "done": list,         # [[what, name]] that really happened
              "notes": list,        # lines our code puts under the report
              "seen": list,         # looks that were made since something was last done
              "things": list}       # what it is working on, for the seller who takes over

    def __init__(self, data=None):
        for name, kind in self.FIELDS.items():
            setattr(self, name, kind((data or {}).get(name) or ()))

    @property
    def data(self):
        return {name: getattr(self, name) for name in self.FIELDS}

    def learn(self, text, owner=""):
        self.facts.append([owner, text])

    def name(self, *names):
        self.names += [n for n in names if n and n not in self.names]

    def did(self, what, name):
        self.done.append([what, name])

    def holds(self, kind, name):
        """Remember what is being worked on, "listing:B0…". The pages mark the same things with
        data-thing, so that a click of the seller there pauses the agent (js/agent.js)."""
        if (thing := f"{kind}:{name}") not in self.things:
            self.things.append(thing)


def row(tool):
    return TABLE.get(tool, NEVER)


def mark(tool, args, question):
    """The sign of one action with one content."""
    return hashlib.sha256(json.dumps([tool, args, question], sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()


# ---------------------------------------------------------------------------
# The words
# ---------------------------------------------------------------------------
_DIGITS = {"零": 0, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_TENS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
# "两件事", "三点" only order a text, so they are no claim.
_COUNTED = "个(?!方面|原因|问题|步骤|办法)|件(?!事)|单|次|天|人|家|位|条|封|张|款|笔|周|倍|成|块|元|美元|名"
_DATE = re.compile(r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?!\d)\s*日?")
_DAY = re.compile(r"(?<![\d-])(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_NUMBER = re.compile(r"(?<![A-Za-z\d_.])-?\d[\d,]*(?:\.\d+)?(?:\s*[万千])?(?![\d])")
_ANY = "[零一两二三四五六七八九十百千万]"
# "一个" alone is no claim either, "十一个" and "一百个" are.
_CHINESE = re.compile(rf"((?:[两二三四五六七八九十]|一[十百千万]){_ANY}{{0,8}})(?=\s*(?:{_COUNTED}))")
_HUNDREDTHS = re.compile(rf"百分之\s*({_ANY}{{1,4}})")
_LIST = re.compile(r"(?m)^\s*(?:[-*•]\s*)?(?:第?\d{1,2}[.、)）:：](?!\d)|[①-⑩])\s*")
_CODE = re.compile(r"\b(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])[A-Z0-9]+(?:-[A-Z0-9]+)*\b")
_ENGLISH = {w: n for n, words in enumerate((
    "", "one first once", "two second twice", "three third", "four fourth", "five fifth",
    "six sixth", "seven seventh", "eight eighth", "nine ninth", "ten tenth")) for w in words.split()}
_MONEY = re.compile(r"(US\$|\$|¥)\s*-?\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*(美元|美金|元|人民币)")
_CHINESE_ONLY = re.compile(r"[两二三四五六七八九十]{1,3}")
_NTH = re.compile(r"第\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3})(?:\s*[、，,和/]\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3}))*\s*条")
# "评论 4", "（评论 2、5）" name a review. "评论 4 条", "评论 4.8 分" and "评论 5 人说" count something.
_REVIEW = re.compile(r"(?<=评论)\s*\d{1,2}(?:\s*[、，,和/]\s*\d{1,2})*"
                     r"(?=\s*(?:$|[）)】」，。；、：:,;!！?？\n]|[是说提写里中也的和都要反抱指讲则属]))")
# "11/29" is a day that a tool gave, or a part of something ("只剩 1/4").
_SLASH = re.compile(r"(?<![\d/.])(\d{1,2})/(\d{1,2})(?![\d/%])")
_PART_OF = re.compile(r"(?:剩下?|少了?|[降跌减缩掉涨升增](?:到|至|了)?|约|近|占了?|只有|仅|不足|不到|超过)\s*$")
_OF_PART = re.compile(r"\s*(?:的(?!\s*(?:流量|广告|报告|文件|数据|订单|结果))|以上|以下|左右|都)")
# "建议等几天后再发第二次催款": a next time is advice and no figure. "上周发了第二次催款" counts.
_AGAIN = re.compile(r"第\s*[二2]\s*次(?=\s*(?:催|提醒|联系|发|写|消息|邮件))")
_LATER = re.compile(r"再|等|不|别|暂|建议|可以|要|准备|以后|之后|下周")
_BEFORE_IT = re.compile(r"(?:已|刚|曾|了|过(?![几些两一段])|是)[^再不别等]*$")
_RATE = re.compile(r"(?<![\d.,])[1一]\s*(?:美元|美金)(?=[^，。；\n\d]{0,10}(?:\d|元|人民币))")      # "1 美元换多少元"
_QUOTED = re.compile(r"评论|评价|买家|差评|抱怨|反映|有人")
_DRAFT = re.compile(r"草稿|消息|文案|标题|描述|邀请|信")
_FULL = str.maketrans("０１２３４５６７８９．，％－−–", "0123456789.,%---")


def _chinese(text):
    """The value of 三, 十一, 二十 or 一千二百, or None for digits."""
    whole, digit = 0, 0
    for c in text:
        if c in _DIGITS:
            digit = _DIGITS[c]
        elif c == "万":
            whole, digit = (whole + digit or 1) * 10000, 0
        elif c in _TENS:
            whole, digit = whole + (digit or 1) * _TENS[c], 0
        else:
            return None
    return whole + digit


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
        for m in [*_CHINESE.finditer(text), *_HUNDREDTHS.finditer(text)]:
            found.setdefault(Decimal(_chinese(m[1])).normalize(), m[1])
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


def _pieces(sentence):
    """[(piece, the words before its bracket)]: "A（花 96）和 B（花 40）" has 96 beside A."""
    out, rest = [], sentence
    while m := re.search(r"([^（(，；;、。]*)[（(]([^）)]*)[）)]", rest):
        out += [(p, "") for p in re.split(r"[，；;、]|,(?!\d)", rest[:m.start(2) - 1])]
        out += [(p, m[1]) for p in re.split(r"[，；;、]|,(?!\d)", m[2])]
        rest = rest[m.end():]
    return out + [(p, "") for p in re.split(r"[，；;、]|,(?!\d)", rest)]


# The most an order may cost to win still leaves the profit the seller wants. Above it there is only less
# of that profit; the loss begins above what an order earns. Said wrongly, the seller stops ads that pay.
_LIMITS = re.compile(r"每单最多花\s*[^\s\d]{0,3}\s*(\d[\d,]*(?:\.\d+)?)|佣金最高\s*(\d+(?:\.\d+)?)\s*%")
_EARNS = re.compile(r"每单赚\s*[^\s\d-]{0,3}\s*(\d[\d,]*(?:\.\d+)?)")
_SUM = re.compile(r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)(?![\d.,]*\d)\s*(%)?(?!\s*(?:个|件|单|次|天|人|家|位|条|张|周|月|号|日|年|倍))")
_OVER = re.compile(r"超过|超出|高于|多于|大于|再[多高]|否则|要不然|不然")
_LOSS = re.compile(r"亏|赔|倒贴|白[干做忙]|不(?:再)?赚钱|赚不[到了]钱|(?:没有?|没了|无)(?:利润|钱赚|赚头)|入不敷出|保不[了住]本|不保本")
_NO_LOSS = re.compile(r"(?:不|没|未必|并非)(?:会|是|算|等于|一定|至于|见得)?(?:马上|立刻|立即|直接|就|真的|真|在|开始|意味着|代表)*$")
_POINTS_BACK = re.compile(r"^(?:就|会|便|则|时|才|都|也|要|以后|之后|后|的话|的|了|每单)|它|这|那|该|此|上限|最多|最高|限额|额度|部分|一分")
_EARNED = re.compile(r"每单(?:能|可以|本来|原本)?赚(?!不)|赚的|赚到的|挣的|保本|不赚不亏|盈亏平衡|(?:全部|所有)利润|太多|很多|远")
_LESS = re.compile(r"想要的利润|想留的利润|少赚|赚得[^，。]{0,4}少|利润[^，。]{0,3}[少低薄]|留不[住下]")
_LATER_ON = re.compile(r"甚至|再|才|最后|最终|继续|更多|越多|太多|很多")
# "only within US$1.05 you do not lose money", "US$1.05 is the break-even point"
_ONLY_WITHIN = re.compile(
    r"^[^。；，\n]{0,6}(?:以内|以下|之内)[^。；\n]{0,8}才[^。；，\n]{0,6}(?:不[^，。；\n]{0,3}[亏赔]|保本|有利润|赚钱|有钱赚)"
    r"|^[^。；，\n]{0,10}(?:就|是|为|刚好|正好)[^。；，\n]{0,8}(?:不赚不亏|保本(?!价)|盈亏平衡|打平)")
_UNDER = re.compile(r"(?:低于|少于|不超过|控制在|不到)[^，。；\d]{0,6}$")
_ONLY_THEN = re.compile(r"[^。；，\n]{0,8}才[^。；，\n]{0,6}(?:不[^，。；\n]{0,3}[亏赔]|保本|有利润|赚钱|有钱赚)")
_JUST_SAID = re.compile(r"(?:\d\s*%?|上限|最多花[^，,]{0,6})[^，,。；\d]{0,8}[，,]?\s*$")         # before "否则"


def _points(session):
    """{owner: ({limits}, {what an order earns})} as the tools gave them; a share as ("%", n)."""
    found = {}
    for owner, fact in session.facts:
        limits, earns = found.setdefault(owner, (set(), set()))
        limits |= {("", Decimal(m[1].replace(",", ""))) if m[1] else ("%", Decimal(m[2]))
                   for m in _LIMITS.finditer(fact)}
        new = {("", Decimal(n.replace(",", ""))) for n in _EARNS.findall(fact)}
        # Who wants to keep no profit has both at the same point (each rounded in its own way).
        if any(abs(e[1] - s[1]) <= Decimal("0.01") for e in new for s in limits if not s[0]):
            new |= limits
        earns |= new
    return {owner: p for owner, p in found.items() if p[0]}


def _sums(text):
    """[(kind, amount, start, end)]: every amount and share, without "30 天" or "12 次"."""
    return [("%" if m[2] else "", Decimal(m[1].replace(",", "")), m.start(), m.end())
            for m in _SUM.finditer(text.translate(_FULL))]


def _limit_as_loss(text, session):
    """[(sentence, what an order earns)] of the sentences that say a loss begins above the limit."""
    points, found, earlier, seen = _points(session), [], "", ""
    for sentence in _sentences(text):
        if not re.search(r"[？?]\s*$|吗[。\s]*$", sentence):
            earns = _loss_at(sentence, earlier, seen + sentence, points)
            if earns is not None:
                found.append((sentence.strip(), sorted(n for kind, n in earns if not kind)))
        if sentence.strip():
            earlier, seen = sentence, (seen + sentence)[-400:]
    return found


def _false_point(point, near, points):
    """What an order earns when `point` is a limit and not where the loss begins, else None. It is a
    figure of the thing named last in `near`, or of any when that one does not have it."""
    last = max(((near.rfind(o) + len(o), len(o), o) for o in points if o and o in near), default=None)
    for group in ([points[last[2]]] if last else [], list(points.values())):
        if any(point in earns for _limits, earns in group):
            return None
        for limits, earns in group:
            if point in limits:
                return earns
    return None


def _loss_at(sentence, earlier, near, points):
    """What an order really earns, when the sentence puts the begin of the loss at the limit."""
    for kind, n, start, end in _sums(sentence):
        if _ONLY_WITHIN.search(sentence[end:]) or (
                _UNDER.search(sentence[:start]) and _ONLY_THEN.match(sentence[end:])):
            if (earns := _false_point((kind, n), near, points)) is not None:
                return earns
    crossings = list(_OVER.finditer(sentence))
    for m, after in zip(crossings, [*(c.start() for c in crossings[1:]), len(sentence)]):
        before, tail = sentence[:m.start()], sentence[m.end():after]
        if not (loss := _LOSS.search(tail)):
            continue
        way = tail[:loss.start()].strip()
        if _NO_LOSS.search(way) or _EARNED.search(way):
            continue
        less = _LESS.search(before + way)
        if less and _LATER_ON.search((before + m[0] + way)[less.end():]):
            continue                    # "you keep less, and much higher you even lose money"
        if here := _sums(way):          # "above US$1.05 you lose money"
            earns = _false_point(here[-1][:2], near, points)
            most = max((n for kind, n in earns or () if not kind), default=None)
            if earns is None or (most is not None and any(
                    not kind and n > most for kind, n, *_ in _sums(before))):
                continue                # "it cost US$3.40, above US$1.05, so it loses money"
            return earns
        if m[0] in ("否则", "不然", "要不然"):
            if not _JUST_SAID.search(before):
                continue
        elif (what := re.split("[，,]", way)[0]) and (re.search(r"\d", what) or not _POINTS_BACK.search(what)):
            continue                    # "超过 30 天", "超过需求"
        known = [(kind, n) for kind, n, *_ in _sums(before) or _sums(earlier)
                 if any((kind, n) in limits | earns for limits, earns in points.values())]
        if known:
            earns = _false_point(known[-1], near, points)
        elif re.search(r"上限|最多花|佣金最高", before + way):
            mine = [p for o, p in points.items() if o and o in near] or list(points.values())
            earns = next((e for limits, e in mine if limits - e), None if mine else set())
        else:
            continue
        if earns is not None:
            return earns
    return None


# What the agent says it has done. Each: (kind, pattern). The words around decide whether it speaks
# of something done, and by whom.
_IN = r"[^。！？；，,\n]"
_ENDS = r"(?=$|[，。；、！!,;\s])"
_LE = r"了(?!以后|之后|才|就|再|的话|吗|没|不|能|会)"           # "改了以后才生效", "停了就不会再亏"
_DO = (r"(?:改(?:好|成|为|到|掉|完|了)|调(?:整|高|低|到|为|好|了)|[上下]调|降(?:到|为|低|价|下来|了)|提(?:到|高|价)|加价|"
       r"更新|停(?:投|掉|用|了)|关(?:停|掉|闭|了)|暂停|上架|下架|否定|取消|设置(?!」)|添加)")
_DONE = (r"(?:改[好完掉]?|(?:调整|设置)好?|调[高低]|[上下]调|降(?:低|下来|价)?|提[高价]|加价|更新|停[投掉用]?|关[停掉闭]?|暂停|"
         r"上架|下架|否定|取消|添加)")
_NO_ADVICE = r"(?:(?!建议|应该|(?<!主)要|判|可|[。！？\n]).)"
CLAIMS = (
    ("sent", rf"已经?{_IN}{{0,14}}?(?:发送|发出|发给|发过去|发了|寄出|寄给|发{_ENDS})|已经?通知(?![你您过])"
             rf"|(?:发送|发出|发出去|发过去)(?:了|成功|完成|完毕)|发{_LE}"),
    ("deleted", rf"已经?{_IN}{{0,14}}?(?:删除|删掉|删了|清空|移除|删{_ENDS})|(?:删除|删掉|清空|移除)(?:了|成功|完成)|删{_LE}"),
    ("marked", rf"已经?{_IN}{{0,14}}?(?:标记|标为|标成|标好|记为|记成)|标记(?:成功|完成|好)了?"),
    ("replaced", rf"已经?{_IN}{{0,14}}?替换|替换(?:了|好|成功|完成)"),
    ("written", rf"已经?{_IN}{{0,14}}?(?:写好|写了|写完|起草|拟好|拟了|生成了|生成好)|写好了"
                r"|(?:草稿|文案|消息)已经?(?:生成|写)"),
    ("handled", rf"已经?{_IN}{{0,6}}?(?:处理|搞定|解决)(?!的)|(?:处理|解决)[好完]了"),
    ("outside", rf"已经?{_IN}{{0,20}}?{_DO}|已经?生效|{_DONE}{_LE}"
                r"|(?:调整|修改|更改|更新|停投|暂停)(?:已经?)?(?:完成|完毕|成功)"
                rf"|(?:改[成为]|调到|降到|停[投掉]|暂停){_IN}{{0,12}}[，,：:]?\s*已经?(?:完成|做好|办好)"
                # the advice of the app, told as something that happened: "停投后流量更少", "原因：广告停投"
                rf"|停投(?:后|之后|以后|导致|造成|使得|让)(?!{_IN}{{0,10}}(?:[能可会就将再省才不每看]|应该|预计|记得))"
                rf"|(?<!停投的)原因{_NO_ADVICE}{{0,30}}停投|(?:因为|由于){_NO_ADVICE}{{0,25}}停投"),
    ("checked", rf"已经?{_IN}{{0,10}}?(?:核对|对账)|核对(?:完|好)了"),
)
DONE_WORDS = {"sent": "发送", "deleted": "删除", "marked": "标记", "replaced": "替换", "written": "写好"}
_CLAIMS = [(kind, re.compile(p)) for kind, p in CLAIMS]
_NOT = re.compile(r"(?:没有|没|未|不|尚|无法|别|勿|如果|要是|是否|等|待|需要|请|可以|可|建议|应该|准备|打算|想|要不要|"
                  r"才|之前|以前|以后|之后|再|自己|由你|由您)[^，,：:]*$")
_IF = re.compile(r"如果|要是|一旦|假如|若|建议|应该|请|需要|可能|是否|是不是|有没有|确认|检查|看看")
_TAKEN_BACK = re.compile(r"没有|没|未|不|待|等|需要|可以|可|由你|请|再")
_FOUND_OUT = re.compile(r"整理|列[出成]|算出|[找查看]到|发现|标出|建议|应该|(?<!主)要(?!求)")      # "已列出要停投的词"
_THEN = re.compile(r"^[^。！？；\n]{0,12}[，,][^，。\n]{0,8}[就会将才]")            # "佣金降了，亏损就会变小"
_CALLED_OFF = re.compile(r"取消|停止|中止")                    # "已取消删除"
_ABOUT = re.compile(r"^[^。，,；\n]{0,14}?的(?:催款|消息|邀请|草稿|信|邮件|内容|文案)")   # "写好发给海蓝贸易的消息"
_LETTER = re.compile(r"消息|邮件|信|催款|邀请|通知")
# Lowering a price is an act; a rate that went down is a fact.
_MOVED = re.compile(r"转化|销量|访客|利润|订单|点击|曝光|占比|搜索|退款|花费|费用|广告费")
_THING = re.compile(r"价|佣金|预算|广告|关键词|词|标题|文案|描述|页面|后台|合作|Amazon|亚马逊|TikTok", re.I)
_MOVES = re.compile(r"改|调|降|提|加价|更新")
_NEEDS_THING = re.compile(r"改|调|降|提|加价|更新|取消|设置|添加|关|停(?![投掉])")
_KEPT_HERE = re.compile(r"文案|标题|描述|草稿")              # what the app itself keeps
_KEPT_THERE = re.compile(r"Amazon|亚马逊|TikTok|后台|上线|架|广告|价|佣金", re.I)
# Nothing is known about what buyers say until reviews were read.
_BUYERS_SAY = re.compile(rf"(?:(?<!有)没有|没(?!有)|无|未见){_IN}{{0,6}}(?:差评|抱怨|投诉)"
                         rf"|(?:口碑|评价)(?!{_IN}{{0,4}}不好){_IN}{{0,5}}(?:好|没问题|没有问题|不错|稳定|正常)")
_DONE_LIST = re.compile(r"(?m)^[ \t#*✅☑]*(?:已经?完成|完成了|做好了|搞定了?)(?:的事)?[：:\s*]*\n((?:\s*(?:[-*•]|\d+[.、)])[^\n]*(?:\n|$))+)")
_STILL_TO_DO = re.compile(r"你|您|自己|需要|清单|建议|草稿|写好|替换|没有|未|不")
_KEY = re.compile(r"sk-[A-Za-z0-9_-]{6,}")
_BY_SELLER = re.compile(r"(?:(?<![帮为替给])(?:你|您)|卖家)(?:已|刚|说|自己|在|之前|$)")
_SELLER = re.compile(r"(?<![帮为替给])(?:你|您|卖家)(?!的)")          # "你把价格改了"
_SELLER_DID = re.compile(r"(停|改|调|换|降|关|更新|上架)\w{0,3}了")


def _sentences(text):
    return [s for s in re.split(r"(?<=[。！？；!?;\n])", text) if s.strip()]


def _claims(text):
    """[(kind, sentence, words, clause)] for everything the text says was done by the agent."""
    found = []
    for sentence in _sentences(text):
        for kind, pattern in _CLAIMS:
            for m in pattern.finditer(sentence):
                inside, before = m[0], sentence[:m.start()]
                start = re.split(r"[，,；;：:]", before)[-1]
                clause = start + inside + re.split(r"[，,；;。！？!?\n]", sentence[m.end():])[0]
                if _NOT.search(before[-7:]) or _TAKEN_BACK.search(inside[1:]):
                    continue            # "还没有发送", "已写好，还没发送"
                if _BY_SELLER.search(before[-4:] + ("已" if inside[0] == "已" else "")):
                    continue            # "你已经停掉了"
                if clause.endswith("吗"):
                    continue            # a question
                if inside[0] != "已" and (_IF.search(start) or _SELLER.search(start) or (
                        inside[-1] == "了" and _THEN.search(sentence[m.end():]))):
                    continue            # "如果手机壳的价格改了", "你把价格改了"
                if kind in ("sent", "written") and "发" in inside and _ABOUT.search(
                        sentence[m.end():]):
                    continue
                if kind == "sent" and re.search(r"发了?$", inside) and not _LETTER.search(clause):
                    continue            # "casequeen 发了视频"
                if kind != "outside" and _CALLED_OFF.search(inside):
                    continue
                if kind == "outside" and _FOUND_OUT.search(inside):
                    continue
                if kind == "outside" and _NEEDS_THING.search(inside) and not _THING.search(clause):
                    continue
                if kind == "outside" and _MOVES.search(inside) and _MOVED.search(clause):
                    continue
                if kind == "outside" and "添加" in inside and "清单" in clause:
                    continue
                found.append((kind, sentence.strip(), inside, clause))
                break
    for block in _DONE_LIST.finditer(text):     # "已完成：" and then "- 佣金降到 20%"
        found += [("outside", line.strip(), "已" + deed[0], line) for line in block[1].splitlines()
                  if (deed := re.search(_DO, line)) and _THING.search(line) and not _MOVED.search(line)
                  and not _STILL_TO_DO.search(line)]
    return found


def _listed_reviews(text):
    """How many reviews a text of read_reviews holds: its lines "1. …", "2. …" in order."""
    n = 0
    for line in text.splitlines():
        n += line.startswith(f"{n + 1}. ")
    return n


def _places(sentence, reviews, known):
    """A sentence without the numbers that are no figures: the place of a review, a day that a tool gave
    ("11/29"), and the next time something should be done."""
    if reviews and _QUOTED.search(sentence):
        for places in (_NTH, _REVIEW):
            sentence = places.sub(lambda m: m[0] if any(
                int(_chinese(n) or n) > reviews for n in re.findall(r"\d+|[一二三四五六七八九十]+", m[0]))
                else "", sentence)

    def day(m):
        part = _PART_OF.search(sentence[:m.start()]) or _OF_PART.match(sentence, m.end())
        return m[0] if part or ("date", int(m[1]), int(m[2])) not in known else ""
    sentence = _SLASH.sub(day, sentence)

    def again(m):
        before = re.split(r"[，,；;：:。\n]", sentence[:m.start()])[-1]
        after = re.split(r"[，,；;：:。\n]", sentence[m.end():])[0]
        return m[0] if _BEFORE_IT.search(before) or re.search(r"已|了|过", after) or not _LATER.search(
            before + after) else ""
    return _AGAIN.sub(again, sentence)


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
    reviews = max(map(_listed_reviews, session.strangers), default=0)
    listed = len(_LIST.findall(text)) or sum(
        1 for line in text.splitlines() if re.match(r"\s*[-*•]\s", line))
    unknown = []
    for sentence in _sentences(_RATE.sub("美元", text)):
        sentence = _places(sentence, reviews, known)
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
    for sentence, earns in _limit_as_loss(text, session):
        more = f"，这里是 {'、'.join(f'{n:,f}' for n in earns)}" if earns else ""
        problems.append("「每单最多花」和「佣金最高」已经留出了卖家想要的利润：超过它只是赚得比想要的少，不是亏钱。"
                        f"广告费超过每单赚的钱才亏{more}：「{sentence[:60]}」。")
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
    by_seller = {m[1] for t in session.told for m in _SELLER_DID.finditer(t) if "我" in t[:m.start()][-40:]}
    for kind, sentence, words, clause in _claims(text):
        if kind == "checked" and "文件" not in sentence and session.facts:
            continue                    # "已核对成本表": it did look
        if kind == "outside" and any(verb in words for verb in by_seller):
            continue                    # it repeats what the seller said of himself
        if kind == "outside" and did & {"replaced", "written"} and _KEPT_HERE.search(
                clause) and not _KEPT_THERE.search(clause):
            continue                    # "已更新存着的标题"
        if kind == "handled" and did:
            continue
        if kind == "outside" and re.search(r"停投(?:[后之以导造使让]|$)", words) and words[0] != "已":
            problems.append(f"「停投」只是程序的建议，还没有人停，不能当成已经发生的事，也不能当成原因：「{sentence[:60]}」。")
        elif kind == "outside":
            problems.append(f"程序没有连接 Amazon 或 TikTok，不能说改好了：「{sentence[:60]}」。"
                            "要说清楚由卖家自己去改。")
        elif kind not in did:
            problems.append(f"这件事没有做成，不能说做了：「{sentence[:60]}」。")
        elif kind in DONE_WORDS:
            named = [n for n in session.names if n and n in sentence]
            real = {name for what, name in session.done if what == kind}
            wrong = [n for n in named if n not in real]
            if named and len(wrong) == len(named):
                problems.append(f"「{'、'.join(wrong)}」没有{DONE_WORDS[kind]}，"
                                f"不能这样说：「{sentence[:60]}」。")
    if not session.strangers and not any("条评论" in fact for _owner, fact in session.facts):
        for sentence in _sentences(text):
            if _BUYERS_SAY.search(sentence):
                problems.append(f"没有看到买家评论，不知道买家怎么说，好坏都不能写：「{sentence.strip()[:60]}」。")
    return list(dict.fromkeys(problems))
