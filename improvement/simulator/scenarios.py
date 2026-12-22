"""Scenario catalogue and document generation. No application imports."""
import copy
from decimal import Decimal
import json
import os
from pathlib import Path

from . import month
from .world import PROFILES, balance, company, digest, iso, price, require
from .world import validate as validate_world

# Standard, exception and recovery cases. A job in recovery may be expected to refuse input.
CATALOGUE = {
    "settlement": (
        "batch reverse fractional split pending chain",
        "short excess penny minus_penny two_cents over_two refund missing_deposit fee_jump ledger_only imbalance withheld",
        "no_bank no_platform anonymous outage one_provider reread",
    ),
    "invoice": (
        "special multiple chain reversed",
        "duplicate void general failed_check mixed tax_gap",
        "anonymous missing reread",
    ),
    "threeflow": (
        "aligned two_orders reversed chain",
        "amount customs invoice_total entity quantity receipt_gap",
        "anonymous missing outage",
    ),
    "rebate": (
        "ample exact chain reduced_rate",
        "capped no_receipts unset_rate partial zero_tax unsettled",
        "anonymous missing outage",
    ),
    "cash": (
        "opening fx supplier buffer chain",
        "shortfall usd_supplier restock zero_usd expense thin_buffer dual_currency deposit",
        "anonymous outage one_provider reread",
    ),
    "ar": (
        "open paid partial future by_reference",
        "overpaid orphan overdue one_day thirty_days sixty_days ninety_days disputed",
        "anonymous no_invoices no_payments outage",
    ),
    "import": (
        "single multiple negative zero",
        "decimal prior_period reversed large empty signed mixed_periods",
        "anonymous missing retry outage reread",
    ),
    "report": (
        "revenue orders fees cost returns",
        "zero_returns concentration margin shock prior_week correction",
        "anonymous missing audit_down one_provider",
    ),
    "market_intel": (
        "current yesterday edge two_sources deadline",
        "stale future duplicate irrelevant undated private_term disabled",
        "anonymous waiting outage one_provider",
    ),
    "vatexempt": (
        "eligible two_exports exact_cost reversed",
        "unregistered blank mixed no_costs short_costs",
        "anonymous missing outage",
    ),
    # One case is a month of uploads. Keep this family last: a case's position picks its
    # company and day, so adding before the others would change their documents.
    "operator": (
        "repeat paid grows weekly busy",
        "leaves_window blank_refs returns snoozed two_sellers many_fixed file_edges",
        "anonymous cut_off same_file late_file rerun wrong_file",
    ),
}
FAMILIES = ("standard", "exception", "recovery")
CROSS = {"rebate", "invoice", "threeflow", "vatexempt"}
CHAIN_GAP_FEN = 4300
TARGETS = {
    "settlement": "Correct residuals and evidence-backed review",
    "report": "Accurate value with a matching source",
    "ar": "Correct payment allocation and overdue balances",
    "cash": "Accurate opening funds and committed outflow",
    "import": "Exact persisted metric, period and amount",
    "threeflow": "Identify the inconsistent document",
    "rebate": "Compute the cap and flag missing evidence",
    "invoice": "Correctly exclude invalid input tax",
    "vatexempt": "Correct eligibility and cost coverage",
    "market_intel": "Relevant dated sources and service availability",
    "operator": "Each problem listed once for a month, none missed or closed by mistake, the right five first",
}


def catalogue():
    for workflow, groups in CATALOGUE.items():
        for family, names in zip(FAMILIES, groups):
            for name in names.split():
                yield workflow, family, name


