"""Named commerce tasks used by the Fusion launcher and the authenticated run routes."""
from . import ar_templates, crossborder_orchestrator, settlement_templates
from .workflow_fusion import workflow_enabled

RECON_ROLES = (("platform", "platform_file", True), ("bank", "bank_file", True),
               ("ledger", "ledger_file", False))
RECON_LABELS = {"platform": "平台结算单", "bank": "银行流水", "ledger": "账本"}
AR_ROLES = (("invoices", "invoices_file", True), ("payments", "payments_file", True),
            ("customers", "customers_file", False))
AR_LABELS = {"invoices": "应收发票台账", "payments": "回款记录", "customers": "客户主数据"}


def _field(name, label, kind, required=False, **options):
    return dict(name=name, label=label, kind=kind, required=required, **options)


def _files(roles):
    return [_field(field, label, "file", required) for _, field, required, label in roles]


def _task(key, label, endpoint, result, output, fields, **options):
    return dict(id=key, label=label, endpoint=endpoint, result=result, output=output,
                fusion_enabled=workflow_enabled(key),
                status="/api/status/{job_id}", encoding="form", fields=fields, **options)


def catalogue():
    """Public contract contains endpoint and form metadata only. Run routes authorize again."""
    period = _field("period", "核算期间", "text")
    tasks = [
        _task("report", "经营分析报告", "/api/run", "/reports/{run_id}", "经营报告与数据来源",
              [_field("goal", "报告目标", "text", True),
               _field("files", "经营数据文件", "file", multiple=True)]),
        _task("settlement", "平台结算核对", "/api/recon/run", "/cross-border/recon/{run_id}",
              "结算明细、差异与核对报告",
              [_field("platform_key", "结算平台", "select",
                      options=settlement_templates.available_platforms()), period,
               *_files([(*r, RECON_LABELS[r[0]]) for r in RECON_ROLES])]),
        _task("ar", "应收账款与催收草稿", "/api/ar/run", "/cross-border/ar/{run_id}",
              "账龄明细与待审核的催收草稿",
              [_field("format_key", "应收格式", "select", options=ar_templates.available_formats()),
               period, *_files([(*r, AR_LABELS[r[0]]) for r in AR_ROLES])]),
        _task("cash", "现金位置与资金跑道", "/api/cash/run", "/cross-border/cash/{run_id}",
              "基于已保存对账结果与资金假设的现金预测", [period]),
        _task("market_intel", "市场情报日报", "/api/market-intel/run", "/markets/{run_id}",
              "按本账户关注列表生成的市场与政策摘要", [], setup="/markets/settings"),
    ]
    for task in tasks:
        if task["id"] in {"cash", "market_intel"}:
            task["encoding"] = "json"
    for kind, engine in crossborder_orchestrator.REGISTRY.items():
        tasks.append(_task(kind, engine["label"], f"/api/crossborder/{kind}/run",
                           f"/cross-border/{kind}/{{run_id}}", engine["report_title"],
                           [period, *_files(engine["roles"])]))
    history = _task("import", "导入历史经营数据", "/api/company-brain/import", "/brain",
                    "历史指标", [_field("files", "历史数据文件", "file", True, multiple=True)])
    history["status"] = "/api/company-brain/import/{job_id}"
    tasks.append(history)
    planned = [{"id": "product_scoring", "label": "商品与竞品评分", "related": "market_intel"},
               {"id": "listing", "label": "上架与定价"},
               {"id": "order_capture", "label": "直接拉取 Amazon / TikTok 订单"},
               {"id": "invoicing", "label": "开具发票", "related": "invoice"}]
    return {"workflows": tasks, "planned": planned}
