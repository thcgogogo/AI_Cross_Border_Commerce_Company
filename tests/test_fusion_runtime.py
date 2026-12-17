"""Exercise Fusion without provider keys, credentials, network calls or business writes."""
import json
import multiprocessing
import threading

import pytest

from agent_team import fusion_runtime as runtime


MEMBERS = ["deepseek-v4-flash", "qwen-plus"]
MESSAGES = [{"role": "system", "content": "Return the specified JSON."},
            {"role": "user", "content": "Seller A, batch 032, refund EUR 500."}]


@pytest.fixture(autouse=True)
def isolated_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(runtime.providers, "model_available", lambda model: True)


def _reply(text="{}", **extra):
    return {"text": text, "input_tokens": 11, "output_tokens": 1, **extra}


def test_judge_uses_role_and_original_evidence_and_meters_every_call():
    calls = []
    def gateway(model, messages, **opts):
        calls.append(messages)
        return _reply()
    result = runtime.run_council(MESSAGES, MEMBERS, call=gateway,
                                 validate=lambda text: json.loads(text) == {})
    assert result.outcome == "fused"
    system, prompt = calls[-1]
    assert "Fusion judge" in system["content"] and "specified JSON" in system["content"]
    judge_inputs = json.loads(prompt["content"])
    assert judge_inputs["task_and_evidence"] == [MESSAGES[-1]]
    assert len(judge_inputs["candidate_answers"]) == 2
    assert sum(row["input_tokens"] for row in result.usage) == 33


def test_degraded_results_do_not_turn_into_fused_business_decisions():
    def invalid_judge(model, messages, **opts):
        is_judge = "Fusion judge" in messages[0]["content"]
        return _reply("invalid" if is_judge else "{}")
    result = runtime.run_council(MESSAGES, MEMBERS, call=invalid_judge, validate=json.loads)
    # An empty dict is false; callers return a predicate, independently of valid JSON syntax.
    assert result.outcome == "unavailable"
    result = runtime.run_council(MESSAGES, MEMBERS, call=invalid_judge,
                                 validate=lambda text: isinstance(json.loads(text), dict))
    assert result.outcome == "judge_failed"
    assert not result.text
    assert result.judge["error_code"] == "invalid_response"
    assert len(result.usage) == 3
    assert result.chat_answer()["outcome"] == "judge_failed"
    assert "unfused" in result.chat_answer()["note"]


def test_partial_or_empty_output_is_rejected_and_metered():
    def gateway(model, messages, **opts):
        return _reply("incomplete", stop_reason="length") if model == MEMBERS[0] else _reply("")
    result = runtime.run_council(MESSAGES, MEMBERS, call=gateway)
    assert result.outcome == "unavailable"
    assert {a["error_code"] for a in result.answers} == {"truncated", "invalid_response"}
    assert len(result.usage) == 2


def test_single_key_cold_start_private_roster_and_local_mode(monkeypatch):
    monkeypatch.setattr(runtime.providers, "model_available", lambda model: model in MEMBERS)
    assert runtime.workflow_models(MEMBERS[0]) == MEMBERS
    monkeypatch.setenv("FUSION_WORKFLOW_MODELS", "qwen-plus,qwen-plus")
    assert runtime.workflow_models(MEMBERS[0]) == [MEMBERS[1]]
    result = runtime.run_council(MESSAGES, call=lambda *a, **k: _reply())
    assert result.outcome == "single_model" and result.judge is None
    monkeypatch.setenv("LOCAL_MODEL_MODE", "1")
    assert runtime.workflow_models() == [runtime.config.local_model_id()]


def _try_from_second_worker(queue):
    try:
        with runtime._provider_slot("deepseek"):
            queue.put("entered")
    except runtime.providers.LLMError:
        queue.put("busy")


def test_provider_slot_shared_across_processes_and_released(monkeypatch):
    monkeypatch.setenv("FUSION_PROVIDER_CONCURRENCY", "1")
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    with runtime._provider_slot("deepseek"):
        worker = ctx.Process(target=_try_from_second_worker, args=(queue,))
        worker.start()
        worker.join(8)
        assert worker.exitcode == 0
        assert queue.get(timeout=1) == "busy"
    with runtime._provider_slot("deepseek"):
        pass


def test_deadline_returns_while_late_call_still_holds_its_slot(monkeypatch):
    monkeypatch.setenv("FUSION_PROVIDER_CONCURRENCY", "1")
    started, release = threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        started.set()
        release.wait(5)
        return _reply()
    try:
        result = runtime.run_council(MESSAGES, MEMBERS[:1], call=blocked, deadline_seconds=.1)
        assert started.is_set() and result.outcome == "unavailable"
        assert result.answers[0]["error_code"] == "deadline"
        second = runtime.run_council(MESSAGES, MEMBERS[:1], call=blocked)
        assert "concurrency limit" in second.answers[0]["error"]
    finally:
        release.set()
