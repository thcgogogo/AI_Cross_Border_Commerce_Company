"""
test_agent_paid_run.py — scripts/agent_paid_run.py without a key and without a network: its limit
holds over all programs and runs, it asks for the key only where nobody can see it, it says why
Alibaba refuses a call, and the whole run works with prepared answers. The tests with `alibaba` go
through the real providers.chat_once to a small server on this computer.

    .venv/bin/python -m pytest tests/test_agent_paid_run.py -q
"""
import io
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import openai
import pytest

from agent_team import config, model_keys, providers
from scripts import agent_paid_run as paid
from tests.agent_plays import StandIn

MESSAGES = [{"role": "user", "content": "你好"}]
KEY = "sk-invented-for-this-test-0001"
# The code and the words of Alibaba's page of errors; the last one is made up.
REFUSALS = {
    "free": (403, "AllocationQuota.FreeTierOnly", "The free tier of the model has been exhausted. If you wish to "
             "continue access the model on a paid basis, please disable the \"use free tier only\" mode."),
    "debt": (400, "Arrearage", "Access denied, please make sure your account is in good standing."),
    "unknown": (403, "WorkspaceFrozen", "x" * 240 + f" the key {KEY} belongs to a frozen workspace " + "y" * 400),
}


@pytest.fixture
def alibaba(tmp_path, monkeypatch):
    """A server in the place of Alibaba, and a run that uses it. `says(n, body)` gives the answer to call
    number n: a name of REFUSALS, or what providers.chat_once returns."""
    here = SimpleNamespace(asked=[], says=lambda _n, _body: "free", runs=tmp_path / "runs")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            here.asked.append({"path": self.path, "key": self.headers["Authorization"], "model": body["model"],
                               "thinks": body.get("enable_thinking"), "tokens": body["max_tokens"],
                               "spent": paid.Purse(str(here.runs / "spent.json")).spent})
            got = here.says(len(here.asked), body)
            if isinstance(got, str):
                status, code, text = REFUSALS[got]
                answer = {"error": {"message": text, "type": code, "code": code}, "request_id": "made-up"}
            else:
                status, answer = 200, {
                    "id": "made-up", "object": "chat.completion", "created": 1, "model": body["model"],
                    "choices": [{"index": 0, "message": got["message"], "finish_reason": got["stop_reason"]}],
                    "usage": {"prompt_tokens": got["input_tokens"], "completion_tokens": got["output_tokens"],
                              "total_tokens": got["input_tokens"] + got["output_tokens"]}}
            sent = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(sent)))
            self.end_headers()
            self.wfile.write(sent)

        def log_message(self, *_a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    here.base = f"http://127.0.0.1:{server.server_port}/v1"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(paid, "STATE", {})
    monkeypatch.setattr(paid, "RUNS", str(here.runs))
    monkeypatch.setattr(paid, "alone", lambda _folder: None)        # the tests have folders of their own
    monkeypatch.setattr(paid, "ask_key", lambda: KEY)
    monkeypatch.setenv("AGENT_MODEL", "")                           # `use` changes these three: put back later
    monkeypatch.setattr(config, "MODEL_CHOICES", list(config.MODEL_CHOICES))
    monkeypatch.setattr(config, "MODELS_TOLD_NOT_TO_THINK", set(config.MODELS_TOLD_NOT_TO_THINK))
    monkeypatch.setattr(paid, "find_address", lambda _key: here.base)
    yield here
    server.shutdown()
    server.server_close()


def ok(text="OK"):
    return {"message": {"role": "assistant", "content": text}, "stop_reason": "stop", "input_tokens": 12,
            "output_tokens": 1}


def results(here):
    """The folders of results, and every file of them as one text."""
    folders = [f for f in here.runs.iterdir() if f.is_dir()]
    return folders, "\n".join(p.read_text(encoding="utf-8") for f in folders for p in sorted(f.iterdir()))


def test_the_limit_holds_for_everybody_and_after_a_restart(tmp_path):
    path = str(tmp_path / "spent.json")
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _n: paid.Purse(path, 1.00).book(300_000), range(8)))
    assert sum(got) == 3 and paid.Purse(path, 1.00).spent == 900_000
    paid.Purse(path, 1.00).settle(300_000, 50_000)
    assert paid.Purse(path, 1.00).spent == 650_000
    (tmp_path / "spent.json").write_text("broken")
    with pytest.raises(ValueError):
        paid.Purse(path, 1.00).book(1)


def test_every_call_is_booked_before_it_leaves(tmp_path):
    purse, heard = paid.Purse(str(tmp_path / "spent.json"), 0.05), []

    def model(*_a):
        heard.append(purse.spent)
        return {"input_tokens": 100, "output_tokens": 10}
    chat_once = paid.through(purse, model)
    chat_once("qwen4-max", MESSAGES, 1000)
    assert heard[0] > purse.spent > 0
    purse.most = purse.spent + 10
    with pytest.raises(providers.NoAnswer):
        chat_once("qwen4-max", MESSAGES, 1000)
    with pytest.raises(providers.NoAnswer):
        chat_once("a-model-without-a-price", MESSAGES, 1000)
    assert len(heard) == 1