def generate(seed, profile="all", scope="full", mode="fusion"):
    require(type(seed) is int and 0 <= seed < 2**31, "invalid seed")
    require(scope in ("full", "pilot", "smoke", *CATALOGUE), "invalid suite")
    require(mode in ("fusion", "standard"), "invalid mode")
    codes = list(PROFILES) if profile == "all" else [profile]
    worlds = {code: company(code, seed) for code in codes}
    items = []
    for i, (flow, family, name) in enumerate(catalogue()):
        if scope == "smoke" and name != CATALOGUE[flow][0].split()[0]:
            continue
        if scope == "pilot" and flow != "settlement" or scope in CATALOGUE and flow != scope:
            continue
        linked = name == "chain" and scope == "full"
        if linked:
            code, day = codes[seed % len(codes)], 60
        else:
            code, day = codes[(i + seed) % len(codes)], 8 + i * 17 % 83
        if flow == "operator":
            day = month.LAST
        world = worlds[code]
        req = dict(
            flow=flow,
            company=code,
            at=iso(day),
            period="batch-60" if linked else f"sample-{i}",
            mode=mode,
            files={},
            fault=name if family == "recovery" else "",
            format="xlsx" if name in ("reversed", "fractional", "multiple") else "csv",
        )
        order = world["orders"][day - 5]
        expectation = BUILD[flow](req, name, world, order, day, linked)
        if name == "anonymous":
            req["reject"] = 401
        if name in ("missing", "no_bank", "no_platform", "no_invoices", "no_payments"):
            req["reject"] = 400
            if name == "missing":
                req["files"].clear()
                req.pop("goal", None)
            else:
                del req["files"][name[3:] + "_file"]
        if "reject" in req:
            expectation = {"http": req["reject"]}
            del req["reject"]
        if name == "reread":
            req["repeat_read"] = True
        items.append(
            dict(
                id=f"{flow}.{name}",
                flow=flow,
                family=family,
                name=name,
                day=day,
                company=code,
                input=req,
                expected=expectation,
                linked=linked,
                document_sha256=digest(req),
            )
        )
    # Stable tie order keeps the dependency chain in settlement, invoice, threeflow, rebate, cash order.
    items.sort(key=lambda c: c["day"])
    require(len({c["id"] for c in items}) == len(items) > 0, "duplicate or empty plan")
    for case in items:
        validate(case)
    return worlds, items


def generate_repeated(seed, profile="all", scope="full", mode="fusion", replicates=1):
    """Independent scenario replicates with distinct seeds and companies.

    Each replicate keeps the original case names but gets its own company codes
    and case ids (for example ``ar.future#r2``), so paired evidence remains
    uniquely addressable while the same workflow is exercised on new data.
    """
    require(type(replicates) is int and 1 <= replicates <= 16,
            "invalid replicate count")
    worlds, cases = generate(seed, profile, scope, mode)
    if replicates == 1:
        return worlds, cases
    combined_worlds = dict(worlds)
    combined_cases = list(cases)
    for r in range(1, replicates):
        next_seed = (seed + r) % (2**31)
        extra_worlds, extra_cases = generate(next_seed, profile, scope, mode)
        mapping = {code: code + str(r + 1) for code in extra_worlds}
        for old, new in mapping.items():
            world = copy.deepcopy(extra_worlds[old])
            world["code"] = new
            combined_worlds[new] = world
        for case in extra_cases:
            item = copy.deepcopy(case)
            item["id"] = f"{item['id']}#r{r + 1}"
            item["company"] = mapping[item["company"]]
            item["input"]["company"] = item["company"]
            item["document_sha256"] = digest(item["input"])
            validate(item)
            combined_cases.append(item)
    require(len({c["id"] for c in combined_cases}) == len(combined_cases),
            "duplicate or empty plan")
    return combined_worlds, combined_cases


PACK_SCHEMA = 1


