"""
test_sellers_pay.py — each seller's own key pays for the AI (config.sellers_pay).

The heart of it: every feature that asks a model is run as an invented seller, on a server that
has a key of every provider in .env, and none of those keys may be used. The programs of the
providers are replaced by one that notes whose key each call carried, and to which address.

  - Requests and the threads they start: reports, finance checks, market news, the history import,
    the first report of the wizard, the writers of 商品素材 and 获客, 聊天.
  - Two sellers at the same moment, each with a key; one whose key cannot be read; none at all.
  - The owner is served as before, and with the rule off so is everybody.
  - A call that does not say for whom it runs is refused, and so is every way around the one door.

Timed work is in test_sellers_pay_timed.py, the pages and Fusion in test_sellers_pay_pages.py.
Network-free, no real model, every key here is made up. Run from the project root:

    .venv/bin/python -m pytest tests/test_sellers_pay.py -v
"""
import ast
import glob
import json
import os
import re
import sys
import threading
import time
from types import SimpleNamespace

import anthropic
import openai
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (config, db, fusion_runtime, metrics_store as ms, model_keys,  # noqa: E402
                        providers, usage, workflow_chassis)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.llm import LLMClient, LLMError  # noqa: E402
from agent_team.models import Run  # noqa: E402
from tests import test_acquisition_ads as ads  # noqa: E402
from tests import test_acquisition_listing as listing  # noqa: E402
from tests import test_acquisition_outreach as outreach  # noqa: E402
from tests import test_discover_ideas as ideas  # noqa: E402
from tests import test_workflow_finish_order as runs  # noqa: E402

OWNER, SELLER, OTHER = "owner@example.com", "seller@example.com", "other@example.com"
KEY, KEY_2 = "sk-made-up-of-the-seller-01", "sk-made-up-of-the-other-02"
CN = "https://dashscope.aliyuncs.com/compatible-mode/v1"
INTL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
WAIT = 60
NO_KEY = "「设置」"
MODELS = {"qwen4-max", "qwen3.8-flash", "qwen3.7-plus"}


def server_key(provider):
    return f"sk-made-up-of-the-server-{provider}"


class Wire:
    """Stands in for every provider."""

    def __init__(self):
        self.calls = []             # (key, address, model, the words sent)
        self.error = None           # what the provider answers instead, when it refuses
        self.answers = []           # [(words of the question, the answer)], the first that fits

    def openai(self, *, api_key, base_url, **_options):
        def create(**asked):
            text = self._answer(api_key, base_url, asked["model"], asked["messages"])
            message = SimpleNamespace(content=text, tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message, finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=500))
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    def claude(self, *, api_key, **_options):
        class Stream:
            def __init__(stream, **asked):
                stream.text = self._answer(api_key, "anthropic", asked["model"],
                                           [asked.get("system"), *asked["messages"]])

            def __enter__(stream):
                return stream

            def __exit__(stream, *_error):
                return False

            def get_final_message(stream):
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text=stream.text)],
                    stop_reason="end_turn", usage=SimpleNamespace(input_tokens=10, output_tokens=5))
        return SimpleNamespace(messages=SimpleNamespace(stream=Stream))

    def _answer(self, key, base, model, messages):
        words = json.dumps(messages, ensure_ascii=False, default=str)
        self.calls.append((key, base, model, words))
        if self.error:
            raise self.error
        found = next((a for says, a in self.answers if says in words), "# 报告\n\n- 本期数据已核对。\n")
        return found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)

    def keys(self):
        return {key for key, *_ in self.calls}

    def models(self):
        return {model for _k, _b, model, _w in self.calls}


@pytest.fixture
def wire(monkeypatch):
    fake = Wire()
    monkeypatch.setattr(openai, "OpenAI", fake.openai)
    monkeypatch.setattr(anthropic, "Anthropic", fake.claude)
    return fake