def test_a_lost_answer_stays_paid_and_a_refusal_costs_nothing(tmp_path):
    for status, free in ((None, False), (400, True)):
        purse = paid.Purse(str(tmp_path / f"{status}.json"))

        def model(*_a, status=status):
            raise providers.NoAnswer("x", status)
        with pytest.raises(providers.NoAnswer):
            paid.through(purse, model)("qwen4-max", MESSAGES, 1000)
        assert (purse.spent == 0) is free


def test_the_key_is_asked_only_where_it_cannot_be_seen(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-typed-in-the-open-0001\n"))
    assert paid.ask_key() is None and "terminal window" in capsys.readouterr().out


def test_the_whole_run_with_prepared_answers(tmp_path):
    """In a program of its own, because it changes the settings of the one it runs in. A key of this
    computer is not used: the run says that it costs nothing and asks for none."""
    done = subprocess.run(
        [sys.executable, os.path.join(paid.ROOT, "scripts", "agent_paid_run.py"), "--pretend",
         "--goals", "discount,send_yes"], capture_output=True, text=True, timeout=120, cwd=tmp_path,
        env={**os.environ, "DASHSCOPE_API_KEY": "sk-of-this-computer-0001", "TMPDIR": str(tmp_path)})
    assert done.returncode == 0 and "2 of 2 passed" in done.stdout, done.stdout + done.stderr
    assert not os.listdir(tmp_path)


def test_every_reason_of_a_refusal_has_its_english():
    rules = model_keys.pack()["providers"]["qwen"]
    assert list(paid.WHY) == [one["says"][0] for one in rules["refusals"]]
    for one in rules["refusals"]:
        why = paid.refusal("qwen4-max", providers.NoAnswer(f"Error code: 403 - {one['says'][0]}", 403))
        assert "{" not in why["reason"] and all(url.startswith("https://") for _name, url in why["pages"])
        assert {url for _name, url in why["pages"]} >= set(one.get("link", {}).values())
        assert why["final"] is not one.get("passes", False)


@pytest.mark.parametrize("nested", [False, True], ids=["plain", "nested"])
def test_a_refusal_is_known_by_its_code_with_any_version_of_the_package(monkeypatch, nested):
    """2027-01-02, on GitHub: a newer openai package gave "Access denied" without the code Arrearage."""
    def refuse(**_kwargs):
        body = {"message": "No.", "code": code, "type": "some_type"}
        raise openai.APIStatusError("Error code: 400 - No.", body={"error": body} if nested else body,
                                    response=httpx.Response(400, request=httpx.Request("POST", "http://127.0.0.1")))
    create = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=refuse)))
    monkeypatch.setattr(openai, "OpenAI", lambda **_kwargs: create)
    monkeypatch.setattr(providers, "provider_key", lambda _model: KEY)
    say = [{"role": "user", "content": "OK?"}]
    for one in model_keys.pack()["providers"]["qwen"]["refusals"]:
        for code in one["says"]:
            for call in (lambda: providers.chat_once("qwen4-max", say, 16),
                         lambda: providers._openai_chat("qwen4-max", say, 16),
                         lambda: providers._openai_chat_with_tools("qwen4-max", say, [], lambda *_a: "", 16)):
                with pytest.raises(providers.LLMError) as told:
                    call()
                assert providers.refusal("qwen4-max", str(told.value)) == one and str(told.value).count(code) == 1


@pytest.mark.parametrize("error, reason", [
    (providers.NoAnswer("Connection error."), "online"),
    (providers.NoAnswer("Error code: 503 - busy", 503), "Alibaba has a fault of its own (code 503)")],
    ids=["offline", "their-fault"])
def test_no_answer_is_not_called_a_refusal_of_the_key(error, reason):
    why = paid.refusal("qwen4-max", error)
    assert reason in why["reason"] and not why["final"]


@pytest.mark.parametrize("name, wanted", [
    ("free", ["The free allowance of qwen4-max is used up", "免费额度用完即停", "Free allowance: https://bailian.",
              "Add money: https://billing-cost.", "FreeTierOnly"]),
    ("debt", ["probably owes money", "Add money: https://billing-cost.", "Arrearage"]),
    ("unknown", ["code 403", "does not know", "xxx the key [hidden]"])], ids=["free", "debt", "unknown"])
def test_a_refused_first_call_ends_the_run_before_any_goal(alibaba, capsys, name, wanted):
    alibaba.says = lambda _n, _body: name
    assert paid.main(["--goals", "brush"]) == 1
    out = capsys.readouterr().out
    assert not [w for w in wanted if w not in out], out
    assert "no goal was started" in out and "Spent so far: $0.00" in out
    assert KEY not in out and "已隐藏" not in out and "y" * 300 not in out
    assert results(alibaba)[0] == []
    (call,) = alibaba.asked
    assert call["path"] == "/v1/chat/completions" and call["key"] == f"Bearer {KEY}"
    assert call["model"] == "qwen4-max" and call["tokens"] <= 20
    assert call["spent"] > 0 and paid.Purse(str(alibaba.runs / "spent.json")).spent == 0


