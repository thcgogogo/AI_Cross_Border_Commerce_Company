"""
test_usage_catalogue.py — 使用记录 (docs/usage-records.md): usage.yaml against the app.

  - Every request that is no GET is an action of the list or named as never recorded, so a new
    feature cannot be forgotten. Every function in the list exists and answers that method.
  - Every page the chat page links to, and every address of the page router, is on the list.
  - The names are English, and nothing outside the lists gets through `action_of` and `page_of`.
  - A broken list stops the start.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_usage_catalogue.py -v
"""
import copy
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import chat_facts, chat_files, chat_work, crossborder_orchestrator, usage  # noqa: E402
from agent_team.acq_costs import PackError  # noqa: E402

PACK = usage.pack()
SPECS = [spec for of in PACK["areas"].values() for _key, (_label, *specs) in of.items()
         for spec in specs]


def _requests():
    """{(function, method)} of the JSON API."""
    return {(rule.endpoint, method) for rule in app.app.url_map.iter_rules()
            if rule.rule.startswith("/api/") for method in rule.methods - {"HEAD", "OPTIONS"}}


def test_every_request_that_changes_something_is_listed():
    kinds = ["", *crossborder_orchestrator.REGISTRY]
    forgotten = sorted((function, method) for function, method in _requests()
                       if method != "GET" and function not in PACK["ignored"]
                       and not any(usage.action_of(method, function, k) for k in kinds))
    assert not forgotten, "add these to agent_team/acquisition_packs/usage.yaml: %s" % forgotten


def test_every_kind_of_finance_check_has_its_own_action():
    found = {usage.action_of("POST", "crossborder_run", k) for k in crossborder_orchestrator.REGISTRY}
    assert None not in found and len(found) == len(crossborder_orchestrator.REGISTRY)
    assert usage.action_of("POST", "crossborder_run", "nope") is None


def test_every_listed_function_exists():
    here = _requests()
    for spec in [*SPECS, *PACK["ignored"]]:
        get, _, name = spec.rpartition(" ")
        name = name.partition("@")[0]
        methods = {m for function, m in here if function == name}
        assert ("GET" in methods) if get else (methods - {"GET"}), spec


def test_every_page_is_listed():
    for href, _label, _what in chat_facts.pack()["pages"]:
        assert usage.page_of(href), href
    with open(os.path.join(ROOT, "frontend", "js", "main.js"), encoding="utf-8") as fh:
        router = [re.compile(p.replace(r"\/", "/")) for p in
                  re.findall(r"\{ pattern: /(.+?)/, view:", fh.read())]
    for path in PACK["pages"]:
        assert any(p.match(path) for p in router), path


def test_a_page_is_known_without_its_numbers():
    assert usage.page_of("/chat/17") == "/chat"
    assert usage.page_of("/cross-border/recon/3") == "/cross-border/recon"
    for unknown in ("/", "/owner", "/chat?q=secret", "/acquisition/B0ABCD1234", "chat/x", "", None,
                    7, ["/chat"], "/chat" * 60):
        assert usage.page_of(unknown) is None, unknown


def test_reading_is_no_action_but_a_download_is():
    assert usage.action_of("GET", "chat_home") is None
    assert usage.action_of("GET", "chat_one") is None
    assert usage.action_of("DELETE", "chat_one") == "chat_delete"
    assert usage.action_of("GET", "chat_pdf") == "chat_pdf"
    assert usage.action_of("HEAD", "chat_pdf") is None
    assert usage.action_of("POST", "logout") is None


def test_every_kind_of_file_in_the_chat_has_an_english_name():
    assert {*chat_files.LABELS, *chat_work.LABELS} == set(PACK["file_kinds"])


def test_the_owner_reads_english():
    names = [*PACK["pages"].values(), *PACK["areas"], *(n for _a, n in usage.actions().values()),
             *PACK["work"].values(), *PACK["file_kinds"].values(), *PACK["platforms"].values(),
             *(t for entry in PACK["sources"].values() for t in entry)]
    assert all(n and n.isascii() for n in names)


@pytest.mark.parametrize("change, why", [
    (lambda p: p["sales_actions"].append("nope"), "unknown action 'nope'"),
    (lambda p: p["work"].pop("recon"), "no name for runs of kind 'recon'"),
    (lambda p: p["areas"]["Chat"].update(chat_more=["More", "chat_ask"]), "belongs to two actions"),
    (lambda p: p["areas"]["Fusion"].update(sign_in=["Again", "logout"]), "'sign_in' is listed twice"),
    (lambda p: p["areas"]["Chat"].update({"x" * 65: ["Long", "logout"]}), "longer than its column"),
], ids=["sales", "work", "function", "key", "length"])
def test_a_broken_list_stops_the_start(monkeypatch, change, why):
    broken = copy.deepcopy(PACK)
    change(broken)
    monkeypatch.setattr(usage, "pack", lambda: broken)
    usage._routes.cache_clear()
    try:
        with pytest.raises(PackError, match=re.escape(why)):
            usage.validate_pack()
    finally:
        usage._routes.cache_clear()
