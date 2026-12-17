"""Child process only. Receive one document bundle at a time, never scoring labels."""
import csv
import datetime
import io
import json
import os
import re
import sys
import time
import traceback

ALLOWED_WRITE_ROOTS = ()


def _is_write(mode, flags):
    if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
        return True
    write_flags = (getattr(os, "O_WRONLY", 1) | getattr(os, "O_RDWR", 2)
                   | getattr(os, "O_CREAT", 64) | getattr(os, "O_TRUNC", 512)
                   | getattr(os, "O_APPEND", 1024))
    return isinstance(flags, int) and bool(flags & write_flags)


def _writes_allowed(path):
    if not ALLOWED_WRITE_ROOTS or isinstance(path, int) or not path:
        return True
    try:
        resolved = os.path.realpath(os.fsdecode(path))
    except (TypeError, ValueError):
        return False
    if resolved == os.path.realpath(os.devnull):
        return True
    return any(resolved == root or resolved.startswith(root + os.sep)
               for root in ALLOWED_WRITE_ROOTS)


def offline(event, args):
    if event in {
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "subprocess.Popen",
        "os.system",
    }:
        raise PermissionError("Offline simulation")
    if event == "open" and len(args) >= 2 and _is_write(args[1], args[2] if len(args) > 2 else 0):
        if not _writes_allowed(args[0]):
            raise PermissionError("Offline simulation write denied")


def attachment(key, rows, fmt):
    if fmt == "xlsx":
        from openpyxl import Workbook

        stream = io.BytesIO()
        book = Workbook()
        book.active.append(list(rows[0]))
        for row in rows:
            book.active.append(list(row.values()))
        book.save(stream)
        stream.seek(0)
    else:
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        stream = io.BytesIO(buffer.getvalue().encode())
    return stream, key + "." + fmt


class FixtureProvider:
    """Scripted transport for orchestration tests. No test labels or expected values."""

    def __init__(self, req):
        self.req = req
        self.calls = 0
        self.review_count = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def chat(self, model, messages, **kwargs):
        self.calls += 1
        system, text = messages[0]["content"], messages[-1]["content"]
        if "You are the Fusion judge." in system:
            task = json.loads(text)["task_and_evidence"]
            text = task[-1]["content"]
        fault = self.req["fault"]
        if fault == "outage" or (fault == "audit_down" and text.startswith("系统已核验数字清单")):
            raise providers.LLMError("offline test outage")
        result = self.answer(system, text)
        # Count only completed model responses. These are deterministic offline
        # cost proxies (calls + tokens), not real provider spend.
        self.input_tokens += 32
        self.output_tokens += 16
        return {
            "text": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
            "input_tokens": 32,
            "output_tokens": 16,
        }

    def answer(self, system, text):
        flow = self.req["flow"]
        if text.startswith("系统已核验数字清单") or "严格的数字核验助手" in system:
            return []
        if flow == "import":
            if self.req["fault"] == "retry" and self.calls == 1:
                return "simulated invalid response"
            rows = []
            preview = re.split(r"First \d+ rows:\s*", text)[-1]
            for row in csv.DictReader(io.StringIO(preview)):
                if row.get("metric") and row.get("value"):
                    rows.append(
                        dict(
                            metric_name=row["metric"],
                            value=float(row["value"]),
                            period_label=row["period"],
                        )
                    )
            return rows
        if flow == "report":
            if "Write a short delegation plan" in text or "delegation plan" in system:
                return {
                    "plan": [
                        {"agent": "data_analyst", "instruction": "Read metric"},
                        {"agent": "report_writer", "instruction": "Cite source"},
                    ]
                }
            if text.startswith("ANALYSIS:"):
                return []
            row = self.req["files"]["files"][0]
            fact = f"{row['metric']} {row['value']}"
            if "Select one action per turn" in system:
                return {"answer": fact}
            source = dict(
                anchor=1,
                claim_cn=fact,
                source_file="files.csv",
                source_detail="row 2",
                computed_by="data_analyst",
            )
            return "# 经营报告\n\n## 核心结论\n" + fact + "【1】\nSOURCES_JSON: " + json.dumps([source])
        if flow == "market_intel":
            return dict.fromkeys(("highlights", "policy", "cost", "demand", "competition"), "运费公告【1】")
        if flow == "settlement" and text.startswith("{"):
            packet = json.loads(text)
            fields = ("id", "amount", "currency", "cause", "status", "source_ids")
            return {
                "snapshot": packet["snapshot"],
                "highlights": [packet["facts"][-1]["anchor"]],
                "reviews": [
                    dict({k: r[k] for k in fields}, action=r["allowed_actions"][0])
                    for r in packet["exceptions"]
                ],
            }
        if flow in ("invoice", "threeflow", "rebate", "vatexempt"):
            self.review_count = len(json.loads(text))
            return {"review_first": [1]}
        return "\n".join(line for line in text.splitlines() if re.search(r"【\d+】", line))


