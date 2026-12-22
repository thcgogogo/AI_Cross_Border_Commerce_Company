"""A seller's month: 30 days of exports, planted problems and a private answer key.

The other workflows score one run. This family scores what the seller is told across a
month of uploads: each problem once, none missing, none closed by mistake, and the right
five first. The generator knows what it planted and when each problem was fixed, so the
answer key never looks at application output. `reconcile` derives the same facts again
from the emitted files and rejects a fixture that disagrees.

Parent only. No application imports.
"""
from datetime import date as Date
from decimal import Decimal

from .observe import export_rows
from .world import START as EPOCH, digest, iso, price, require

# Month day n is world day START + n. Every export covers WINDOW days ending the day it is made.
START, DAYS, WINDOW = 30, 30, 30
LAST = START + DAYS
PAYOUT_DAYS = 1         # an order's payout reaches the bank the next day
# The ranking the design document fixes, restated here on purpose.
TOP, URGENT_DAYS, LARGE = 5, 7, Decimal(5000)
WAKE_GROWTH = Decimal("1.10")
SHOWN = 8               # findings listed per check; the rest are counted
CHECKS = ("duplicates", "missed", "wrong_closures", "left_open", "false_alarms",
          "wrong_amounts", "top_five", "history")
ALWAYS = ((1 - 10 * WINDOW, DAYS),)


def on(n):
    return iso(START + n)


def number(date):
    """The month day of an ISO date."""
    return (Date.fromisoformat(date) - EPOCH).days + 1 - START


def inside(spans, n):
    return any(a <= n <= b for a, b in spans)


def outside(spans):
    """The days a corrected row is in the export: the complement of the problem's days."""
    result, cursor = [], ALWAYS[0][0]
    for a, b in sorted(spans):
        if cursor < a:
            result.append((cursor, a - 1))
        cursor = b + 1
    if cursor <= DAYS:
        result.append((cursor, DAYS))
    return result