@pytest.fixture
def site(tmp_path, monkeypatch, wire):
    """A server with a key of every provider, the rule on, its owner and two sellers."""
    db.init_db(str(tmp_path / "brain.db"))
    for name in ("UPLOAD_DIR", "MEMORY_DIR", "OUTPUT_DIR"):
        monkeypatch.setattr(app, name, str(tmp_path / name.lower()))
    monkeypatch.setenv("MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(ms, "UPLOADS_DIR", str(tmp_path / "company_uploads"))
    monkeypatch.setattr(ms, "REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", f"{SELLER},{OTHER}")
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "1")
    for name, p in config.PROVIDERS.items():
        if name != "ollama":
            monkeypatch.setenv(p["env_key"], server_key(name))
    clients = {email: ads._client(email) for email in (OWNER, SELLER, OTHER)}
    return SimpleNamespace(wire=wire, owner=clients[OWNER], seller=clients[SELLER],
                           other=clients[OTHER])


@pytest.fixture
def key(site):
    """The seller's own key."""
    model_keys._store(SELLER, "qwen", "cn", KEY, True)
    return site


def _files():
    return {"files": runs._csv(["日期", "销售额"], ["2026-06-01", "100"])}


def company(email):
    return ms.get_or_create_company(email)


def _count(table):
    with db.session_scope() as s:
        return s.query(table).count()


def ok(r, status=200):
    assert r.status_code == status, r.get_data(as_text=True)[:600]
    return r.get_json()


def until(look, what):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        found = look()
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError(f"{what} never ended")


def finished(client, job_id):
    def look():
        snap = client.get(f"/api/status/{job_id}").get_json()
        return snap if snap["status"] in ("done", "error") else None
    return until(look, "the run")


def paid_by_the_seller(wire, key=KEY, base=CN):
    assert wire.calls, "no model was asked at all"
    assert {(k, b) for k, b, *_ in wire.calls} == {(key, base)}
    assert wire.models() <= MODELS


# ---------------------------------------------------------------------------
# Every feature that asks a model: how a seller starts it, and how it ends
# ---------------------------------------------------------------------------
def _run(workflow):
    def start(client, wire, monkeypatch):
        body = ok(runs.WORKFLOWS[workflow][0](client, monkeypatch))
        snap = finished(client, body["job_id"])
        assert snap["status"] == "done", snap
        return snap
    return start


def _import(client, wire, monkeypatch):
    wire.answers = [("", "[]")]
    assert ok(client.post("/api/company-brain/import/estimate", data=_files()))["estimated_cost"] > 0
    job = ok(client.post("/api/company-brain/import", data=_files()))["job_id"]
    end = until(lambda: (lambda j: j if j["status"] != "running" else None)(
        ok(client.get(f"/api/company-brain/import/{job}"))), "the import")
    assert end["status"] == "done", end


def _first_report(client, wire, monkeypatch):
    ok(client.post("/api/onboarding/demo-data"))
    snap = finished(client, ok(client.post("/api/onboarding/generate"))["job_id"])
    assert snap["status"] == "done", snap


def _listing(client, wire, monkeypatch):
    wire.answers = [("", listing.GOOD)]
    ok(client.post("/api/acquisition/products", json=ads.PRODUCT))
    ok(client.post(listing.URL, data={**listing.CURRENT, "supplier": "6 mm thick TPE yoga mat"}))
    ok(client.post(f"{listing.URL}/draft"), 202)
    page = until(lambda: (lambda p: p if p["state"] != "writing" else None)(
        ok(client.get(listing.PAGE_URL))), "the draft")
    assert page["state"] == "draft" and not page["error"], page["error"]


def _supplier(client, wire, monkeypatch):
    wire.answers = [("", {"facts": [{"fact": "6 mm thick TPE", "quote": "6 mm thick TPE"}]})]
    ok(client.post("/api/acquisition/products", json=ads.PRODUCT))
    ok(client.post(listing.URL, data={**listing.CURRENT, "supplier": "6 mm thick TPE yoga mat"}))
    ok(client.post(f"{listing.URL}/facts"), 202)
    until(lambda: ok(client.get(listing.PAGE_URL)).get("found"), "the search for facts")


def _message(client, wire, monkeypatch):
    wire.answers = [("", {"message": outreach.GOOD, "chinese": "中文"})]
    outreach._product(client)
    outreach._facts(client)
    outreach._add(client)
    outreach._call(client, f"/{outreach._id(client)}/draft", status=202)
    until(lambda: outreach._find(outreach._page(client))[1]["message"].get("text"), "the message")