class SimulatedDate(datetime.date):
    @classmethod
    def today(cls):
        return cls.fromisoformat(current["at"])


def client_for(code):
    if code not in clients:
        email = f"lab-{code}@example.test"
        acc = app.CUSTOMERS.create_account("Seller " + code, email, "synthetic-only")
        client = app.app.test_client()
        with client.session_transaction() as session:
            session["customer_id"] = acc["id"]
        clients[code] = client, ms.get_or_create_company(email)
    return clients[code]


def setup_intel(client, req):
    wl = {"platforms": ["amazon"], "markets": ["US"], "category": "家居"}
    client.post("/api/market-intel/watchlist", json=wl)
    state = req.get("availability")
    os.environ["MI_ENABLED"] = "0" if state == "disabled" else "1"
    if state:
        # Empty shared pool is a prerequisite for the two service readiness checks.
        with db.session_scope() as session:
            session.query(MIIntelPool).delete()
    else:
        os.environ["MI_SEARCH_BACKEND"] = "mock"
        market_intel_search.set_mock_results(req["articles"])
        pool = market_intel_engine.collect_daily_intel([wl], today=SimulatedDate.today())
        for items in pool["items_by_section"].values():
            for item in items:
                if req["exclude"] and item["url"].endswith("/1"):
                    item[
                        "q_keyword" if req["exclude"] == "private_term" else "q_platform"
                    ] = "elsewhere"
        ms.upsert_mi_pool(pool["period_label"], pool)


def finished_pdf(path):
    # Workflow status can become final before ReportLab closes the output.
    try:
        with open(path, "rb") as pdf:
            if pdf.seek(0, os.SEEK_END) < 128:
                return False
            pdf.seek(-128, os.SEEK_END)
            return b"%%EOF" in pdf.read()
    except FileNotFoundError:
        return False


