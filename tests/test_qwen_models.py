"""
test_qwen_models.py — the Alibaba models the app offers are those Alibaba has.

  - The chat uses a model on Alibaba's list by default.
  - Models that would think first are told to answer at once: their thinking counts towards the
    length of the answer, which could come back empty.
  - Nothing uses a model that Alibaba no longer lists unless the seller names it, and Fusion does not
    offer one. The catalogue keeps them, for the names and costs of older chats and runs.

Network-free, no real model. Run from the project root:
    .venv/bin/python -m pytest tests/test_qwen_models.py -v
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_writer, chat_agent, config, db, fusion_runtime, providers  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402

NOW = ("qwen4-max", "qwen3.7-plus", "qwen3.8-flash")
OLD = {"qwen3.7-max", "qwen-max", "qwen-plus", "qwen-vl-max"}
QWEN = [m for m in config.MODEL_CHOICES if m["provider"] == "qwen" and m.get("kind", "text") == "text"]
KEYS = {"qwen": ("sk-made-up-for-tests-000a1b2", "https://example.test")}


@pytest.fixture
def sent(monkeypatch):
    """What would go to the provider."""
    import openai
    calls = []

    class Client:
        def __init__(self, **_kw):
            self.chat = self.completions = self

        def create(self, **kw):
            calls.append(kw)
            message = type("M", (), {"content": "ok", "tool_calls": None})()
            return type("R", (), {"choices": [type("C", (), {"message": message, "finish_reason": "stop"})()],
                                  "usage": None})()

    monkeypatch.setattr(openai, "OpenAI", Client)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-made-up-for-tests-000a1b2")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-made-up-for-tests-000a1b2")
    return calls


def test_the_chat_uses_a_model_that_alibaba_has(monkeypatch):
    monkeypatch.delenv("CHAT_MODEL", raising=False)
    row = config.get_model(config.chat_model())
    assert row["id"] == "qwen4-max" and "retires" not in row
    assert config.cost_cny(row["id"], 1_000_000, 0) == pytest.approx(10, abs=0.01)
    assert config.cost_cny(row["id"], 0, 1_000_000) == pytest.approx(30, abs=0.01)
    monkeypatch.setenv("CHAT_MODEL", "qwen3.8-flash")
    assert config.chat_model() == "qwen3.8-flash"


def test_no_part_of_the_app_picks_a_model_that_alibaba_does_not_list(monkeypatch):
    for name in ("CHAT_MODEL", "ACQ_WRITER_MODEL", "DOMESTIC_WEB_SEARCH_MODEL", "FUSION_WORKFLOW_MODELS"):
        monkeypatch.delenv(name, raising=False)
    with providers.own_keys(KEYS):
        assert (chat_agent.model(), acq_writer.model()) == ("qwen4-max", "qwen4-max")
    monkeypatch.setenv("TEAM_MODEL_PRESET", "domestic")
    assert config.effective_model("research_agent") == "qwen3.7-plus"          # Alibaba lets it search
    monkeypatch.setattr(providers, "model_available", lambda m: config.provider_for(m) == "qwen")
    assert fusion_runtime.workflow_models() == ["qwen4-max"]


def test_fusion_offers_only_models_that_alibaba_lists(monkeypatch, tmp_path):
    db.init_db(str(tmp_path / "fusion.db"))
    store = CustomerStore()
    monkeypatch.setattr(app, "CUSTOMERS", store)
    seller = store.create_account("Seller", "seller@example.com", "Test1234pw")
    client = app.app.test_client()
    with client.session_transaction() as session:
        session["customer_id"] = seller["id"]
    offered = {m["id"]: m for m in client.get("/api/fusion/models").get_json()["models"]}
    assert {name for name, m in offered.items() if m["provider"] == "qwen"} == set(NOW)
    assert offered["qwen4-max"]["vision"] and offered["qwen3.7-plus"]["search"]

    page = open(os.path.join(ROOT, "frontend", "js", "views", "fusion.js"), encoding="utf-8").read()
    presets = [re.findall(r'"([^"]+)"', line) for line in re.findall(r"^const (?:QUALITY|BUDGET) = .*$", page, re.M)]
    assert len(presets) == 2 and all(set(preset) <= set(offered) for preset in presets)
    server = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    for text in (page, server):
        named = re.findall(r"支持\W*视觉的模型（如 ([^）]+)）", text)
        assert named and set(named) <= {m["label"] for m in offered.values() if m["vision"]}


@pytest.mark.parametrize("model", NOW)
def test_it_answers_at_once(sent, model):
    providers.gateway_chat(model, [{"role": "user", "content": "hi"}])
    providers.gateway_chat(model, [{"role": "user", "content": "hi"}], web_search=True)
    providers.gateway_chat_with_tools(model, [{"role": "user", "content": "hi"}], [], lambda *_a: "")
    assert [call["extra_body"] for call in sent] == [
        {"enable_thinking": False}, {"enable_search": True, "enable_thinking": False},
        {"enable_thinking": False}]


@pytest.mark.parametrize("model", ["qwen-plus", "qwen-max", "qwen3.7-max", "deepseek-v4-flash"])
def test_the_others_are_called_as_before(sent, model):
    providers.gateway_chat(model, [{"role": "user", "content": "hi"}])
    assert "extra_body" not in sent[0]


def test_the_catalogue_says_which_models_are_old():
    assert {m["id"] for m in QWEN if m.get("listed", True)} == set(NOW) and QWEN[0]["id"] == "qwen4-max"
    assert {m["id"] for m in QWEN if not m.get("listed", True)} == OLD
    assert all(m["label"] and config.cost_cny(m["id"], 1000, 1000) > 0 for m in QWEN)      # older runs
    assert {"qwen4-max", "qwen3.7-plus"} <= config.VISION_INPUT_MODELS
    assert {m["id"]: m["retires"] for m in config.MODEL_CHOICES if "retires" in m} == {
        "qwen-max": "2027-03-01", "qwen-plus": "2027-03-01", "qwen-vl-max": "2026-10-10"}