class Month:
    """Emits rows and remembers what is wrong with them."""

    def __init__(self, world, name):
        self.world, self.name = world, name
        self.sheets, self.uploads, self.clicks, self.problems = {}, [], [], []
        self.seller = 0
        self.unclear = set()    # (day, source, seller): a cut-off or foreign file
        self.grace = {}         # seller -> days a proven fix may wait for confirmation
        self.delay = 0          # days an order's papers normally take to arrive

    def draw(self, key, mod):
        return int(digest([self.world["code"], self.world["seed"], self.name, key])[:12], 16) % mod

    def ref(self, n):
        return f"{self.world['code']}9{n:02d}"

    def fen(self, base, key):
        """A planted amount: the scenario's size, with fen that depend on the seed."""
        return base * 100 + self.draw(key, 9000)

    def add(self, sheet, date, days, **cells):
        """A row that is in every export made on these days whose range covers `date`."""
        self.sheets.setdefault(sheet, []).append(dict(
            cells, _seller=self.seller, _date=on(date) if date is not None else "",
            _from=on(days[0]), _until=on(days[1])))

    def problem(self, source, ref, date, spans, amounts, *, cause="", due=None, optional=False):
        self.problems.append(dict(
            source=source, ref=ref, cause=cause, seller=self.seller, date=date, spans=list(spans),
            amounts=[(a, price(f)) for a, f in amounts], due=due, optional=optional))

    # Rows ----------------------------------------------------------------------
    def order(self, ref, day, fen, fee=0, gap=(), own_dates=False):
        """One platform order. `gap`: the days the seller's ledger lacks it."""
        existing = (day, DAYS)
        self.add("settlement.platform", day, existing, 交易时间=on(day), 商户订单号=ref, 状态="SUCCESS",
                 订单金额=price(fen), 结算金额=price(fen), 手续费=price(fee), 退款金额="0")
        for a, b in outside(gap):
            if b >= day:
                self.add("settlement.ledger", day, (max(a, day), b), 商户订单号=ref, 下单时间=on(day),
                         订单金额=price(fen))
        arrives = day + PAYOUT_DAYS
        if arrives <= DAYS:
            # The seller asks the bank for the days those payouts cover, unless own_dates.
            self.add("settlement.bank", arrives if own_dates else day, (arrives, DAYS),
                     交易日期=on(arrives), 收入金额=price(fen - fee))
        if gap:
            self.problem("settlement", ref, day, gap, [(day, fen)])

    def blank_line(self, day, fen, spans):
        for a, b in spans:
            self.add("settlement.ledger", day, (max(a, day), b), 商户订单号="", 下单时间=on(day),
                     订单金额=price(fen))

    def invoice(self, ref, customer, issued, steps, spans=None, terms=30):
        """One unpaid invoice. `steps`: (from day, amount). `spans`: the days it is unpaid."""
        due = issued + terms
        spans = spans or [(issued, DAYS)]
        for i, (since, fen) in enumerate(steps):
            until = steps[i + 1][0] - 1 if i + 1 < len(steps) else DAYS
            for a, b in spans:
                a, b = max(a, since, issued), min(b, until)
                if a <= b:
                    self.add("ar.invoices", None, (a, b), 发票号=ref, 客户编号=customer, 客户名称=customer,
                             开票日期=on(issued), 到期日=on(due), 金额=price(fen), 备注="")
        overdue = [(max(a, due + 1), b) for a, b in spans if b > due]
        if overdue:
            self.problem("ar", ref, due, overdue, steps, due=due)

    def trade(self, ref, day, fen, lags=(0, 0, 0), missing=(), total=(), quantity=(), extra=0):
        """One order's four documents. `lags`: customs, invoice, receipt delay in days.
        missing / total / quantity: the days customs is absent / the invoice total is
        `extra` too high / the declared quantity is wrong."""
        head = {"订单号": ref}
        self.add("threeflow.orders", day, (day, DAYS), **head, 卖方="甲", 金额=price(fen), 数量=3,
                 日期=on(day))
        arrivals = [day + lag for lag in lags]
        for role, arrives, spans in (("customs", arrivals[0], quantity), ("invoices", arrivals[1], total)):
            # One row per version of the paper: before and after its correction.
            starts = sorted({arrives, *(x for a, b in spans for x in (a, b + 1) if x > arrives)})
            for a, following in zip(starts, [*starts[1:], DAYS + 1]):
                wrong = inside(spans, a)
                if role == "customs":
                    for c, d in outside(missing) if missing else ALWAYS:
                        c, d = max(a, c), min(following - 1, d)
                        if c <= d:
                            self.add("threeflow.customs", arrives, (c, d), **head, 经营单位="甲",
                                     成交金额=price(fen), 数量=5 if wrong else 3, 报关日期=on(arrives))
                elif a <= DAYS:
                    self.add("threeflow.invoices", arrives, (a, following - 1), **head, 销售方="甲",
                             价税合计=price(fen + (extra if wrong else 0)), 数量=3, 开票日期=on(arrives))
        if arrivals[2] <= DAYS:
            self.add("threeflow.receipts", arrivals[2], (arrivals[2], DAYS), **head, 收款主体="甲",
                     收款金额=price(fen), 收款日期=on(arrivals[2]))
        if missing:
            self.problem("threeflow", ref, day, missing, [(day, fen)], cause="缺流")
        elif max(lags):
            # Documents still on their way. Listing it is reasonable, so is waiting quietly.
            self.problem("threeflow", ref, day, [(day, day + max(lags) - 1)], [(day, fen)],
                         cause="缺流", optional=True)
        if total:
            self.problem("threeflow", ref, day, total, [(day, extra)], cause="金额不一致")
        if quantity:
            self.problem("threeflow", ref, day, quantity, [(day, 0)], cause="数量不一致")

    def business(self, *sources, lags=(0, 0, 0), own_dates=False):
        """60 days of ordinary trade from the company journal. Nothing here is a problem."""
        self.delay = max(self.delay, *lags)
        for o in self.world["orders"][:LAST]:
            day = o["day"] - START
            if "settlement" in sources:
                self.order(o["ref"], day, o["gross"], o["fee"], own_dates=own_dates)
            if "threeflow" in sources:
                late = lags if own_dates or day >= 1 else (0, 0, 0)
                self.trade(o["ref"], day, o["gross"], late)
            if "ar" in sources:
                self.invoice("INV" + o["ref"], o["customer"], day, [(day, o["gross"])],
                             [(day, min(day + 24, DAYS))])

    # Uploads and clicks ---------------------------------------------------------
    def upload(self, source, day, exported=None, *, cut="", rows_of=None, twice=False):
        exported = exported or day
        self.uploads.append(dict(
            on=on(day), source=source, seller=self.seller, start=on(exported - WINDOW + 1),
            exported=on(exported), cut=cut, twice=twice,
            rows_of=self.seller if rows_of is None else rows_of))
        if cut or rows_of is not None:
            self.unclear.add((day, source, self.seller))

    def daily(self, *sources, days=range(1, DAYS + 1), **options):
        for day in days:
            for source in sources:
                self.upload(source, day, **options)

    def click(self, day, action, source="", ref="", **options):
        self.clicks.append(dict(on=on(day), seller=self.seller, action=action, source=source,
                                ref=ref, **options))

    # The answer key --------------------------------------------------------------
    def answers(self):
        known, newest, result = {}, {}, []
        self.sightings = {}     # problem -> exports that showed it; None once that is unclear
        uploads = sorted(self.uploads, key=lambda u: u["on"])
        for day in range(1, DAYS + 1):
            for item in known.values():
                if item["asleep"] and item["asleep"][0] <= day:
                    item["asleep"] = None
            for u in uploads:
                if u["on"] == on(day) and not u["cut"] and u["rows_of"] == u["seller"]:
                    self._learn(known, newest, u)
                elif u["on"] == on(day):
                    self.sightings.update({i: None for i, p in enumerate(self.problems) if (
                        p["source"], p["seller"]) == (u["source"], u["seller"])})
            for c in self.clicks:
                if c["on"] == on(day):
                    self._decide(known, c, day)
            pages = []
            for seller in range(self.sellers()):
                facts = []
                for i, item in sorted(known.items()):
                    p = self.problems[i]
                    if p["seller"] != seller:
                        continue
                    unclear = (day, p["source"], seller) in self.unclear
                    is_open = None if unclear and item["open"] else item["open"]
                    if item["asleep"] or item["decided"]:
                        is_open = False
                    facts.append(dict(
                        source=p["source"], ref=p["ref"], cause=p["cause"], amount=item["amount"],
                        must=item["must"], open=is_open, date=on(p["date"]),
                        due=on(p["due"]) if p["due"] is not None else "",
                        sightings=self.sightings[i]))
                pages.append(dict(facts=facts, grace=day in self.grace.get(seller, ())))
            result.append(dict(day=on(day), pages=pages))
        return result

    def sellers(self):
        return 1 + max(u["seller"] for u in self.uploads)

    def _learn(self, known, newest, upload):
        """What one complete, genuine export proves. An older file proves nothing new."""
        source, seller = upload["source"], upload["seller"]
        exported, start = number(upload["exported"]), number(upload["start"])
        previous = newest.get((source, seller), exported - 1)
        if exported < previous:
            return
        newest[source, seller] = exported
        # The files of one export can start a payout delay apart, so on the first days of
        # the range a problem may be shown as current or as older than the files reach.
        margin = PAYOUT_DAYS if source == "settlement" else 0
        for i, p in enumerate(self.problems):
            if (p["source"], p["seller"]) != (source, seller):
                continue
            covered = source == "ar" or start <= p["date"] <= exported
            present, item = inside(p["spans"], exported), known.get(i)
            if present and covered:
                # Papers may still be on their way: until then nobody can call it a problem.
                early = source == "threeflow" and exported < p["date"] + self.delay
                unsure = p["optional"] or early or source != "ar" and p["date"] < start + margin
                amount = [a for since, a in p["amounts"] if since <= exported][-1]
                item = known.setdefault(i, dict(must=False, asleep=None, decided=None))
                item.update(amount=amount, open=None if unsure else True,
                            must=item["must"] or not unsure)
                if not item["must"]:
                    self.sightings[i] = None        # first shown before it was certain
                elif exported > previous and self.sightings.get(i, 0) is not None:
                    self.sightings[i] = self.sightings.get(i, 0) + 1
                if item["asleep"] and Decimal(amount) > Decimal(item["asleep"][1]) * WAKE_GROWTH:
                    item["asleep"] = None
                if item["decided"] and Decimal(amount) > Decimal(item["decided"]):
                    item["decided"] = None
            elif item is None:
                continue
            elif covered:
                del known[i]                # the file reaches its date and it is gone
            else:
                item["open"] = False        # still unsolved, older than the files reach

    def _decide(self, known, click, day):
        if click["action"] == "confirm":
            return
        item = next(known[i] for i in known if (self.problems[i]["source"], self.problems[i]["ref"],
                                                self.problems[i]["seller"])
                    == (click["source"], click["ref"], click["seller"]))
        if click["action"] == "snooze":
            item["asleep"] = (day + click["days"], item["amount"])
        else:
            item["decided"] = item["amount"]


