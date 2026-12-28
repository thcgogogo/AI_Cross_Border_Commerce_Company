"""
test_sellers_pay_pages.py — what a seller sees where their own key pays (config.sellers_pay).

  - Fusion asks several providers at once on the server's keys, so its page and every one of its
    routes are the owner's alone; the owner's questions use the server's keys, and nothing of that
    stays behind in the thread that answers the next request.
  - 设置 says what the key pays for, how to get one, and what the AI has cost this month.
  - The pages ask for a key before a file is chosen, and link to Fusion only for who may open it.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_sellers_pay_pages.py -v
"""
import os
import shutil
import subprocess
import sys
from datetime import timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_costs, config, db, metrics_store as ms, model_keys,  # noqa: E402
                        providers)
from agent_team.models import Run  # noqa: E402
from tests.test_sellers_pay import (KEY, MODELS, SELLER, _files, company, key, ok,  # noqa: E402,F401
                                    server_key, site, wire)  # noqa: F401

SERVER = {server_key(p) for p in config.PROVIDERS}
QUESTION = {"text": "你好", "models": ["qwen3.7-plus", "deepseek-v4-flash"]}


def _council_routes():
    for rule in app.app.url_map.iter_rules():
        if rule.rule.startswith("/api/fusion/"):
            url = rule.rule
            for name in rule.arguments:
                kind = "int:" if f"<int:{name}>" in url else ""
                url = url.replace(f"<{kind}{name}>", "1")
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                yield method, url


# ---------------------------------------------------------------------------
# Fusion
# ---------------------------------------------------------------------------
def test_every_route_of_it_refuses_a_seller(key):  # noqa: F811
    routes = list(_council_routes())
    assert len(routes) >= 10
    for method, url in routes:
        r = key.seller.open(url, method=method, json=QUESTION)
        assert r.status_code == 403 and r.get_json()["code"] == "owner_only", (method, url)
        assert app.app.test_client().open(url, method=method, json=QUESTION).status_code == 401
    assert key.wire.calls == []


def test_its_page_is_the_owners(site):  # noqa: F811
    for client in (site.seller, app.app.test_client()):
        r = client.get("/fusion")
        text = r.get_data(as_text=True)
        assert r.status_code == 403 and "只对站点所有者开放" in text and 'href="/chat"' in text
    assert site.owner.get("/fusion").status_code == 200


def test_the_owners_question_uses_the_servers_keys_and_leaves_nothing(site):  # noqa: F811
    body = ok(site.owner.post("/api/fusion/chat", json=QUESTION))
    assert body["fused"]
    assert {server_key("qwen"), server_key("deepseek")} <= site.wire.keys() <= SERVER
    assert providers.current_payer() is None
    asked = len(site.wire.calls)
    ok(site.seller.post("/api/fusion/chat", json=QUESTION), 403)
    ok(site.seller.post("/api/run", data={"goal": "x", **_files()}), 400)
    assert len(site.wire.calls) == asked


