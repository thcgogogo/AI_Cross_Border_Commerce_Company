"""
test_council_keys.py — whose model keys the threads of a council use.

`run_council` asks its models side by side, each in a thread, and a new thread used to forget the
seller's own keys and fall back on the server's. Every member and the judge now see the keys of the
caller, and those keys only.

Network-free: the call to a model is replaced. Run from the project root:

    .venv/bin/python -m pytest tests/test_council_keys.py -v
"""
import threading

import pytest

from agent_team import fusion_runtime, providers

MEMBERS = ["deepseek-v4-flash", "qwen3.7-plus"]


@pytest.fixture(autouse=True)
def alone(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(providers, "model_available", lambda model: True)


def _ask():
    """The keys that each call of one council sees, and in which thread."""
    seen = []

    def call(model, messages, **options):
        seen.append((threading.current_thread(), providers._OWN_KEYS.get()))
        return {"text": "{}", "input_tokens": 1, "output_tokens": 1}
    result = fusion_runtime.run_council([{"role": "user", "content": "x"}], MEMBERS, call=call)
    assert result.outcome == "fused" and len(seen) == 3             # two members and the judge
    assert threading.main_thread() not in [thread for thread, _keys in seen]
    return [keys for _thread, keys in seen]


def test_members_and_judge_use_the_keys_of_the_caller():
    mine = {"qwen": ("sk-mine", "https://x.example.com")}
    with providers.own_keys(mine):
        assert _ask() == [mine] * 3
    assert not any(_ask())                  # and nothing of them stays behind


def test_two_sellers_at_once_never_mix():
    got, start = {}, threading.Barrier(2)

    def seller(name):
        with providers.own_keys({"qwen": (name, "https://x.example.com")}):
            start.wait()
            got[name] = _ask()
    threads = [threading.Thread(target=seller, args=(n,)) for n in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert {n: {keys["qwen"][0] for keys in seen} for n, seen in got.items()} == {
        "one": {"one"}, "two": {"two"}}