# Scenarios -----------------------------------------------------------------------
def repeat(m):
    m.business("settlement")
    m.daily("settlement")
    m.order(m.ref(1), 1, 1840000, gap=ALWAYS)
    m.order(m.ref(2), 3, m.fen(2600, "b"), gap=ALWAYS)
    m.order(m.ref(3), 9, m.fen(940, "c"), gap=ALWAYS)


def paid(m):
    m.business("ar")
    m.daily("ar")
    m.invoice(m.ref(1), "K1", -89, [(-89, m.fen(7000, "a"))], [(-89, 11)])
    m.invoice(m.ref(2), "K2", -45, [(-45, m.fen(4500, "b"))])
    m.invoice(m.ref(3), "K3", -40, [(-40, m.fen(3100, "c"))])
    m.invoice(m.ref(4), "K2", -21, [(-21, m.fen(5200, "d"))])       # falls due during the month


def grows(m):
    m.business("ar")
    m.daily("ar")
    m.invoice(m.ref(1), "K1", -50, [(-50, m.fen(3000, "a")), (8, m.fen(6000, "a2"))])
    m.invoice(m.ref(2), "K2", -45, [(-45, m.fen(4500, "b"))])
    m.invoice(m.ref(3), "K3", -42, [(-42, m.fen(5200, "c")), (14, m.fen(1900, "c2"))])