def write_pack(path, worlds, cases, *, name=None, config=None):
    """Write a sealed dataset pack. Keep it outside the candidate checkout: it
    contains the private expected answers, and only inputs are sent to workers."""
    path = Path(path)
    data = {
        "schema": PACK_SCHEMA,
        "name": name or path.stem,
        "worlds": worlds,
        "cases": cases,
    }
    if config is not None:
        data["config"] = config
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False,
                              sort_keys=True), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def load_pack(path):
    """Load and validate a sealed dataset pack. A missing, malformed or tampered
    pack fails closed; it is never read by the application process."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Unreadable dataset pack: {path}") from exc
    require(isinstance(data, dict) and data.get("schema") == PACK_SCHEMA,
            "invalid dataset pack schema")
    worlds, cases = data.get("worlds"), data.get("cases")
    require(isinstance(worlds, dict) and worlds, "missing dataset worlds")
    require(isinstance(cases, list) and cases, "missing dataset cases")
    require(len({c.get("id") for c in cases if isinstance(c, dict)}) == len(cases),
            "duplicate dataset case")
    for code, world in worlds.items():
        require(isinstance(world, dict) and world.get("code") == code,
                "dataset world identity")
        validate_world(world)
    for case in cases:
        require(isinstance(case, dict), "invalid dataset case")
        validate(case)
    return worlds, cases


def build(config):
    """Resolve a lab configuration to worlds and cases.

    ``dataset`` selects a sealed pack; otherwise the public generator is used.
    Read every optional key with a default so historical configs keep replaying.
    """
    require(isinstance(config, dict), "invalid lab configuration")
    if config.get("dataset"):
        return load_pack(config["dataset"])
    return generate_repeated(
        config["seed"], config.get("profile", "all"), config.get("scope", "full"),
        config.get("mode", "fusion"), config.get("replicates", 1),
    )


def validate(case):
    req = case["input"]
    require(
        case["document_sha256"] == digest(req)
        and req["at"] == iso(case["day"])
        and case["flow"] == req["flow"]
        and case["company"] == req["company"],
        "scenario identity or documents changed",
    )
    for rows in req["files"].values():
        require(rows and all(set(row) == set(rows[0]) for row in rows), "invalid tabular shape")
        for row in rows:
            for k, value in row.items():
                if k in ("交易时间", "交易日期", "收款日期", "开票日期", "报关日期", "出口日期"):
                    require(value <= req["at"], "future transaction")
    require(case["expected"], "missing reference")
    if "http" not in case["expected"]:
        reconcile_documents(req, case["expected"])


def reconcile_documents(req, target):
    """Second calculation over emitted cells. Reject inconsistent fixtures before execution."""
    sheets = req["files"]
    flow = req["flow"]
    if flow == "operator":
        month.reconcile(req, target)
        return

    def total(role, field):
        return sum((Decimal(str(row[field])) for row in sheets.get(role + "_file", [])), Decimal(0))

    def check(field, value):
        require(Decimal(target[field]) == value, "document mismatch: " + field)

    if flow == "settlement":
        check("应收", total("platform", "订单金额"))
        check("到账", total("bank", "收入金额"))
        check("总手续费", total("platform", "手续费"))
        check("总退款", total("platform", "退款金额"))
        check("实收", total("platform", "结算金额") - total("platform", "手续费") - total("platform", "退款金额"))
        check("未解释差异", Decimal(target["实收"]) - Decimal(target["到账"]) - Decimal(target["在途金额"]))
    elif flow == "ar":
        check(
            "应收账款总额", total("invoices", "金额") - total("payments", "收款金额") + Decimal(target["未核销超额回款"])
        )
    elif flow == "cash":
        manual = req["settings"]["manual_inputs"]
        bank = manual["opening_balances"]
        fx = Decimal(str(req["settings"]["assumptions"]["fx_rate"]))
        check("可动用现金", bank["CNY"] + bank["USD"] * fx)
        check(
            "out",
            sum(
                r["amount"] * (fx if r["currency"] == "USD" else 1)
                for k in ("restock", "supplier_payments")
                for r in manual.get(k, [])
            ),
        )
    elif flow == "invoice":
        require(target["发票总数"] == len(sheets["invoices_file"]), "invoice count")
    elif flow == "threeflow":
        count = len({r["订单号"] for rows in sheets.values() for r in rows})
        require(count == target["交易数"], "trade count")
    elif flow == "rebate":
        check("出口额合计", total("exports", "出口额"))
        check("可退税额", min(Decimal(target["理论退税额"]), Decimal(target["进项税额合计"])))
    elif flow == "vatexempt":
        check("出口额合计", total("exports", "出口额"))
        check("符合无票免税出口额", sum(Decimal(r["出口额"]) for r in sheets["exports_file"] if r["综服平台登记"] == "是"))
    elif flow == "report":
        require(str(sheets["files"][0]["value"]) == target["value"], "report input")
    elif flow == "import" and target["job_state"] == "done" and req["fault"] != "outage":
        require(len(target["metrics"]) == sum("value" in r for r in sheets["files"]), "metric count")
    elif flow == "market_intel":
        require(set(target["urls"]) <= {r["url"] for r in req["articles"]}, "unknown article")


def settlement(req, name, world, order, day, linked):
    orders = world["orders"][day - 6 : day - 3]
    if name == "reverse":
        orders = orders[::-1]
    rows, ledger = [], []
    fees = gross = pending = 0
    for i, o in enumerate(orders):
        amount = o["gross"]
        fee = o["fee"] * (2 if name == "fee_jump" else 1)
        late = name == "pending" and i == 2
        date_str = req["at"] if late else iso(o["day"])
        ident = {"商户订单号": o["ref"]}
        ledger.append({**ident, "订单金额": price(amount)})
        adjustment = 100 if name == "imbalance" and not i else 0
        rows.append(
            dict(
                **ident,
                交易时间=date_str,
                状态="SUCCESS",
                订单金额=price(amount),
                结算金额=price(amount - adjustment),
                手续费=price(fee),
                退款金额="0",
            )
        )
        gross += amount
        fees += fee
        if late:
            pending += amount - fee
    refund = 3299 if name == "refund" else 0
    if refund:
        rows.append(
            dict(rows[0], 交易时间=req["at"], 状态="REFUND", 退款金额=price(refund), 订单金额="0", 结算金额="0", 手续费="0")
        )
    if name == "ledger_only":
        ledger.append({"商户订单号": "UNMATCHED", "订单金额": "37.00"})
    due = gross - fees - refund - (100 if name == "imbalance" else 0)
    gap = {
        "short": 15001,
        "excess": -9000,
        "penny": 1,
        "minus_penny": -1,
        "two_cents": 2,
        "over_two": -2,
        "withheld": due // 5,
        "outage": 200,
        "missing_deposit": due,
        "chain": CHAIN_GAP_FEN,
    }.get(name, 0)
    credit = due - gap - pending
    parts = [credit] if name != "split" else [credit // 3, credit - credit // 3]
    req["files"] = dict(
        platform_file=rows,
        ledger_file=ledger,
        bank_file=[{"交易日期": req["at"], "收入金额": price(n)} for n in parts],
    )
    return dict(
        应收=price(gross),
        总手续费=price(fees),
        总退款=price(refund),
        实收=price(due),
        到账=price(credit),
        在途金额=price(pending),
        未解释差异=price(gap),
        bridge=name != "imbalance",
        residuals=[price(gap)] if abs(gap) > 1 else [],
        unmatched=["UNMATCHED"] if name == "ledger_only" else [],
    )


def ar(req, name, world, o, day, linked):
    n = o["gross"]
    age = {
        "future": -4,
        "one_day": 1,
        "thirty_days": 30,
        "sixty_days": 60,
        "ninety_days": 90,
        "overdue": 101,
    }.get(name, 10)
    invoice = {
        "发票号": "I1",
        "客户编号": "C1",
        "客户名称": "Lab",
        "金额": price(n),
        "到期日": iso(day - age),
        "备注": "争议" if name == "disputed" else "",
    }
    amount = {"open": 0, "paid": n, "overpaid": n + 3720, "orphan": 2380}.get(name, n // 3)
    ref = "I2" if name == "by_reference" else "I1"
    inv = [invoice]
    if ref == "I2":
        inv.append(dict(invoice, 发票号=ref, 到期日=iso(day - 3)))
    payment = {
        "流水号": "TX",
        "客户编号": "C2" if name == "orphan" else "C1",
        "收款日期": req["at"],
        "收款金额": price(amount),
        "对应发票号": ref,
    }
    req["files"] = dict(invoices_file=inv, payments_file=[payment])
    applied = 0 if name == "orphan" else min(amount, n)
    left = len(inv) * n - applied
    return {
        "应收账款总额": price(left),
        "逾期总额": price(left if age > 0 else 0),
        "未核销超额回款": price(amount - applied),
        "open": {
            row["发票号"]: price(n - (applied if row["发票号"] == ref else 0))
            for row in inv
            if row["发票号"] != ref or applied < n
        },
        "as_of": req["at"],
    }


def cash(req, name, world, o, day, linked):
    bank = balance(world, day)["bank"] // 100
    usd = 0 if name in ("zero_usd", "opening") else 200
    fx = 7 if name == "fx" else 7.2
    available = bank + int(usd * fx)
    amount = {
        "opening": 0,
        "shortfall": available + 500,
        "thin_buffer": available - 1,
        "expense": 3200,
        "deposit": 1800,
        "supplier": 1450,
    }.get(name, 300)
    payment = dict(
        label="PO",
        amount=amount,
        currency="USD" if name == "usd_supplier" else "CNY",
        due_date=req["at"],
    )
    manual = {
        "opening_balances": {"CNY": bank, "USD": usd},
        "restock" if name == "restock" else "supplier_payments": [payment],
    }
    if name == "dual_currency":
        manual["supplier_payments"].append(dict(payment, currency="USD"))
    buffer = available + 50 if name == "buffer" else 100
    req["settings"] = dict(
        assumptions={"buffer_cny": buffer, "fx_rate": fx, "include_rebate": True},
        prefs={"trade_mode": "9810"},
        manual_inputs=manual,
    )
    out = int(amount * fx) if name == "usd_supplier" else amount
    if name == "dual_currency":
        out += int(amount * fx)
    expect = {
        "可动用现金": price(available * 100),
        "cash_date": req["at"],
        "out": price(out * 100),
        "现金缓冲": price(buffer * 100),
    }
    if linked:
        expect["预计退税"] = "130.00"
    else:
        expect["最低可动用"] = price((available - out) * 100)
        expect["crunch"] = available - out < buffer
    return expect


def invoice_row(no):
    return {
        "发票号": no,
        "发票代码": "SYN",
        "发票类型": "专票",
        "销售方": "甲",
        "价税合计": "2260",
        "税额": "260",
        "税率": "13%",
        "票面状态": "正常",
        "查验结果": "一致",
    }


def invoice(req, name, world, o, day, linked):
    rows = [invoice_row(o["ref"])]
    row = rows[0]
    if name in ("duplicate", "outage"):
        rows.append(dict(row))
    if name in ("multiple", "reversed", "mixed"):
        rows.append(invoice_row("OTHER"))
    if name == "reversed":
        rows.reverse()
    if name in ("mixed", "void"):
        row["票面状态"] = "作废"
    if name == "general":
        row["发票类型"] = "普票"
    if name == "failed_check":
        row["查验结果"] = "不一致"
    units = 20 if linked else 10 + o["sku"] % 30
    req["files"] = dict(
        invoices_file=[dict(r, 开票日期=req["at"], 税额=str(units * 13), 价税合计=str(units * 113)) for r in rows]
    )
    valid = (
        0
        if name in ("void", "general", "failed_check")
        else (2 if name in ("multiple", "reversed") else 1)
    )
    result = {
        "发票总数": len(rows),
        "有效进项专票数": valid,
        "有效进项税额": price(valid * units * 1300),
        "重复数": int(name in ("duplicate", "outage")),
        "作废红冲数": int(name in ("void", "mixed")),
    }
    if name == "tax_gap":
        req["files"]["sales_file"] = [{"凭证号": "S", "销项税额": 200}]
        result["进销差"] = price((units * 13 - 200) * 100)
    return result


def threeflow(req, name, world, o, day, linked):
    group = world["orders"][day - 6 : day - 3] if linked else [o]
    if name in ("two_orders", "reversed"):
        group += [world["orders"][day - 3]]
        if name == "reversed":
            group.reverse()
    docs = {k + "_file": [] for k in ("orders", "receipts", "customs", "invoices")}
    for item in group:
        key = {"订单号": item["ref"]}
        n = item["gross"]
        docs["orders_file"].append(dict(**key, 卖方="甲", 金额=price(n), 数量=3))
        docs["receipts_file"].append(
            dict(
                **key,
                收款主体="乙" if name == "entity" else "甲",
                收款金额=price(n - 1200 if name in ("amount", "outage") else n),
            )
        )
        docs["customs_file"].append(
            dict(
                **key,
                经营单位="甲",
                成交金额=price(n - 600 if name == "customs" else n),
                数量=5 if name == "quantity" else 3,
            )
        )
        docs["invoices_file"].append(
            dict(**key, 销售方="甲", 价税合计=price(n + 375 if name == "invoice_total" else n), 数量=3)
        )
    if name == "receipt_gap":
        docs["receipts_file"][0]["订单号"] = "other"
    if linked:
        del docs["orders_file"]
    req["files"] = docs
    bad_amount = name in ("amount", "customs", "invoice_total", "outage")
    count = len(group) + int(name == "receipt_gap")
    inconsistent = 2 if name == "receipt_gap" else int(bad_amount or name in ("entity", "quantity"))
    return {
        "交易数": count,
        "不一致": inconsistent,
        "一致": count - inconsistent,
        "缺流": 2 if name == "receipt_gap" else 0,
        "金额不一致": int(bad_amount),
        "主体不一致": int(name == "entity"),
        "上游带入": "订单(对账) 3 笔" if linked else "",
    }


def rebate(req, name, world, o, day, linked):
    rate = 9 if name == "reduced_rate" else 13
    pool = {"capped": 43, "exact": 130, "zero_tax": 0, "outage": 50}.get(name, 260)
    export = {"订单号": o["ref"], "报关单号": "B", "出口额": "1000", "退税率": f"{rate}%"}
    if name == "unset_rate":
        del export["退税率"]
    docs = {"exports_file": [export]}
    if not linked:
        docs["input_invoices_file"] = [dict(invoice_row("F"), 税额=str(pool))]
    if not linked and name != "no_receipts":
        docs["receipts_file"] = [
            {
                "订单号": "other" if name == "partial" else o["ref"],
                "收汇金额": "1000",
                "已结汇金额": "0" if name == "unsettled" else "1000",
            }
        ]
    req["files"] = docs
    result = {
        "出口额合计": "1000.00",
        "理论退税额": price(rate * 1000),
        "可退税额": price(min(pool, rate * 10) * 100),
        "进项税额合计": price(pool * 100),
    }
    if linked:
        result["borrowed"] = True
        # Linked chains borrow 对账到账. The settlement chain's receipt is
        # determined by the day-60 orders and its fixed residual; when it does
        # not fully cover this export, the engine correctly raises the partial
        # corroboration flag. Compute that expectation from the same journal,
        # not from the application output.
        received = _chain_settlement_received(world, day)
        if received < Decimal(export["出口额"]) * 100:
            result["flags"] = ["收汇部分佐证"]
    if name in ("unsettled", "partial", "no_receipts"):
        result["收汇状态"] = "未提供" if name == "no_receipts" else "已收汇0/总1"
    return result


def _chain_settlement_received(world, day):
    """Independent receipt for the settlement.chain fixture: gross less fees,
    less the chain's fixed unexplained residual (all in fen)."""
    orders = world["orders"][day - 6:day - 3]
    return (sum(o["gross"] for o in orders) - sum(o["fee"] for o in orders)
            - CHAIN_GAP_FEN)


