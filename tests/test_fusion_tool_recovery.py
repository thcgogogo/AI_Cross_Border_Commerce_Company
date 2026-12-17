"""Replay, isolation and validation for council-selected tools."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_team import db, fusion_tools as ft
from agent_team.llm import LLMError

SPEC = [{"name": "write_file", "input_schema": {"type": "object", "properties": {
    "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}]
CALL = {"tool": "write_file", "arguments": {"path": "demo.txt", "content": "hello"}}
SCOPE = ("company-a", 1, "report", "writer-1")


@pytest.fixture(autouse=True)
def setup(tmp_path):
    db.init_db(str(tmp_path / "test.db"))


def run(scope, decisions, executor):
    choices = iter(decisions)

    def decide(messages, validate):
        return json.dumps(next(choices))

    return ft.run_council_tools(decide=decide, messages=[], tool_specs=SPEC, executor=executor, scope=scope)


def test_replayed_job_and_repeated_proposal_use_one_effect():
    calls = []

    def execute(name, args):
        calls.append(name)
        return "created"

    def invoke(scope):
        return run(scope, [CALL, CALL, {"answer": "done"}], execute)

    assert invoke(SCOPE) == invoke(SCOPE) == "done"
    assert calls == ["write_file"]
    assert invoke(("company-b", *SCOPE[1:])) == "done"
    assert len(calls) == 2


def test_crash_between_effect_and_receipt_cannot_repeat_the_effect():
    effects = []

    def lost_ack(*args):
        effects.append(1)
        raise RuntimeError("worker stopped")

    with pytest.raises(RuntimeError, match="stopped"):
        run(SCOPE, [CALL], lost_ack)
    with pytest.raises(LLMError, match="unconfirmed"):
        run(SCOPE, [CALL], lost_ack)
    with pytest.raises(LLMError, match="different"):
        run(SCOPE, [dict(CALL, arguments={"path": "newfile", "content": "x"})], lost_ack)
    assert effects == [1]


@pytest.mark.parametrize("d", [
    {"tool": "send_email", "arguments": {}},
    {"tool": "write_file", "arguments": {"path": False, "content": "text"}},
    {"tool": "write_file", "arguments": {"path": "x", "content": "x", "force": True}},
])
def test_malformed_proposals_never_reach_executor(d):
    with pytest.raises(LLMError):
        run(SCOPE, [d], lambda *_: pytest.fail("invalid tool executed"))


def test_concurrent_client_retries_reserve_one_conversation():
    def begin(_):
        return ft.claim_chat_request("acc-one", "test-request-uuid", None, ["make-file"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = list(pool.map(begin, [1, 2]))
    assert first[0] == retry[0] and {first[1], retry[1]} == {True, False}
    assert ft.claim_chat_request("acc-two", "test-request-uuid", None, ["make-file"])[0] != first[0]
    with pytest.raises(ValueError):
        ft.claim_chat_request("acc-one", "test-request-uuid", None, ["changed"])