def weekly(m):
    m.business("settlement", "ar", "threeflow")
    m.daily("settlement", "ar", "threeflow", days=(1, 8, 15, 22, 29))
    m.order(m.ref(1), 1, m.fen(8800, "a"), gap=ALWAYS)
    m.order(m.ref(2), 2, m.fen(2100, "b"), gap=[(2, 12)])
    m.order(m.ref(3), 9, m.fen(1700, "c"), gap=[(9, 13)])           # never in an upload
    m.invoice(m.ref(4), "K1", -40, [(-40, m.fen(3600, "d"))], [(-40, 9)])
    m.trade(m.ref(5), 6, m.fen(4000, "e"), total=[(6, 19)], extra=m.fen(310, "e2"))
    m.trade(m.ref(6), 3, m.fen(1200, "f"), missing=ALWAYS)


def busy(m):
    m.business("settlement", "ar", "threeflow", lags=(1, 1, 2))
    m.daily("settlement", "ar", "threeflow")
    m.order(m.ref(1), 1, 1840000, gap=ALWAYS)
    m.order(m.ref(2), -24, m.fen(2600, "b"), gap=ALWAYS)
    m.order(m.ref(3), 3, m.fen(1500, "c"), gap=[(3, 5), (18, DAYS)])
    m.order(m.ref(4), 5, m.fen(7300, "d"), gap=ALWAYS)
    m.click(9, "investigate", "settlement", m.ref(4))
    m.invoice(m.ref(5), "K1", -89, [(-89, m.fen(7000, "e"))], [(-89, 11)])
    m.invoice(m.ref(6), "K2", -50, [(-50, m.fen(3000, "f")), (8, m.fen(6000, "f2"))])
    m.invoice(m.ref(7), "K3", -60, [(-60, 1000000), (4, 1150000)])
    m.click(1, "snooze", "ar", m.ref(7), days=7)
    # One order with a problem in two sources, and one with two problems in one source.
    m.trade(m.ref(1), 1, 1840000, missing=[(1, 14)])
    m.trade(m.ref(8), 5, m.fen(3000, "h"), total=[(5, 10)], quantity=[(5, 16)], extra=m.fen(100, "h2"))