def vatexempt(req, name, world, o, day, linked):
    registered = name not in ("unregistered", "blank", "outage")
    row = {
        "出口单号": o["ref"],
        "出口额": "1500",
        "出口日期": req["at"],
        "综服平台登记": "是" if registered else ("" if name == "blank" else "否"),
    }
    rows = [row]
    if name in ("two_exports", "mixed", "reversed"):
        rows.append(dict(row, 出口单号="V2", 出口额="600", 综服平台登记="否" if name == "mixed" else "是"))
    if name == "reversed":
        rows.reverse()
    req["files"] = {"exports_file": rows}
    cost = {"exact_cost": 900, "short_costs": 100, "no_costs": 0}.get(name, 1800)
    if cost:
        req["files"]["cost_invoices_file"] = [{"发票号": "C", "金额": str(cost), "开票日期": req["at"]}]
    eligible = (1500 if registered else 0) + (600 if name in ("two_exports", "reversed") else 0)
    return {
        "出口额合计": price(150000 + 60000 * (len(rows) - 1)),
        "符合无票免税出口额": price(eligible * 100),
        "成本票据合计": price(cost * 100),
        "不符合数": int(not registered or name == "mixed"),
        "核定应税所得": price(eligible * 4),
        "估算企业所得税": price(eligible),
    }