def inspect(req):
    global current
    current = req
    flow = req["flow"]
    provider = FixtureProvider(req)
    providers.gateway_chat = provider.chat

    def answer(router, system_prompt, user_content, *args, **kw):
        return provider.chat("offline", [{"content": system_prompt}, {"content": user_content}])["text"]

    providers.ModelRouter.complete = answer
    providers.ModelRouter.complete_with_tools = answer
    models = [config.HAIKU, config.DOMESTIC_MODEL][: 1 if req["fault"] == "one_provider" else 2]
    os.environ["FUSION_WORKFLOW_MODELS"] = ",".join(models)
    os.environ["FUSION_WORKFLOWS"] = "all" if req["mode"] == "fusion" else ""
    providers.model_available = lambda model: model in models
    client, cid = client_for(req["company"])
    stranger, _ = client_for("other")
    route = routes[flow]
    if req["fault"] == "anonymous":
        return {"http": app.app.test_client().post(route).status_code}
    if flow == "market_intel":
        setup_intel(client, req)
    if flow == "cash":
        if client.post("/api/cash/settings", json=req["settings"]).status_code != 200:
            raise ValueError("cash settings")
    if flow in ("cash", "market_intel"):
        response = client.post(route, json={"period": req["period"]})
    else:
        data = {
            "period": req["period"],
            "platform_key": "generic",
            "format_key": "generic",
            "goal": req.get("goal", ""),
        }
        for key, rows in req["files"].items():
            data[key] = attachment(key, rows, req["format"])
        response = client.post(route, data=data, content_type="multipart/form-data")
    body = response.get_json() or {}
    observed = {"http": response.status_code}
    if req.get("availability"):
        observed["enabled"] = client.get("/api/market-intel/watchlist").get_json().get("enabled")
        observed["code"] = body.get("code")
        observed["hint"] = "MI_ENABLED" in body.get("error", "")
    if response.status_code != 200:
        return observed
    job = body["job_id"]
    poll = ("/api/company-brain/import/" if flow == "import" else "/api/status/") + job
    limit = time.monotonic() + 35
    while True:
        status = client.get(poll).get_json()
        rid = body.get("run_id") or status.get("run_id")
        if status.get("status") in ("done", "error"):
            if not rid and flow == "report":
                rid = next((r["id"] for r in ms.list_runs(cid) if r.get("report_path") == job), None)
            run = ms.get_run(rid) if rid else None
            if run and run["status"] != "running":
                if (
                    flow == "import"
                    or run["status"] == "failed"
                    or finished_pdf(ms.report_pdf_path(cid, rid))
                ):
                    break
        if time.monotonic() > limit:
            raise TimeoutError("unconfirmed job or deliverable")
        time.sleep(0.015)
    observed.update(
        job_state=status["status"],
        run_state=run["status"],
        owned=run["company_id"] == cid,
        poll_denied=stranger.get(poll).status_code in (403, 404),
        calls=provider.calls,
        model_calls=provider.calls,
        model_input_tokens=provider.input_tokens,
        model_output_tokens=provider.output_tokens,
        recorded_cost_yuan=float((run or {}).get("total_cost_yuan") or 0.0),
        verification=status.get("verification", {}),
        steps=[
            {k: r.get(k) for k in ("step", "outcome")}
            for r in status.get("fusion", {}).get("steps", [])
        ],
    )
    if flow == "import":
        with db.session_scope() as session:
            rows = session.query(Metric).filter_by(run_id=rid).all()
            observed.update(
                metrics=sorted([[r.metric_name, f"{r.value:.2f}", r.period_label] for r in rows]),
                scoped=all(r.company_id == cid for r in rows),
                file_states=[r["status"] for r in status["files"]],
            )
        if req.get("repeat_read"):
            observed["stable"] = client.get(poll).get_json() == status
        observed["operator_review_items"] = sum(
            1 for item in observed["file_states"] if item != "done")
        return observed
    path = (
        {
            "report": "/api/reports",
            "ar": "/api/ar/result",
            "settlement": "/api/recon/result",
            "cash": "/api/cash/result",
            "market_intel": "/api/market-intel/result",
        }.get(flow, "/api/crossborder/" + flow + "/result")
        + "/"
        + str(rid)
    )
    result = client.get(path)
    doc = result.get_json()
    summary = doc.get("summary") or {}
    text = doc.get("final_report", "")
    observed.update(
        summary=summary,
        result=result.status_code,
        body=bool(text.strip()),
        recorded=doc.get("id") == rid and doc.get("status") == run["status"],
        denied=stranger.get(path).status_code in (403, 404),
        source_count=len(doc.get("sources", [])),
        excerpt=text[:320],
    )
    if req.get("repeat_read"):
        observed["stable"] = client.get(path).get_json() == doc
    if doc.get("download_url"):
        from pypdf import PdfReader

        file = client.get(doc["download_url"])
        raw = file.data
        pages = PdfReader(io.BytesIO(raw)).pages
        pdf_text = " ".join(p.extract_text() or "" for p in pages)
        observed.update(
            pdf=file.status_code == 200
            and raw.startswith(b"%PDF")
            and b"%%EOF" in raw[-128:]
            and bool(pdf_text.strip()),
            pdf_denied=stranger.get(doc["download_url"]).status_code in (403, 404),
            pdf_bytes=len(raw),
        )
        if flow == "settlement":
            fee = re.search(r"总手续费[^0-9]{0,12}([\d,]+\.\d\d)", pdf_text)
            observed["pdf_fee"] = fee[1].replace(",", "") if fee else None
        file.close()
    if flow in ("settlement", "ar"):
        sheet = client.get(doc["ledger_url"])
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(sheet.data), read_only=True)
        observed["ledger"] = bool(book.sheetnames)
        book.close()
        sheet.close()
        observed["ledger_denied"] = stranger.get(doc["ledger_url"]).status_code in (403, 404)
    if flow == "settlement":
        rows = ms.get_settlement_result(cid, rid)["exceptions"]
        observed.update(
            residuals=[f"{r['amount']:.2f}" for r in rows if r["layer"] == "L3"],
            unmatched=[r["ledger_ref"] for r in rows if r["layer"] == "L1" and r.get("ledger_ref")],
            bridge=doc["bridge"]["ok"],
            review=doc.get("review"),
        )
        observed["operator_review_items"] = len(rows)
    elif flow == "ar":
        rows = ms.get_ar_result(cid, rid)["invoices"]
        result_blob = ms.get_ar_result(cid, rid) or {}
        observed["open"] = {r["invoice_no"]: f"{r['open_balance']:.2f}" for r in rows}
        observed["sent"] = sum(d["status"] == "sent" for d in ms.list_deliveries(run_id=rid))
        observed["operator_review_items"] = len(result_blob.get("exceptions") or [])
    elif flow == "cash":
        observed.update(
            cash_date=doc["position"]["as_of"],
            crunch=bool(doc["crunch"]),
            out=f"{doc['runway']['weekly'][0]['out']:.2f}",
        )
        observed["operator_review_items"] = 1 if observed["crunch"] else 0
    elif flow == "market_intel":
        observed["urls"] = sorted(r["url"] for r in doc["sources"])
        observed["operator_review_items"] = 0
    elif flow == "report":
        parsed = status.get("documents", [])
        observed["parsed"] = [d.get("text", "").splitlines()[-1] for d in parsed if d.get("text")]
        fact = re.search(r"([a-z]+) (-?\d+)【1】", text)
        observed.update(
            metric=fact[1] if fact else "",
            value=fact[2] if fact else "",
            source=next((s["source_file"] for s in doc["sources"] if s["anchor"] == 1), ""),
        )
    else:
        flags = client.get(f"/api/crossborder/{flow}/flags?run_id={rid}").get_json()["flags"]
        observed.update(
            flags=sorted(r["cause"] for r in flags),
            review_count=provider.review_count,
            borrowed="发票审核" in summary.get("上游带入", "") and "收汇到账" in summary.get("上游带入", ""),
        )
        observed["operator_review_items"] = len(observed["flags"])
    return observed