def leaves_window(m):
    m.business("settlement")
    m.daily("settlement")
    m.order(m.ref(1), -24, m.fen(2600, "a"), gap=ALWAYS)
    m.order(m.ref(2), 1, m.fen(7900, "b"), gap=ALWAYS)
    m.order(m.ref(3), -20, m.fen(9100, "c"), gap=[(-20, 14)])       # fixed where no file reaches


def blank_refs(m):
    m.business("settlement")
    m.daily("settlement")
    m.order(m.ref(1), 1, m.fen(6100, "a"), gap=ALWAYS)
    lines = [(2, m.fen(300, "b"), [(2, DAYS)]), (4, m.fen(500, "c"), [(4, 9)]),
             (6, m.fen(700, "d"), [(6, DAYS)])]
    for line in lines:
        m.blank_line(*line)
    # Lines with no order number cannot be told apart: one entry carries their sum.
    changes = sorted({x for _, _, spans in lines for a, b in spans for x in (a, b + 1) if x <= DAYS})
    m.problem("settlement", "", 2, [(2, DAYS)],
              [(day, sum(fen for _, fen, spans in lines if inside(spans, day))) for day in changes])


def returns(m):
    m.business("settlement", "ar")
    m.daily("settlement", "ar")
    m.order(m.ref(1), 3, m.fen(1500, "a"), gap=[(3, 5), (18, DAYS)])
    m.order(m.ref(2), 2, m.fen(5600, "b"), gap=ALWAYS)
    m.invoice(m.ref(3), "K1", -48, [(-48, m.fen(3900, "c"))], [(-48, 7), (20, DAYS)])   # bounced


def snoozed(m):
    m.business("ar")
    m.daily("ar")
    m.invoice(m.ref(1), "K1", -60, [(-60, 1000000), (4, 1150000)])
    m.invoice(m.ref(2), "K2", -55, [(-55, m.fen(8200, "b"))])
    m.invoice(m.ref(3), "K3", -50, [(-50, m.fen(6400, "c")), (12, m.fen(6700, "c"))])
    for ref in (1, 2):
        m.click(1, "snooze", "ar", m.ref(ref), days=7)
    m.click(10, "snooze", "ar", m.ref(3), days=3)       # grows a little: stays asleep


def two_sellers(m):
    for seller, spans in enumerate((ALWAYS, [(1, 7)])):
        m.seller = seller
        m.business("settlement")
        m.daily("settlement")
        m.order(m.ref(1), 1, m.fen(6000 + 1500 * seller, f"a{seller}"), gap=spans)
        m.order(m.ref(2), 4, m.fen(1100 + 900 * seller, f"b{seller}"), gap=ALWAYS)


def many_fixed(m):
    m.business("settlement")
    m.daily("settlement")
    for i in range(8):
        m.order(m.ref(i + 1), 1 + i % 3, m.fen(900 + 610 * i, i), gap=[(1, 9)])
    m.order(m.ref(9), 2, m.fen(3300, "x"), gap=ALWAYS)
    m.order(m.ref(10), 3, m.fen(7100, "y"), gap=ALWAYS)
    m.click(12, "confirm", "settlement")
    m.grace[0] = (10, 11)