def test_the_first_call_respects_the_limit_of_all_runs(alibaba, capsys):
    paid.Purse(str(alibaba.runs / "spent.json")).book(2_000_000)
    assert paid.main(["--goals", "brush"]) == 1
    assert "limit for all runs is reached" in capsys.readouterr().out and not alibaba.asked


def test_a_goal_through_the_real_call(alibaba, capsys):
    """The first call is answered, and then a whole goal, by the small programs with their own key."""
    play = StandIn("brush")
    alibaba.says = lambda n, body: ok() if n == 1 else play(
        body["model"], body["messages"], body["max_tokens"], body.get("tools"), body.get("tool_choice"))
    assert paid.main(["--goals", "brush"]) == 0, capsys.readouterr().out
    (folder,), text = results(alibaba)
    assert json.loads((folder / "brush.json").read_text(encoding="utf-8"))["paused"] is None
    assert len(alibaba.asked) > 2 and {c["key"] for c in alibaba.asked} == {f"Bearer {KEY}"} and KEY not in text
    assert paid.Purse(str(alibaba.runs / "spent.json")).spent > 0


@pytest.mark.parametrize("model", ["qwen3.8-max", "qwen3.8-flash", "qwen4-35b-a3b"])
def test_another_model_does_every_call(alibaba, capsys, model):
    """Each model has a free allowance of its own: not one call may go to the model that has none left."""
    play = StandIn("replace")                                       # a goal in which a text is written too
    alibaba.says = lambda n, body: ok() if n == 1 else play(
        body["model"], body["messages"], body["max_tokens"], body.get("tools"), body.get("tool_choice"))
    assert paid.main(["--goals", "replace", "--model", model]) == 0, capsys.readouterr().out
    assert len(alibaba.asked) > 2 and {c["model"] for c in alibaba.asked} == {model}
    assert {c["thinks"] for c in alibaba.asked} == {False}
    assert f"Model: {model}." in results(alibaba)[1] and f"model {model}." in capsys.readouterr().out
    assert paid.Purse(str(alibaba.runs / "spent.json")).spent > 0      # the limit counts it all the same


def test_free_takes_the_first_model_that_still_answers(alibaba, capsys):
    """And never the one whose allowance is known to be used up: it would be charged."""
    play, left = StandIn("brush"), paid.FREE[2]
    alibaba.says = lambda _n, body: "free" if body["model"] != left else ok() if body["max_tokens"] <= 20 else play(
        body["model"], body["messages"], body["max_tokens"], body.get("tools"), body.get("tool_choice"))
    assert paid.main(["--goals", "brush", "--model", "free"]) == 0, capsys.readouterr().out
    out, models = capsys.readouterr().out, [c["model"] for c in alibaba.asked]
    assert models[:3] == paid.FREE[:3] and set(models[3:]) == {left} and "qwen4-max" not in models
    assert f"The free allowance of {paid.FREE[0]} is used up" in out and f"{left} answers." in out
    assert f"Model: {left}." in results(alibaba)[1]


def test_free_says_so_when_no_model_is_left(alibaba, capsys):
    assert paid.main(["--model", "free"]) == 1
    out = capsys.readouterr().out
    assert "No model answered, so no goal was started. Spent so far: $0.00" in out and KEY not in out
    assert [c["model"] for c in alibaba.asked] == paid.FREE and not results(alibaba)[0]


def test_a_key_refused_during_the_run_ends_it(alibaba, capsys):
    alibaba.says = lambda n, _body: ok() if n == 1 else "free"
    assert paid.main([]) == 2
    (folder,), text = results(alibaba)
    records = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json")]
    assert len(records) == paid.AT_ONCE and len(alibaba.asked) == len(records) + 1     # only those at work
    for r in records:
        assert r["paused"]["final"] and "free allowance" in r["paused"]["reason"]
    page, out = (folder / "summary.md").read_text(encoding="utf-8"), capsys.readouterr().out
    assert "Stopped early, 15 goals were not started." in page
    assert page.count("| PAUSED: The free allowance of qwen4-max is used up") == len(records)
    assert "FAILED" not in page and "Free allowance: https://bailian." in page
    assert "Stopped early." in out and "Free allowance: https://bailian." in out and KEY not in out + text
    assert "start again with the same command" in out and "the run is finished" not in out


def test_the_limit_ends_the_run_too(alibaba, capsys):
    alibaba.says = lambda _n, _body: ok()
    paid.Purse(str(alibaba.runs / "spent.json")).book(1_999_000)       # room for the first call only
    assert paid.main([]) == 2
    (folder,), _text = results(alibaba)
    page = (folder / "summary.md").read_text(encoding="utf-8")
    assert "15 goals were not started" in page and "The limit of $2 for all runs is reached." in page
    assert len(alibaba.asked) == 1 and "the run is finished" in capsys.readouterr().out