def _sorting(client, wire, monkeypatch):
    wire.answers = [("", ideas.SAID)]
    page = ideas._paste(client)
    ideas._sort(client, page)
    until(lambda: ideas._by_word(ok(client.get(ideas.LIST_URL)).get("ideas") or ok(
        client.get(ideas.URL)))["neck fan"].get("kind"), "the sorting")


def _question(client, wire, monkeypatch):
    wire.answers = [("", {"do": "answer", "text": "先看广告。", "show": []})]
    chat = ok(client.post("/api/chat/ask", json={"question": "哪些广告在浪费钱？"}), 202)["id"]
    until(lambda: (lambda c: c if not c["writing"] else None)(
        ok(client.get(f"/api/chat/{chat}"))), "the answer")


FEATURES = {
    "report": _run("report"), "recon": _run("recon"), "ar": _run("ar"), "cash": _run("cash"),
    "market_intel": _run("market_intel"), "import": _import, "first_report": _first_report,
    "listing": _listing, "supplier": _supplier, "message": _message, "sorting": _sorting,
    "chat": _question}


@pytest.mark.parametrize("feature", FEATURES)
def test_the_sellers_key_pays_for_it_and_no_other(key, monkeypatch, feature):
    FEATURES[feature](key.seller, key.wire, monkeypatch)
    paid_by_the_seller(key.wire)


@pytest.mark.parametrize("feature", ["report", "recon", "ar", "cash", "market_intel", "import"])
def test_a_council_of_several_models_is_never_asked_for_a_seller(key, monkeypatch, feature):
    monkeypatch.setenv("FUSION_WORKFLOWS", "all")
    monkeypatch.setattr(fusion_runtime, "run_council", lambda *a, **k: pytest.fail("a council"))
    FEATURES[feature](key.seller, key.wire, monkeypatch)
    paid_by_the_seller(key.wire)


def test_the_cross_border_checks_ask_no_model_for_a_seller(key, monkeypatch):
    monkeypatch.setenv("FUSION_WORKFLOWS", "all")
    _run("threeflow")(key.seller, key.wire, monkeypatch)
    assert key.wire.calls == []


def test_the_address_is_that_of_the_keys_region(site, monkeypatch):
    model_keys._store(SELLER, "qwen", "intl", KEY, True)
    _run("report")(site.seller, site.wire, monkeypatch)
    paid_by_the_seller(site.wire, base=INTL)


def test_each_kind_of_work_has_its_model(key, monkeypatch):
    _run("report")(key.seller, key.wire, monkeypatch)
    assert key.wire.models() == MODELS          # writing, small jobs and the search


# ---------------------------------------------------------------------------
# Two sellers at the same moment
# ---------------------------------------------------------------------------
def test_two_sellers_at_once_never_pay_for_each_other(key, monkeypatch):
    model_keys._store(OTHER, "qwen", "intl", KEY_2, True)
    # Each call waits until both sellers have one on its way, as long as both are still at work.
    both, real = threading.Barrier(2), key.wire._answer

    def together(*asked):
        try:
            both.wait(1)
        except threading.BrokenBarrierError:
            pass
        return real(*asked)
    key.wire._answer = together
    jobs = []
    for client, shop in ((key.seller, "店铺甲"), (key.other, "店铺乙")):
        jobs.append((client, ok(client.post("/api/run", content_type="multipart/form-data", data={
            "goal": f"生成{shop}的经营周报",
            "files": runs._csv(["日期", "销售额"], ["2026-06-01", "100"])}))["job_id"]))
    for client, job in jobs:
        assert finished(client, job)["status"] == "done"
    whose = {(shop, k, b) for k, b, _m, words in key.wire.calls
             for shop in ("店铺甲", "店铺乙") if shop in words}
    assert whose == {("店铺甲", KEY, CN), ("店铺乙", KEY_2, INTL)}
    assert key.wire.keys() == {KEY, KEY_2}
    assert providers.current_payer() is None and providers.own_providers() == set()


