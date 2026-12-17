"""Evidence contract for the settlement council. The engine owns every published fact."""

import hashlib
import json

from .settlement_engine import CAUSE_UNEXPLAINED

MAX_REVIEW_ITEMS = 8

# Each recommendation is a next step, never an accounting classification or action.
_ACTIONS = {
    "check_ledger": "核对订单台账中的记录和金额。",
    "check_statement": "核对对应平台结算明细及结算周期。",
    "check_bank": "对照银行入账流水，核查款项对应的结算批次。",
    "request_documents": "补充相关原始凭证后再确认差异原因。",
}

REVIEW_PROMPT = """你负责复核跨境结算。下面的 JSON 是本次运行的只读证据。先选出最值得经营者
关注的 1 至 3 个事实锚点（highlights）；再按处理优先级排列 exceptions，为每条选择一项
allowed_actions 中的后续核查建议。cause 是当前证据支持的归因；未解释必须保持未解释。
sources 是规范化记录字段或引擎汇总锚点，不得当成原始文件行号。缺少币种时保留 null。
仅返回一个 JSON 对象，其格式为
{"snapshot":"原值","highlights":[锚点整数],"reviews":[
{"id":"原值","amount":"原值","currency":null,"cause":"原值","status":"原值",
"source_ids":["原值"],"action":"选定操作"}]}。
逐字复制每条异常的事实字段和 source_ids；只做排序和下一步建议，不新增任何数字、原因或文本。
"""


def _source_id(source):
    return f"{source['role']}:{source['record']}:{source['field']}"


def _actions(exc):
    if exc["layer"] == "L3":
        return ["check_bank", "check_statement", "request_documents"]
    if exc["ledger_ref"] and exc["platform_ref"]:
        return ["check_ledger", "check_statement", "request_documents"]
    if exc["ledger_ref"]:
        return ["check_statement", "request_documents"]
    return ["check_ledger", "request_documents"]


def build_packet(result, *, company_id, run_id):
    """Freeze the current run's computed facts. No lookup of 'latest' data or prior chats."""
    facts = [{"anchor": source["anchor"], "text": fact}
             for source, fact in zip(result["source_rows"], result["facts_block"])]
    residual = next(s for s in result["source_rows"] if s["claim_cn"] == "未解释差异")
    # Bound the prompt irrespective of export size. All other rows remain on the worklist.
    exceptions = result["exceptions"]
    selected = sorted(enumerate(exceptions, 1), key=lambda item: -abs(item[1]["amount"]))
    cases = []
    for n, exc in selected[:MAX_REVIEW_ITEMS]:
        sources = exc["sources"]
        if exc["layer"] == "L3":
            # The engine can explain only a period-wide residual at this layer.
            # Presenting any individual bank row as its source would be misleading.
            sources = [{"role": "engine", "record": residual["anchor"],
                        "field": "未解释差异", "value": f"{exc['amount']:.2f}",
                        "currency": None}]
        currencies = {s["currency"] for s in sources}
        if len(currencies - {None}) > 1:
            raise ValueError("different source currencies for one exception")
        cases.append({
            "id": f"E{n}", "amount": f"{exc['amount']:.2f}",
            "currency": next(iter(currencies)) if len(currencies) == 1 else None,
            "cause": exc["cause"], "status": exc.get("status") or "open",
            "layer": exc["layer"], "detail": exc["detail"], "sources": sources,
            "source_ids": [_source_id(s) for s in sources], "allowed_actions": _actions(exc),
        })
    packet = {"period": result["summary"]["period_label"],
              "platform": result["summary"]["platform"], "facts": facts,
              "exceptions": cases, "total_exceptions": len(exceptions)}
    bound = json.dumps([company_id, run_id, packet, exceptions], ensure_ascii=False,
                       sort_keys=True, separators=(",", ":")).encode("utf-8")
    packet["snapshot"] = hashlib.sha256(bound).hexdigest()
    return packet


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate review field")
    return obj


def validate_review(raw, packet):
    """Return validated selections. Any ungrounded statement rejects the whole review."""
    review = json.loads(raw, object_pairs_hook=_unique_keys)
    if not isinstance(review, dict) or set(review) != {"snapshot", "highlights", "reviews"}:
        raise ValueError("invalid review schema")
    if review["snapshot"] != packet["snapshot"]:
        raise ValueError("review of a different evidence snapshot")
    anchors = {x["anchor"] for x in packet["facts"]}
    highlights = review["highlights"]
    if (not isinstance(highlights, list) or not 1 <= len(highlights) <= 3
            or any(type(n) is not int or n not in anchors for n in highlights)
            or len(set(highlights)) != len(highlights)):
        raise ValueError("invalid fact anchors")
    expected = {x["id"]: x for x in packet["exceptions"]}
    rows = review["reviews"]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("missing or extra exception")
    fields = ("id", "amount", "currency", "cause", "status", "source_ids")
    for row in rows:
        if not isinstance(row, dict) or set(row) != {*fields, "action"}:
            raise ValueError("invalid exception schema")
        item = expected.pop(row["id"], None) if isinstance(row["id"], str) else None
        if (item is None or any(row[k] != item[k] for k in fields)
                or row["action"] not in item["allowed_actions"]):
            raise ValueError("exception or action unsupported by its sources")
    return review


def render_review(review, packet):
    """Render only validated decisions and engine-authored facts."""
    facts = {f["anchor"]: f["text"] for f in packet["facts"]}
    lines = ["## 本期复核重点", ""]
    lines.extend(f"- {facts[n]}" for n in review["highlights"])
    cases = {x["id"]: x for x in packet["exceptions"]}
    if cases:
        lines.extend(["", "## 异常复核顺序", ""])
    for row in review["reviews"]:
        case = cases[row["id"]]
        if case["layer"] == "L3":
            refs = f"本期结算差额汇总【{case['sources'][0]['record']}】"
        else:
            names = {"ledger": "账本", "platform": "平台结算单"}
            refs = "、".join(f"{names[s['role']]}规范化记录 {s['record']}"
                            for s in case["sources"])
        cause = "原因待确认" if case["cause"] == CAUSE_UNEXPLAINED else case["cause"]
        amount = case["amount"] + (f" {case['currency']}" if case["currency"] else "")
        lines.append(f"- {case['id']}（{refs}）：{case['detail']}。金额 {amount}；"
                     f"{cause}。{_ACTIONS[row['action']]}")
    if packet["total_exceptions"] > len(cases):
        lines.append(f"本节列出金额绝对值最大的 {len(cases)} 条；全部异常见工作清单。")
    return "\n".join(lines)