def volume(count):
    """Measure the documented order handoff limit separately from HTTP scenario counts."""
    from agent_team import settlement_engine, settlement_templates

    records = {
        "bank": [{"交易日期": "2026-03-05", "收入金额": str(count)}],
        "platform": [
            {"商户订单号": str(i), "交易时间": "2026-03-01", "订单金额": "1", "结算金额": "1", "状态": "SUCCESS"}
            for i in range(count)
        ],
    }
    out = settlement_engine.reconcile_records(records, settlement_templates.load_pack("generic"))
    return {
        "gross": out["summary"]["应收"],
        "residual": out["summary"]["未解释差异"],
        "handoff": len(out["orders"]),
    }


if __name__ == "__main__":
    wire, sys.stdout = sys.stdout, sys.stderr
    sys.modules["readline"] = None
    ALLOWED_WRITE_ROOTS = tuple(
        os.path.realpath(value) for value in (
            os.environ.get(key) for key in
            ("HOME", "TMPDIR", "UPLOAD_DIR", "OUTPUT_DIR", "MEMORY_DIR", "DATA_DIR")
        ) if value
    )
    sys.addaudithook(offline)
    sys.path.insert(0, os.getcwd())
    import app
    from agent_team import (
        config,
        db,
        providers,
        metrics_store as ms,
        market_intel_engine,
        market_intel_search,
    )
    from agent_team import cash_position_orchestrator
    from agent_team.models import Metric, MIIntelPool

    app.app.testing = True
    app.limiter.enabled = False
    clients = {}
    routes = {r["id"]: r["endpoint"] for r in app.commerce_workflows.catalogue()["workflows"]}
    cash_position_orchestrator.date = SimulatedDate
    config.current_date_str = lambda: current["at"]
    for line in sys.stdin:
        try:
            request = json.loads(line)
            answer = volume(request["volume"]) if "volume" in request else inspect(request)
        except Exception as exc:
            traceback.print_exc()
            answer = {"worker_error": type(exc).__name__}
        print(json.dumps(answer, ensure_ascii=False, allow_nan=False), file=wire, flush=True)