# ---------------------------------------------------------------------------
# Without a key that can pay
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ["recon", "ar", "cash", "threeflow"])
def test_figures_come_without_a_key(site, monkeypatch, workflow):
    snap = _run(workflow)(site.seller, site.wire, monkeypatch)
    assert site.wire.calls == []
    report = snap["final_report"]
    assert report.strip()
    if workflow != "threeflow":                 # its report never had words by a model
        assert "在「设置」填写你自己的阿里云（千问）密钥后，还会有 AI 写的文字说明" in report
    run = ms.get_run(snap["run_id"])
    assert run["status"] == "succeeded" and not run["total_cost_yuan"]


ASKED_FIRST = {
    "report": ("/api/run", lambda: {"data": {"goal": "周报", **_files()}}),
    "estimate": ("/api/company-brain/import/estimate", lambda: {"data": _files()}),
    "import": ("/api/company-brain/import", lambda: {"data": _files()}),
    "first_report": ("/api/onboarding/generate", dict),
    "chat": ("/api/chat/ask", lambda: {"json": {"question": "哪些广告在浪费钱？"}}),
    "listing": (f"{listing.URL}/draft", dict),
}


@pytest.mark.parametrize("what", ASKED_FIRST)
def test_work_that_needs_a_model_asks_for_a_key_before_it_starts(site, tmp_path, what):
    ok(site.seller.post("/api/acquisition/products", json=ads.PRODUCT))
    ok(site.seller.post(listing.URL, data=listing.CURRENT))
    ok(site.seller.post("/api/onboarding/demo-data"))
    before = _count(Run)
    url, options = ASKED_FIRST[what]
    r = ok(site.seller.post(url, **options()), 400)
    assert r["code"] == "no_models_configured" and NO_KEY in r["error"]
    assert ".env" not in r["error"] and "API_KEY" not in r["error"]
    assert site.wire.calls == []
    assert _count(Run) == before


def test_a_key_that_cannot_be_read_stops_the_work_and_spends_nothing(key, monkeypatch):
    with open(model_keys._path(SELLER, "qwen"), "wb") as f:
        f.write(b"broken")
    r = ok(key.seller.post("/api/run", data={"goal": "周报", **_files()}), 400)
    assert "读不出来" in r["error"]
    snap = _run("recon")(key.seller, key.wire, monkeypatch)
    assert "读不出来" in snap["final_report"] and key.wire.calls == []


def test_a_key_that_no_writing_model_has_counts_as_none(site):
    model_keys._store(SELLER, "bytedance", "cn", KEY, True)
    assert NO_KEY in ok(site.seller.post("/api/run", data={"goal": "周报", **_files()}), 400)["error"]
    assert site.wire.calls == []


# ---------------------------------------------------------------------------
# What Alibaba refuses
# ---------------------------------------------------------------------------
OVERDUE = openai.OpenAIError(f"Error code: 400 - Arrearage: account of {KEY} is overdue")


@pytest.mark.parametrize("workflow", ["recon", "ar", "cash", "market_intel"])
def test_a_refused_key_leaves_the_figures_and_says_why(key, monkeypatch, workflow):
    key.wire.error = OVERDUE
    snap = _run(workflow)(key.seller, key.wire, monkeypatch)
    paid_by_the_seller(key.wire)
    why = next(r["tell"] for r in model_keys.pack()["providers"]["qwen"]["refusals"]
               if "Arrearage" in r["says"])
    assert why in snap["final_report"] and KEY not in json.dumps(snap)


def test_a_report_that_was_refused_says_why_in_plain_words(key):
    key.wire.error = OVERDUE
    job = ok(key.seller.post("/api/run", data={"goal": "周报", **_files()}))["job_id"]
    snap = finished(key.seller, job)
    assert snap["status"] == "error" and "阿里云" in snap["error"]
    assert KEY not in json.dumps(snap) and "KeyRefused" not in snap["error"]
    paid_by_the_seller(key.wire)


# ---------------------------------------------------------------------------
# The owner, and the rule switched off
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ["report", "recon", "ar", "cash", "market_intel"])
def test_the_servers_keys_pay_for_the_owner(site, monkeypatch, workflow):
    monkeypatch.setenv("OWNER_EMAIL", OWNER)
    _run(workflow)(site.owner, site.wire, monkeypatch)
    assert site.wire.keys() and site.wire.keys() <= {server_key(p) for p in config.PROVIDERS}


