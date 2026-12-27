"""
test_qwen_models.py — the Alibaba models the app offers are those Alibaba has.

  - The chat uses a model on Alibaba's list by default.
  - Models that would think first are told to answer at once: their thinking counts towards the
    length of the answer, which could come back empty.
  - The catalogue knows which models are switched off, and when.

Network-free, no real model. Run from the project root:
    .venv/bin/python -m pytest tests/test_qwen_models.py -v
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import acq_writer, chat_agent, config, providers  # noqa: E402

NOW = ("qwen4-max", "qwen3.7-plus", "qwen3.8-flash")
QWEN = [m for m in config.MODEL_CHOICES if m["provider"] == "qwen"]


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


def test_nobody_writes_with_a_model_that_will_be_switched_off(monkeypatch):
    monkeypatch.delenv("CHAT_MODEL", raising=False)
    with providers.own_keys({"qwen": ("sk-made-up-for-tests-000a1b2", "https://example.test")}):
        assert chat_agent.model() == "qwen4-max"
        assert "retires" not in config.get_model(acq_writer.model())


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


def test_the_current_models_are_in_the_catalogue():
    assert set(NOW) <= {m["id"] for m in QWEN if "retires" not in m}
    assert "retires" not in QWEN[0]                     # the one picked by its provider's key
    assert {"qwen4-max", "qwen3.7-plus"} <= config.VISION_INPUT_MODELS
    assert {m["id"]: m["retires"] for m in config.MODEL_CHOICES if "retires" in m} == {
        "qwen-max": "2027-03-01", "qwen-plus": "2027-03-01", "qwen-vl-max": "2026-10-10"}
