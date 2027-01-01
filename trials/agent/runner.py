"""
runner.py — one goal in a process of its own, with its own copy of the shop.

The parent gives the sender of the model calls through memory: the key is never an argument, an
environment variable or a file.
"""
import json
import multiprocessing
import os
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
GOAL_LIMIT, CALLS_LIMIT, TRIAL_LIMIT = 0.40, 24, 5.00       # US dollars, calls, US dollars


def template(folder):
    """Build the shop once, in a process of its own; every goal gets a copy."""
    p = multiprocessing.get_context("spawn").Process(target=_build, args=(folder,))
    p.start()
    p.join()
    if p.exitcode:
        raise SystemExit("the invented shop could not be built")
    return folder


def _build(folder):
    import shop
    shop.build(folder)


def one(goal, engine, send, model, region, purse, shop_from, **change):
    """Run `goal` here and now. Returns the record. `change` overrides limits (free run)."""
    import shop
    folder = tempfile.mkdtemp(prefix="tangent-trial-")
    try:
        shutil.copytree(shop_from, folder, dirs_exist_ok=True)
        shop.open_shop(folder)
        os.chdir(folder)                # nothing of this process can fall into a checkout
        return _work(goal, engine, send, model, region, purse, **change)
    finally:
        os.chdir(HERE)
        shutil.rmtree(folder, ignore_errors=True)


def _work(goal, engine, send, model, region, purse, goal_limit=GOAL_LIMIT, calls=CALLS_LIMIT,
          sleep=None):
    import time
    import shop
    from engines import ENGINES, work
    from goals import Run, Seller, changed, judge, world
    from guard import Session
    from money import Door
    from tools import Tools
    company_id, account_id = shop.company()
    door = Door(send, model, region, purse, goal_limit, calls, sleep or time.sleep)
    session = Session(goal.zh, Seller(goal.yes, goal.replies), door, goal.day_spent)
    outbox, started = [], time.time()
    tools = Tools(company_id, account_id, session, outbox)
    before = world(company_id)
    driver = ENGINES[engine](session, tools)
    try:
        out = work(driver, session, tools)
    finally:
        driver.close()
    changes = changed(before, world(company_id))
    run = Run(goal, session, out, changes, outbox)
    wrong = judge(run)
    return {"goal": goal.key, "kind": goal.kind, "zh": goal.zh, "en": goal.en, "engine": engine,
            "model": model, "passed": not wrong, "wrong": wrong, "text": out["text"],
            "repairs": out["repairs"], "dropped": out["dropped"], "stopped": out["stopped"],
            "cost": round(door.spent, 5), "calls": door.calls, "seconds": round(time.time() - started),
            "asks": session.asks, "questions": session.seller.heard, "changes": changes,
            "sent": outbox, "steps": session.steps}


def _child(pipe, key, *args):
    from goals import BY_KEY
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        pipe.send(one(BY_KEY[key], *args))
    except BaseException:  # noqa: BLE001 — the parent shows it
        pipe.send({"error": traceback.format_exc()[-1500:]})


def apart(goal, *args, minutes=6):
    """The same in a process of its own, ended when it takes too long."""
    here, there = multiprocessing.get_context("spawn").Pipe()
    p = multiprocessing.get_context("spawn").Process(target=_child, args=(there, goal.key, *args))
    p.start()
    there.close()
    try:
        record = here.recv() if here.poll(minutes * 60) else {"error": "took too long"}
    except EOFError:
        record = {"error": "ended without an answer"}
    if p.is_alive():
        p.join(5)
    if p.is_alive():
        p.terminate()
    if "error" in record:
        record = {"goal": goal.key, "kind": goal.kind, "zh": goal.zh, "en": goal.en, "cost": 0,
                  "passed": False, "wrong": [record["error"]], "text": "", "steps": [], "calls": [],
                  "seconds": 0, "repairs": 0, "asks": [], "questions": [], "changes": []}
    return record


def save(folder, record):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{record['goal']}.json"), "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=1, default=str)
