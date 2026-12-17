"""Evaluator-owned synthetic inputs and labels. Never import the application here."""

from decimal import Decimal


WORKFLOWS = {
    "report": "/api/run",
    "settlement": "/api/recon/run",
    "ar": "/api/ar/run",
    "cash": "/api/cash/run",
    "market_intel": "/api/market-intel/run",
    "import": "/api/company-brain/import",
    **{name: f"/api/crossborder/{name}/run"
       for name in ("threeflow", "rebate", "invoice", "vatexempt")},
}

# Each outcome requires the complete set of checks. A constant status cannot earn credit.
TARGETS = {"market_intel.availability": ("market_intel.disabled", "market_intel.waiting")}
OBJECTIVES = {
    "market_intel.disabled": {"enabled": False, "code": "mi_disabled", "setup_hint": True},
    "market_intel.waiting": {"enabled": True, "code": None, "setup_hint": False},
}


def money(cents):
    return str(Decimal(cents).scaleb(-2))


def settlement(orders, credit, transit=0):
    """Prices and explicit fees are in fen. The last N orders haven't settled yet."""
    records = {"bank": [{"交易日期": "2026-06-10", "收入金额": money(credit)}],
               "platform": [], "ledger": []}
    gross = fees = pending = 0
    for i, (price, fee) in enumerate(orders):
        late = i >= len(orders) - transit
        gross += price
        fees += fee
        if late:
            pending += price - fee
        row = {"商户订单号": f"O{i}", "订单金额": money(price)}
        records["ledger"].append(row)
        records["platform"].append(dict(row, 交易时间="2026-06-10" if late else "2026-06-01",
                                        状态="SUCCESS", 结算金额=money(price), 手续费=money(fee)))
    gap = gross - fees - pending - credit
    expected = {"应收": gross, "总手续费": fees, "实收": gross - fees, "到账": credit,
                "在途金额": pending, "未解释差异": gap}
    return records, {**{k: Decimal(money(v)) for k, v in expected.items()},
                     "未解释笔数": int(abs(gap) > 1), "bridge": True,
                     "residuals": [Decimal(money(gap))] if abs(gap) > 1 else []}


def cases():
    """Each value is (input, expected observation). Only inputs leave the judge."""
    orders = [(12576, 71), (6199, 49), (4200, 20)]
    invoice = {"发票号": "F42", "发票代码": "SYN", "发票类型": "专票", "销售方": "供应商",
               "价税合计": "2260", "税额": "260", "税率": "13%", "开票日期": "2026-06-03",
               "票面状态": "正常", "查验结果": "一致"}
    fixed = {
        "settlement.batch": settlement(orders, 22835),
        "settlement.reverse": settlement(orders[::-1], 22835),
        "settlement.short": settlement(orders, 20000),
        "settlement.excess": settlement(orders, 24000),
        "settlement.pending": settlement(orders, 18655, transit=1),
        "ar.partial": (
            {"invoices": [{"发票号": "I7", "客户编号": "C", "到期日": "2026-06-15", "金额": "711.20"}],
             "payments": [{"流水号": "P", "客户编号": "C", "收款日期": "2026-06-02",
                           "收款金额": "102.37", "对应发票号": "I7"}], "customers": []},
            {"应收账款总额": Decimal("608.83"), "逾期总额": Decimal("608.83"), "逾期发票数": 1}),
        "cash.fx": (
            {"opening_balances": {"CNY": 2345, "USD": 300}, "supplier_payments": [
                {"label": "PO", "amount": 200, "currency": "USD", "due_date": "2026-06-25"}]},
            {"available_now": 4505, "out": 1440, "available": 3065}),
        "threeflow.mismatch": (
            {"orders": [{"订单号": "O", "金额": 350, "卖方": "甲"}],
             "receipts": [{"订单号": "O", "收款金额": 350, "收款主体": "甲"}],
             "customs": [{"订单号": "O", "成交金额": 250, "经营单位": "甲"}],
             "invoices": [{"订单号": "O", "价税合计": 350, "销售方": "甲"}]},
            {"交易数": 1, "不一致": 1, "一致": 0}),
        "invoice.duplicate": ({"invoices": [invoice, invoice]},
                              {"重复数": 1, "有效进项专票数": 1, "有效进项税额": 260}),
        "rebate.cap": (
            {"input_invoices": [invoice],
             "exports": [{"报关单号": "B", "订单号": "O", "出口额": 3000, "退税率": "13%"}]},
            {"理论退税额": 390, "可退税额": 260}),
        "vatexempt.registration": (
            {"exports": [{"出口单号": "A", "出口额": 350, "综服平台登记": "是", "出口日期": "2026-06-10"},
                         {"出口单号": "B", "出口额": 700, "综服平台登记": "否", "出口日期": "2026-06-10"}]},
            {"出口额合计": 1050, "符合无票免税出口额": 350, "不符合数": 1}),
    }
    # Exercise different batch sizes, rounding boundaries, ordering and settlement delays.
    # Use integer arithmetic so exactly the same cases can be replayed across Python versions.
    for n, gap in enumerate((0, 1, -1, 2, -2, 137, -600, 12345), start=2):
        batch = [(10003 + i * 1331, 37 + i * 7) for i in range(n)]
        posted = n - n // 3
        amount = sum(p - f for p, f in batch[:posted])
        fixed[f"settlement.batch_{n}"] = settlement(batch, amount - gap, n - posted)
    return fixed


def reference():
    gates = {name: label for name, (_, label) in cases().items()}
    gates["catalogue"] = sorted(WORKFLOWS)
    for name, path in WORKFLOWS.items():
        gates["workflow." + name] = {"endpoint": path, "anonymous": 401, "command": name,
                                     "off": False, "on": True}
    gates["market_intel.status"] = [409, 409]
    gates["isolation.watchlist"] = [200, 200, True, False]
    return gates


def matches(actual, expected):
    """Strict shape, types and exact decimals. In Python False == 0 and True == 1."""
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(matches(actual[k], v) for k, v in expected.items()))
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(matches(a, b) for a, b in zip(actual, expected)))
    if type(expected) in (int, Decimal):
        return type(actual) in (int, Decimal) and actual == expected
    return type(actual) is type(expected) and actual == expected