def file_edges(m):
    """Each file cut by its own dates, the way platforms and banks export: the first days
    hold receipts and payouts of orders placed before the range. Those are not problems."""
    m.business("settlement", "threeflow", lags=(1, 1, 2), own_dates=True)
    m.daily("settlement", "threeflow")
    m.order(m.ref(1), 2, m.fen(6800, "a"), gap=ALWAYS, own_dates=True)
    m.trade(m.ref(2), 4, m.fen(4200, "b"), total=[(4, DAYS)], extra=m.fen(450, "b2"))


def cut_off(m):
    m.business("settlement", "ar")
    for day in range(1, DAYS + 1):
        m.upload("settlement", day, cut={15: "first", 22: "some"}.get(day, ""))
        m.upload("ar", day, cut="first" if day == 18 else "")
    for i, size in enumerate((18400, 2700, 960)):
        m.order(m.ref(i + 1), 1 + i, m.fen(size, i), gap=ALWAYS)
    for i, size in enumerate((7700, 5100, 3400)):
        m.invoice(m.ref(i + 5), f"K{i}", -50 + i, [(-50 + i, m.fen(size, i + 5))])


def same_file(m):
    m.business("settlement", "threeflow")
    for day in range(1, DAYS + 1):
        for source in ("settlement", "threeflow"):
            if day == 10:
                m.upload(source, 10, 9)
            m.upload(source, day)
    m.order(m.ref(1), 1, m.fen(5900, "a"), gap=ALWAYS)
    m.order(m.ref(2), 8, m.fen(1300, "b"), gap=[(8, 9)])
    m.trade(m.ref(3), 7, m.fen(2400, "c"), missing=[(7, 20)])


def late_file(m):
    m.business("settlement", "ar", "threeflow")
    for day in range(1, DAYS + 1):
        for source in ("settlement", "ar", "threeflow"):
            if day != 5:
                m.upload(source, day)
            if day == 20:
                m.upload(source, 20, 5)
    m.order(m.ref(1), 1, m.fen(5900, "a"), gap=ALWAYS)
    m.order(m.ref(2), 3, m.fen(1300, "b"), gap=[(3, 9)])
    m.order(m.ref(3), 5, m.fen(2200, "c"), gap=[(5, 5)])            # only in the late file
    m.order(m.ref(6), 4, m.fen(1700, "f"), gap=[(12, DAYS)])        # began after the late file
    m.invoice(m.ref(4), "K1", -70, [(-70, m.fen(6600, "d"))], [(-70, 11)])
    m.invoice(m.ref(7), "K2", -21, [(-21, m.fen(4800, "g"))])       # fell due after it
    m.trade(m.ref(5), 2, m.fen(3100, "e"), missing=[(2, 7)])


def rerun(m):
    m.business("settlement", "ar")
    m.daily("settlement", "ar", twice=True)
    m.order(m.ref(1), 1, m.fen(6300, "a"), gap=ALWAYS)
    m.order(m.ref(2), 4, m.fen(1800, "b"), gap=[(4, 13)])
    m.invoice(m.ref(3), "K1", -50, [(-50, m.fen(2500, "c")), (9, m.fen(5400, "c2"))])


def wrong_file(m):
    """Day 15 brings another shop's export, about as long as the right one."""
    m.seller = 1
    m.business("settlement")
    for sheet in m.sheets.values():
        for row in sheet:
            if "商户订单号" in row:
                row["商户订单号"] = "Z" + row["商户订单号"]
    m.seller = 0
    m.business("settlement")
    for day in range(1, DAYS + 1):
        m.upload("settlement", day, rows_of=1 if day == 15 else None)
    for i in range(6):
        m.order(m.ref(i + 1), 1 + i, m.fen(800 + 1450 * i, i), gap=ALWAYS)