def test_the_owner_is_the_first_account_when_none_is_named(site, monkeypatch):
    _run("recon")(site.owner, site.wire, monkeypatch)
    assert site.wire.keys() and site.wire.keys() <= {server_key(p) for p in config.PROVIDERS}


def test_an_owner_who_has_no_account_gives_the_keys_to_nobody(site, monkeypatch):
    monkeypatch.setenv("OWNER_EMAIL", "nobody@example.com")
    for client in (site.owner, site.seller):
        ok(client.post("/api/run", data={"goal": "周报", **_files()}), 400)
    assert site.wire.calls == []


def test_with_the_rule_off_nothing_changes(site, monkeypatch):
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    model_keys._store(SELLER, "qwen", "cn", KEY, True)
    _run("report")(site.seller, site.wire, monkeypatch)
    assert site.wire.keys() <= {server_key(p) for p in config.PROVIDERS} and site.wire.calls


@pytest.mark.parametrize("env, setting, on", [
    ("production", None, True), ("production", "", True), ("production", "0", False),
    ("development", None, False), ("development", "1", True), (None, None, False)],
    ids=["server", "server_blank", "server_off", "computer", "computer_on", "unset"])
def test_where_the_rule_is_on(monkeypatch, env, setting, on):
    for name, value in (("APP_ENV", env), ("SELLERS_PAY_FOR_AI", setting)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    assert config.sellers_pay() is on


# ---------------------------------------------------------------------------
# It fails closed
# ---------------------------------------------------------------------------
CLAUDE, QWEN, DEEPSEEK = config.SONNET, "qwen4-max", "deepseek-v4-flash"
ASK = [{"role": "user", "content": "x"}]


@pytest.mark.parametrize("model", [CLAUDE, QWEN, DEEPSEEK])
@pytest.mark.parametrize("call", [
    lambda m: providers.ModelRouter().complete("s", "x", model=m),
    lambda m: providers.ModelRouter().complete_with_tools("s", "x", [], None, model=m),
    lambda m: providers.gateway_chat(m, ASK),
    lambda m: providers.gateway_chat_with_tools(m, ASK, [], None)],
    ids=["complete", "tools", "gateway", "gateway_tools"])
def test_a_call_for_nobody_is_refused(site, call, model):
    with pytest.raises(LLMError):
        call(model)
    assert site.wire.calls == []


def test_the_claude_client_itself_gets_no_key(site):
    with pytest.raises(LLMError):
        LLMClient()
    assert site.wire.calls == []


def test_a_client_made_for_the_owner_does_not_serve_a_seller(site):
    router = providers.ModelRouter()
    with model_keys.account(company(OWNER)):
        router.complete("s", "x", model=CLAUDE)
    model_keys._store(SELLER, "qwen", "cn", KEY, True)
    with model_keys.account(company(SELLER)):
        router.complete("s", "x", model=CLAUDE)
    assert [k for k, *_ in site.wire.calls] == [server_key("anthropic"), KEY]
    with pytest.raises(LLMError):
        router.complete("s", "x", model=CLAUDE)
    assert len(site.wire.calls) == 2


def test_a_thread_that_forgets_the_account_is_refused(key):
    said = []

    def work():
        try:
            providers.ModelRouter().complete("s", "x", model=QWEN)
        except LLMError as e:
            said.append(str(e))
    with model_keys.account(company(OWNER)):
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
    assert said == [providers.NOBODY] and key.wire.calls == []


def test_no_account_at_all_gets_no_key(site):
    assert model_keys.missing(None) == providers.NOBODY
    with model_keys.account(None):
        assert not any(providers.server_key(p) for p in config.PROVIDERS)


def test_the_payer_is_gone_after_an_error(key):
    with pytest.raises(ValueError):
        with model_keys.account(company(SELLER)):
            raise ValueError("x")
    assert providers.current_payer() is None and providers.own_providers() == set()


# ---------------------------------------------------------------------------
# There is one door to the server's keys
# ---------------------------------------------------------------------------
def _sources():
    for path in [os.path.join(ROOT, "app.py"), os.path.join(ROOT, "scheduler.py"),
                 *sorted(glob.glob(os.path.join(ROOT, "agent_team", "*.py")))]:
        with open(path, encoding="utf-8") as f:
            yield os.path.relpath(path, ROOT), f.read()


def _calls(source, *names):
    """How often a file calls one of these, by the last part of the name."""
    return sum(isinstance(n, ast.Call) and getattr(
        n.func, "attr", getattr(n.func, "id", "")) in names for n in ast.walk(ast.parse(source)))


def test_only_two_files_open_a_connection_to_a_provider():
    # app.py asks for the list of Claude models when the app starts, with the owner's key.
    assert {name for name, text in _sources() if _calls(text, "OpenAI", "Anthropic")} == {
        "app.py", os.path.join("agent_team", "providers.py"), os.path.join("agent_team", "llm.py")}
    assert _calls(dict(_sources())["app.py"], "OpenAI", "Anthropic") == 1


def test_only_one_function_reads_a_key_of_the_server():
    env_keys, by_name, by_table = {p["env_key"] for p in config.PROVIDERS.values()}, [], []
    for name, text in _sources():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.Call, ast.Subscript)) and env_keys & {
                    a.value for a in ast.iter_child_nodes(node) if isinstance(a, ast.Constant)
                    and isinstance(a.value, str)}:
                by_name.append((name, ast.unparse(node)))
            if isinstance(node, ast.FunctionDef):
                body = ast.unparse(node)
                if "env_key" in body.replace("_env_key(", "") and re.search(r"environ|getenv|_env\(", body):
                    by_table.append(f"{name} {node.name}")
    # app.py asks for the list of Claude models when it starts; config.py makes *_BASE_URL of it.
    assert by_name == [("app.py", "os.environ.get('ANTHROPIC_API_KEY')")]
    assert sorted(by_table) == [
        os.path.join("agent_team", "config.py") + " provider_base_url",
        os.path.join("agent_team", "providers.py") + " _env_key"]