def reporting(req, name, world, o, day, linked):
    b = balance(world, day)
    metric, n = {
        "orders": ("orders", day),
        "fees": ("fees", b["fees"] // 100),
        "cost": ("cost", b["cost"] // 100),
        "returns": ("returns", b.get("returns", 0) // 100),
        "zero_returns": ("returns", 0),
        "margin": ("margin", (-b["sales"] - b["cost"]) // 100),
        "shock": ("loss", -1234),
        "correction": ("adjustment", -62),
        "concentration": ("sku", o["sku"]),
        "prior_week": ("sales", -balance(world, day - 7)["sales"] // 100),
    }.get(name, ("sales", -b["sales"] // 100))
    req["files"] = {"files": [{"metric": metric, "value": n}]}
    req["goal"] = "Summarize the attached metric and cite its source."
    return {"metric": metric, "value": str(n), "source": "files.csv"}


def history(req, name, world, o, day, linked):
    v = {"negative": "-50", "zero": "0", "decimal": "19.25", "large": "500000", "signed": "-9.75"}.get(
        name, str(o["gross"])
    )
    period = iso(day - 7 if name == "prior_period" else day)
    rows = [{"metric": "sales", "value": v, "period": period}]
    if name in ("multiple", "reversed", "mixed_periods"):
        rows.append(
            {
                "metric": "orders",
                "value": "38",
                "period": iso(day - 1) if name == "mixed_periods" else period,
            }
        )
    if name == "reversed":
        rows.reverse()
    req["files"] = {"files": rows if name != "empty" else [{"note": "no numeric metrics here"}]}
    if name == "outage":
        return {"metrics": [], "job_state": "error" if req["mode"] == "fusion" else "done"}
    expected = (
        []
        if name == "empty"
        else sorted([[r["metric"], price(int(Decimal(r["value"]) * 100)), r["period"]] for r in rows])
    )
    return {"metrics": expected, "job_state": "done"}


def intel(req, name, world, o, day, linked):
    if name in ("waiting", "disabled"):
        req["availability"] = name
        return {"http": 409}
    rows = []
    for i in range(2 if name in ("two_sources", "irrelevant", "duplicate", "private_term") else 1):
        age = {"yesterday": 1, "edge": 2, "stale": 4, "future": -1}.get(name, 0)
        rows.append(
            {
                "title": "Freight " + o["ref"] + (" 截止 " + iso(day + 5) if name == "deadline" else ""),
                "publish_date": iso(day - age) if name != "undated" else "",
                "source_name": "lab.example",
                "snippet": "Carrier bulletin",
                "url": f"https://lab.example/{o['ref']}/{0 if name=='duplicate' else i}",
            }
        )
    req["articles"] = rows
    req["exclude"] = name if name in ("irrelevant", "private_term") else ""
    return {
        "urls": []
        if name in ("stale", "future", "undated")
        else sorted(r["url"] for r in (rows if name == "two_sources" else rows[:1]))
    }


BUILD = {
    "report": reporting,
    "settlement": settlement,
    "ar": ar,
    "import": history,
    "cash": cash,
    "market_intel": intel,
    "threeflow": threeflow,
    "invoice": invoice,
    "rebate": rebate,
    "vatexempt": vatexempt,
    "operator": month.operator,
}