SCENARIOS = {f.__name__: f for f in (
    repeat, paid, grows, weekly, busy, leaves_window, blank_refs, returns, snoozed, two_sellers,
    many_fixed, file_edges, cut_off, same_file, late_file, rerun, wrong_file)}
SCENARIOS["anonymous"] = repeat


def operator(req, name, world, order, day, linked):
    month = Month(world, name)
    SCENARIOS[name](month)
    req.update(files=month.sheets, uploads=month.uploads, clicks=month.clicks)
    return dict(days=month.answers())


# Second calculation -----------------------------------------------------------------
def visible(source, sheets):
    """{(ref, cause): amount} read straight from one export, with plain table lookups."""
    found = {}
    if source == "settlement":
        ledger = {r["商户订单号"] for r in sheets["ledger"]}
        for r in sheets["platform"]:
            if r["商户订单号"] not in ledger:
                found[r["商户订单号"], ""] = Decimal(r["结算金额"])
        blank = sum(Decimal(r["订单金额"]) for r in sheets["ledger"] if not r["商户订单号"])
        if blank:
            found["", ""] = blank
    elif source == "ar":
        for r in sheets["invoices"]:
            found[r["发票号"], r["到期日"]] = Decimal(r["金额"])
    else:
        fields = dict(receipts="收款金额", customs="成交金额", invoices="价税合计")
        index = {role: {r["订单号"]: r for r in sheets.get(role, [])} for role in fields}
        for o in sheets["orders"]:
            rows = {role: index[role].get(o["订单号"]) for role in fields}
            amounts = [Decimal(o["金额"])] + [Decimal(r[fields[k]]) for k, r in rows.items() if r]
            if not all(rows.values()):
                found[o["订单号"], "缺流"] = max(amounts)
            if max(amounts) != min(amounts):
                found[o["订单号"], "金额不一致"] = max(amounts) - min(amounts)
            if len({o["数量"], *(r["数量"] for r in rows.values() if r and "数量" in r)}) > 1:
                found[o["订单号"], "数量不一致"] = Decimal(0)
    return found


def reconcile(req, target):
    """Reject a month whose files do not show exactly the problems the answer key lists."""
    require([d["day"] for d in target["days"]] == [on(n) for n in range(1, DAYS + 1)], "month days")
    current = {}
    for day in target["days"]:
        for u in req["uploads"]:
            if u["on"] != day["day"] or u["cut"] or u["rows_of"] != u["seller"]:
                continue
            slot = u["source"], u["seller"]
            if slot in current and u["exported"] < current[slot][0]:
                continue
            sheets = export_rows(req["files"], u)
            found = visible(u["source"], sheets)
            if u["source"] == "ar":
                found = {(ref, ""): amount for (ref, due), amount in found.items()
                         if due < u["exported"]}
            if u["source"] == "settlement":
                # Payouts for orders before the range belong to an earlier export.
                own = [r for r in sheets["platform"] if r["交易时间"] < u["exported"]]
                paid = sum(Decimal(r["收入金额"]) for r in sheets["bank"] if r["交易日期"] > u["start"])
                require(paid == sum(Decimal(r["结算金额"]) - Decimal(r["手续费"]) for r in own),
                        "unpaid order in " + u["on"])
            current[slot] = u["exported"], found
        for seller, page in enumerate(day["pages"]):
            for source in {s for s, k in current if k == seller}:
                found = current[source, seller][1]
                facts = {(f["ref"], f["cause"]): f for f in page["facts"] if f["source"] == source}
                require(found.keys() <= facts.keys(), "unlisted problem on " + day["day"])
                for key, fact in facts.items():
                    if key in found:
                        require(Decimal(fact["amount"]) == found[key], "problem amount on " + day["day"])
                    else:
                        require(fact["open"] is False, "absent problem on " + day["day"])


# Scoring ----------------------------------------------------------------------------
def identity(source, ref, cause):
    """Only 三流合一 can report several different problems about one reference."""
    return source, ref, cause if source == "threeflow" else ""


