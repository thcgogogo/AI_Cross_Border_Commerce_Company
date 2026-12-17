"""Disposable child. Observe application behaviour, never score it or load labels."""

import datetime
import json
import os
from pathlib import Path
import sys


def local_only(event, args):
    # A guard against accidental network use in Python, not a system sandbox.
    if event in ("socket.connect", "socket.bind"):
        address = args[1]
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise PermissionError("Only local test sockets are permitted")


def finance(name, records):
    from agent_team import (ar_aging_engine, ar_templates, cash_position_engine, cash_templates,
                            invoice_audit_engine, rebate_engine, settlement_engine,
                            settlement_templates, threeflow_engine, vatexempt_engine)

    if name == "settlement":
        result = settlement_engine.reconcile_records(records, settlement_templates.load_pack("generic"))
        return {**result["summary"], "bridge": result["bridge"]["ok"],
                "residuals": [r["amount"] for r in result["exceptions"] if r["layer"] == "L3"]}
    if name == "ar":
        return ar_aging_engine.aging_from_records(
            records, ar_templates.load_pack("通用"), as_of="2026-06-30")["summary"]
    if name == "cash":
        result = cash_position_engine.project_cash(
            as_of=datetime.date(2026, 6, 22),
            assumptions=cash_templates.merged_assumptions("9810", {"fx_rate": 7.2, "buffer_cny": 0}),
            hub={"settlement": None, "rebate": None},
            manual={**cash_templates.default_manual_inputs(), **records})
        return {**result["runway"]["weekly"][0], "available_now": result["position"]["available_now"]}
    engine = {"rebate": rebate_engine, "threeflow": threeflow_engine,
              "invoice": invoice_audit_engine, "vatexempt": vatexempt_engine}[name]
    return engine.check_records(records, period_label="2026-06")["summary"]


def observe(inputs):
    import app

    app.app.testing = True
    app.limiter.enabled = False
    owner = app.CUSTOMERS.create_account("Synthetic", "seller@example.test", "sample-only")
    anon = app.app.test_client()
    client = app.app.test_client()
    with client.session_transaction() as session:
        session["customer_id"] = owner["id"]

    def catalogue(setting):
        os.environ["FUSION_WORKFLOWS"] = setting
        return client.get("/api/workflows").get_json()["workflows"]

    disabled = {r["id"]: r["fusion_enabled"] for r in catalogue("")}
    enabled = catalogue("all")
    active = {r["id"]: r for r in enabled}
    result = {"catalogue": sorted(r["id"] for r in enabled)}
    for name, path in inputs["workflows"].items():
        item = active.get(name, {})
        response = client.post("/api/fusion/chat", json={"text": "/workflow " + name})
        result["workflow." + name] = {
            "endpoint": item.get("endpoint"), "anonymous": anon.post(path).status_code,
            "command": (response.get_json() or {}).get("workflow", {}).get("id")
            if response.status_code == 200 else None,
            "off": disabled.get(name), "on": item.get("fusion_enabled"),
        }

    watchlist = "/api/market-intel/watchlist"
    saved = client.post(watchlist, json={"platforms": ["amazon"], "markets": ["US"],
                                        "keywords": ["synthetic-owner-marker"]})
    if saved.status_code != 200:
        raise RuntimeError("Could not prepare synthetic watchlist")
    other = app.CUSTOMERS.create_account("Other", "other@example.test", "other-sample")
    second = app.app.test_client()
    with second.session_transaction() as session:
        session["customer_id"] = other["id"]
    own = client.get(watchlist)
    foreign = second.get(watchlist)
    result["isolation.watchlist"] = [own.status_code, foreign.status_code,
                                     b"synthetic-owner-marker" in own.data,
                                     b"synthetic-owner-marker" in foreign.data]
    result["market_intel.status"] = []
    for mode, flag in (("disabled", "0"), ("waiting", "1")):
        os.environ["MI_ENABLED"] = flag
        config = client.get(watchlist).get_json()
        response = client.post("/api/market-intel/run", json={})
        body = response.get_json()
        result["market_intel.status"].append(response.status_code)
        result["market_intel." + mode] = {
            "enabled": config.get("enabled"), "code": body.get("code"),
            "setup_hint": "MI_ENABLED" in body["error"],
        }

    for case, (records, fields) in inputs["cases"].items():
        data = finance(case.split(".")[0], records)
        result[case] = {field: data[field] for field in fields}
    return result


if __name__ == "__main__":
    sys.modules["readline"] = None  # Avoid loading optional native readline during pytest.
    sys.addaudithook(local_only)
    sys.path.insert(0, os.getcwd())
    if sys.argv[1] == "pytest":
        import pytest
        sys.exit(pytest.main(sys.argv[2:]))
    result = observe(json.load(sys.stdin))
    Path(sys.argv[1]).write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