# Where a model is asked. A new place needs a case in FEATURES above, or in the tests of timed
# work or of Fusion, before it is written down here.
ASKING = {"app.py", *(os.path.join("agent_team", f"{name}.py") for name in (
    "acq_writer", "ar_orchestrator", "base_agent", "cash_position_orchestrator", "chat_agent",
    "crossborder_orchestrator", "experience", "fusion_runtime", "fusion_tools",
    "market_intel_orchestrator", "metrics_store", "orchestrator", "providers",
    "settlement_orchestrator", "verification", "workflow_chassis", "workflow_fusion"))}


def test_every_place_that_asks_a_model_is_known():
    assert {name for name, text in _sources() if _calls(
        text, "complete", "complete_with_tools", "gateway_chat", "gateway_chat_with_tools",
        "run_council", "chat_tools", "ask_json", "audit_report_result", "ModelRouter",
        "LLMClient")} <= ASKING


# ---------------------------------------------------------------------------
# What it cost
# ---------------------------------------------------------------------------
def test_the_cost_is_that_of_the_model_that_ran(key, monkeypatch):
    seen = []
    monkeypatch.setattr(usage, "model_call", lambda run, model, i, o, **_: seen.append((model, i, o)))
    snap = _run("report")(key.seller, key.wire, monkeypatch)
    assert {m for m, *_ in seen} == MODELS and len(seen) == len(key.wire.calls)
    due = sum(config.cost_cny(m, i, o) for m, i, o in seen)
    assert due > 0
    assert ms.get_run(snap["run_id"])["total_cost_yuan"] == pytest.approx(due, abs=0.01)
    shown = ok(key.seller.get("/api/model-keys"))["cost"]
    assert shown["yuan"] == pytest.approx(due, abs=0.01)
    assert ok(key.other.get("/api/model-keys"))["cost"]["yuan"] == 0


def test_the_words_under_a_report_without_a_model():
    text = workflow_chassis.no_words(providers.NO_KEY)
    assert text.startswith("> ") and "密钥" in text
    assert "欠费" in workflow_chassis.no_words("账户欠费了。")