def ranking(day, facts, states):
    """The five to act on first: due soon or overdue, then large, then the rest; by
    amount, then by age. Items the seller put away are not candidates."""
    soon = on(number(day) + URGENT_DAYS)

    def order(fact):
        amount = abs(Decimal(fact["amount"]))
        tier = 1 if fact["due"] and fact["due"] <= soon else 2 if amount >= LARGE else 3
        return tier, -amount, fact["date"]

    candidates = [f for f in facts if f["open"] or f["open"] is None and "open" in states.get(
        identity(f["source"], f["ref"], f["cause"]), ())]
    return [identity(f["source"], f["ref"], f["cause"]) for f in sorted(candidates, key=order)[:TOP]]


def label(key):
    return " ".join(x or "(no reference)" for x in key[:2]) + (f" {key[2]}" if key[2] else "")


def findings(expected, observed):
    """Compare what the seller saw each day with the answer key. Lists of plain sentences."""
    result = {name: [] for name in CHECKS}
    days = observed.get("days") or []
    if ([d.get("day") for d in days] != [d["day"] for d in expected["days"]]
            or any(len(a["pages"]) != len(b["pages"]) for a, b in zip(days, expected["days"]))
            or len(observed.get("history") or []) != len(expected["days"][-1]["pages"])):
        return dict(result, days="incomplete")
    ever_shown, ever_real = set(), set()
    for want, got in zip(expected["days"], days):
        for seller, (truth, page) in enumerate(zip(want["pages"], got["pages"])):
            prefix = f"day {number(want['day'])}" + (f" seller {seller + 1}" if seller else "") + ": "
            shown, states, amounts = {}, {}, {}
            for source, ref, cause, state, amount, copies in page["list"]:
                key = identity(source, ref, cause)
                shown[key] = shown.get(key, 0) + copies
                states.setdefault(key, set()).add(state)
                amounts[key] = amount
            real = {identity(f["source"], f["ref"], f["cause"]): f for f in truth["facts"]}
            for key, fact in real.items():
                if key not in shown:
                    if (seller, key) in ever_shown and (fact["must"] or fact["open"] is False):
                        result["wrong_closures"].append(prefix + label(key))
                    elif fact["must"]:
                        result["missed"].append(prefix + label(key))
                elif Decimal(str(amounts[key])) != Decimal(fact["amount"]):
                    result["wrong_amounts"].append(
                        f"{prefix}{label(key)} {amounts[key]}, not {fact['amount']}")
            for key, copies in shown.items():
                if copies > 1:
                    result["duplicates"].append(f"{prefix}{label(key)} x{copies}")
                if key in real:
                    ever_shown.add((seller, key))
                elif (seller, key) not in ever_real:
                    result["false_alarms"].append(prefix + label(key))
                elif not (truth["grace"] and states[key] == {"held"}):
                    result["left_open"].append(prefix + label(key))
            ever_real.update((seller, key) for key in real)
            top = [identity(*entry) for entry in page["top"]]
            right = ranking(want["day"], truth["facts"], states)
            if top != right:
                result["top_five"].append(
                    f"{prefix}{', '.join(map(label, top)) or 'none'}; "
                    f"expected {', '.join(map(label, right)) or 'none'}")
    # Each export that shows a problem adds one line to its history, however often it is sent.
    for seller, truth in enumerate(expected["days"][-1]["pages"]):
        lines = {identity(*row[:3]): row[3] for row in observed["history"][seller]}
        for fact in truth["facts"]:
            key = identity(fact["source"], fact["ref"], fact["cause"])
            if fact["sightings"] is not None and lines.get(key) != fact["sightings"]:
                result["history"].append(f"{label(key)}: seen in {lines.get(key, 0)} exports, "
                                         f"not {fact['sightings']}")
    for name, rows in result.items():
        if len(rows) > SHOWN:
            result[name] = rows[:SHOWN] + [f"and {len(rows) - SHOWN} more"]
    return dict(result, days="complete")