def test_an_error_inside_leaves_nothing_behind_either(site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(app.app.config, "PROPAGATE_EXCEPTIONS", False)
    monkeypatch.setitem(app.app.config, "TESTING", False)
    monkeypatch.setattr(app.providers, "model_available", lambda model: 1 / 0)
    assert site.owner.post("/api/fusion/chat", json=QUESTION).status_code == 500
    assert providers.current_payer() is None and not providers.server_pays()


def test_with_the_rule_off_everyone_may_ask_it(site, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    assert site.seller.get("/fusion").status_code == 200
    ok(site.seller.get("/api/fusion/conversations"))
    assert app.app.test_client().get("/fusion").status_code == 200
    assert ok(site.seller.get("/api/meta"))["fusion"] is True


def test_the_page_learns_whether_to_show_the_link(site):  # noqa: F811
    assert ok(site.seller.get("/api/meta"))["fusion"] is False
    assert ok(site.owner.get("/api/usage"))["is_owner"] is True
    assert ok(site.seller.get("/api/usage"))["is_owner"] is False


# ---------------------------------------------------------------------------
# 设置
# ---------------------------------------------------------------------------
def _page(client):
    page = ok(client.get("/api/model-keys"))
    return page, next(p for p in page["providers"] if p["key"] == "qwen")


def test_the_settings_of_a_seller_without_and_with_a_key(site):  # noqa: F811
    page, qwen = _page(site.seller)
    assert page["all"] is True and "「设置」" in page["missing"] and page["writer"] is None
    assert qwen["server"] is False and "经营周报" in qwen["uses"]       # never "the server's key"
    model_keys._store(SELLER, "qwen", "cn", KEY, True)
    page, qwen = _page(site.seller)
    assert page["missing"] == "" and page["writer"]["own"] is True
    assert set(qwen["models"]) == {config.get_model(m)["label"] for m in MODELS}


def test_the_settings_of_the_owner_and_with_the_rule_off(site, monkeypatch):  # noqa: F811
    for client, rule in ((site.owner, "1"), (site.seller, "0")):
        monkeypatch.setenv("SELLERS_PAY_FOR_AI", rule)
        page, qwen = _page(client)
        assert page["all"] is False and page["missing"] == "" and qwen["server"] is True
        assert "经营周报" not in qwen["uses"]


def test_the_guide_names_only_pages_of_alibaba(site):  # noqa: F811
    guide = _page(site.seller)[1]["guide"]
    text = "".join(guide["steps"]) + guide["free"]
    assert len(guide["steps"]) == 4
    for words in ("实名认证", "创建 API Key", "月度上限", "免费额度"):
        assert words in text
    for name, url in guide["pages"].items():
        assert f"「{name}」" in text and url.startswith("https://bailian.console.aliyun.com/")


@pytest.mark.parametrize("change, says", [
    ({"models": {"write": "qwen4-max", "small": "deepseek-v4-flash", "search": "qwen3.7-plus"}}, "a model is not in"),
    ({"models": {"write": "no-such-model", "small": "qwen3.8-flash", "search": "qwen3.7-plus"}}, "a model is not in"),
    ({"models": {"write": "qwen4-max"}}, "small")], ids=["other_provider", "unknown", "missing"])
def test_a_broken_list_of_models_stops_the_start(monkeypatch, change, says):
    rules = model_keys.pack()
    rules["providers"]["qwen"].update(change)
    monkeypatch.setattr(model_keys, "pack", lambda: rules)
    with pytest.raises(acq_costs.PackError, match=says):
        model_keys.validate_pack()


def test_the_cost_counts_this_month_and_this_account(site):  # noqa: F811
    mine, theirs = company(SELLER), company("other@example.com")
    runs = [ms.create_run(mine, "x"), ms.create_run(mine, "x"), ms.create_run(theirs, "x")]
    for run in runs:
        ms.finish_run(run, "succeeded", total_cost_yuan=1.25)
    with db.session_scope() as s:
        s.get(Run, runs[0]).started_at -= timedelta(days=40)
    cost = _page(site.seller)[0]["cost"]
    today = model_keys.operator_items.business_today()
    assert cost == {"month": f"{today.year} 年 {today.month} 月", "yuan": 1.25}


# ---------------------------------------------------------------------------
# The pages themselves
# ---------------------------------------------------------------------------
def _js(name):
    with open(os.path.join(ROOT, "frontend", "js", name), encoding="utf-8") as f:
        return f.read()


def test_the_link_to_fusion_is_shown_only_to_who_may_open_it():
    for name in ("main.js", "views/chat.js"):
        for line in _js(name).splitlines():
            if 'href="/fusion"' in line:
                assert "council() ?" in line or "state.meta.fusion ?" in line, line


def test_the_key_is_asked_for_before_a_file_is_chosen():
    for name in ("import_flow.js", "views/report_new.js", "views/onboarding.js"):
        assert "askForKey(" in _js(name).split("import {", 1)[1].split("askForKey", 1)[1], name


HARNESS = r"""
import assert from "node:assert";
let answer = {};
const api = { getModelKeys: async () => { if (answer instanceof Error) throw answer; return answer; } };
const esc = (s) => String(s).replace(/</g, "&lt;");
const cny = (n) => `¥${Number(n).toFixed(2)}`;
const isAuthError = () => false, renderErrorState = () => {}, requestLogin = () => {};
globalThis.location = { protocol: "https:", hostname: "x" };
/* PAGE */
const box = { innerHTML: "" };
answer = { missing: "" };
assert.equal(await askForKey(box), false); assert.equal(box.innerHTML, "");
answer = new Error("503");
assert.equal(await askForKey(box), false); assert.equal(box.innerHTML, "");
answer = { missing: "<b>请先填写" };
assert.equal(await askForKey(box), true);
assert(box.innerHTML.includes("&lt;b>请先填写") && box.innerHTML.includes('href="/settings"'));
assert.equal(noticeHTML(null), "");
assert(noticeHTML({ what: "一", why: "二", on: "三" }).includes("一二"));
const provider = { key: "qwen", label: "L", uses: "U", regions: [{ key: "cn", label: "R" }], limit: ["l", "https://l"],
  models: ["M1", "M2"], saved: null, server: false, guide: { steps: ["打开「A」和「B」"], free: "f", pages: { A: "https://a" } } };
const page = { all: true, missing: "没有密钥。", writer: null, notice: null, cost: { month: "十二月", yuan: 0.004 }, providers: [provider] };
let html = keysHTML(page);
assert(html.includes("填在下面就能用") && !html.includes("没有密钥。") && html.includes("不到 ¥0.01") && !html.includes(".env") && !html.includes("Fusion"));
assert(html.includes('「<a href="https://a"') && html.includes("「B」"));
provider.saved = { ok: true, last4: "1234", region: "cn", region_label: "R", checked_on: "x" };
assert(keysHTML(page).includes("没有密钥。"));            // one that cannot be read, say
html = keysHTML({ ...page, missing: "" });
assert(html.includes("M1、M2") && html.includes("以服务商的账单为准"));
html = keysHTML({ ...page, all: false, missing: "", writer: { label: "W", own: false } });
assert(html.includes("服务器 .env 里的密钥") && html.includes("Fusion"));
"""


def test_what_the_page_says():
    node = shutil.which("node")
    page = _js("views/model_keys.js")
    if not node:                                    # the evaluator has none
        assert "export async function askForKey" in page and "export const noticeHTML" in page
        return
    body = "\n".join(line for line in page.splitlines() if not line.startswith("import "))
    body = body.replace("export async function", "async function").replace("export const", "const")
    r = subprocess.run([node, "--input-type=module"], input=HARNESS.replace("/* PAGE */", body),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
