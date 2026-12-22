"""Self-tests for Company Lab. All production processes and files stay outside the fixtures."""
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulator import engine, execute, history, judge, month, observe, scenarios, stats, web, world
import live_eval


class WorldTests(unittest.TestCase):
    def test_five_profiles_and_point_in_time(self):
        for profile in world.PROFILES:
            w = world.company(profile, 42)
            self.assertEqual(w, world.company(profile, 42))
            self.assertNotEqual(w, world.company(profile, 43))
            self.assertNotIn("returns", world.balance(w, 39))
            self.assertGreater(world.balance(w, 40)["returns"], 0)
            self.assertNotIn(profile + "037-deposit", [e["id"] for e in w["entries"]])
            self.assertEqual(sum(v for k, v in world.balance(w, 90).items() if k != "units"), 0)

    def test_corrupt_events(self):
        for mutation in ({"fen": -10}, {"available_at": "1990-01-01"}, {"debit": "fees"}):
            w = world.company("B", 7)
            w["entries"][0].update(mutation)
            with self.assertRaises(ValueError):
                world.validate(w)
        w = world.company("C", 33)
        w["entries"].append(dict(w["entries"][-1]))
        with self.assertRaises(ValueError):
            world.validate(w)

    def test_coverage_and_reproducibility(self):
        _, rows = scenarios.generate(42)
        self.assertEqual(len(rows), len({r["id"] for r in rows}))
        self.assertEqual(
            Counter(r["family"] for r in rows), dict(standard=51, exception=78, recovery=45)
        )
        self.assertEqual(len(rows), 174)
        self.assertEqual(set(scenarios.TARGETS), {r["flow"] for r in rows})
        self.assertEqual(rows, scenarios.generate(42)[1])
        self.assertEqual(
            [r["flow"] for r in rows if r["linked"]],
            ["settlement", "invoice", "threeflow", "rebate", "cash"],
        )
        self.assertEqual(len({r["company"] for r in rows}), 5)

    def test_inconsistent_or_future_documents(self):
        _, rows = scenarios.generate(42, scope="pilot")
        for field, value in (("收入金额", "0"), ("交易日期", "2100-01-01")):
            case = deepcopy(rows[0])
            case["input"]["files"]["bank_file"][0][field] = value
            case["document_sha256"] = world.digest(case["input"])
            with self.assertRaises(ValueError):
                scenarios.validate(case)

    def test_private_dataset_pack_round_trip_and_tamper(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private-smoke.json"
            worlds, cases = scenarios.generate(42, scope="smoke")
            scenarios.write_pack(path, worlds, cases, name="private-smoke")
            loaded_worlds, loaded_cases = scenarios.load_pack(path)
            self.assertEqual(loaded_cases, cases)
            self.assertEqual(set(loaded_worlds), set(worlds))
            self.assertEqual(scenarios.build({"dataset": str(path)})[1], cases)
            data = json.loads(path.read_text())
            data["cases"][0]["document_sha256"] = "0" * 64
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                scenarios.load_pack(path)
            with self.assertRaises(ValueError):
                scenarios.load_pack(Path(temp) / "missing.json")

    def test_replicated_generation_has_distinct_companies_and_case_ids(self):
        worlds, cases = scenarios.generate_repeated(42, scope="smoke", replicates=2)
        self.assertEqual(len(cases), 22)
        self.assertEqual(len({case["id"] for case in cases}), 22)
        self.assertEqual(len(worlds), 10)
        self.assertTrue(any(case["id"].endswith("#r2") for case in cases))
        for case in cases:
            self.assertEqual(case["input"]["company"], case["company"])

    def test_replicated_cross_case_keeps_its_flag_label(self):
        _, cases = scenarios.generate(42, scope="invoice")
        case = next(c for c in cases if c["name"] == "general")
        self.assertEqual(judge.contracts(dict(case, id=case["id"] + "#r2"))["flags"],
                         ["普票不可抵扣进项"])

    def test_linked_rebate_expectation_follows_independent_settlement_receipt(self):
        _, cases = scenarios.generate(20261217, scope="full")
        case = next(c for c in cases if c["id"] == "rebate.chain")
        self.assertEqual(case["expected"].get("flags"), ["收汇部分佐证"])
        self.assertEqual(judge.contracts(case)["flags"], ["收汇部分佐证"])
        _, cases = scenarios.generate(42, scope="full")
        case = next(c for c in cases if c["id"] == "rebate.chain")
        self.assertEqual(judge.contracts(case)["flags"], [])

    def test_confidence_gate_requires_statistical_evidence(self):
        before = {"ar.future": {"state": "fail", "objective": False, "errors": ["x"]}}
        after = {"ar.future": {"state": "pass", "objective": True, "errors": []}}
        self.assertEqual(judge.compare(before, after)[0], "IMPROVED")
        self.assertEqual(judge.compare(before, after, min_confidence=0.9),
                         ("NO_MEASURED_GAIN", ["Insufficient confidence"]))
        before = {f"ar.c{i}": {"state": "pass", "objective": True, "errors": []}
                  for i in range(100)}
        before["ar.future"] = {"state": "fail", "objective": False, "errors": ["x"]}
        after = {key: {"state": "pass", "objective": True, "errors": []} for key in before}
        self.assertEqual(judge.compare(before, after, min_confidence=0.9)[0], "IMPROVED")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = history.History(Path(self.temp.name) / "test.db")
        self.key = self.store.create(dict(seed=33, profile="all", scope="smoke", mode="fusion"))

    def test_restart_cannot_promote_or_overwrite(self):
        self.store.recover()
        record = self.store.read(self.key)
        self.assertEqual((record["state"], record["verdict"]), ("interrupted", "INCONCLUSIVE"))
        with self.assertRaises(ValueError):
            self.store.append(self.key, "finish", dict(state="completed", verdict="IMPROVED"))

    def test_event_tamper_blocks_api(self):
        self.store.recover()
        with self.store.conn() as db:
            db.execute("UPDATE events SET payload='{}'")
        with self.assertRaises(ValueError):
            self.store.read(self.key)
        client = web.create_app(self.store, 8765).test_client()
        r = client.get("/api/runs/" + self.key, base_url="http://127.0.0.1:8765")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json["verdict"], "INCONCLUSIVE")

    def test_controls_are_local(self):
        c = web.create_app(self.store, 8765).test_client()
        url = "http://127.0.0.1:8765"
        self.assertEqual(c.get("/api/runs", base_url="http://invalid.test").status_code, 403)
        self.assertEqual(c.post("/api/runs", base_url=url, json={}).status_code, 403)
        headers = {"X-Lab": c.get("/api/runs", base_url=url).json["token"]}
        self.assertEqual(
            c.post("/api/runs", base_url=url, headers=headers, json={"seed": 1}).status_code, 400
        )
        headers["Origin"] = "https://invalid.test"
        self.assertEqual(c.post("/api/runs", base_url=url, headers=headers, json={}).status_code, 403)

    def test_missing_conflicting_and_duplicate_events(self):
        self.store.append(self.key, "start", "A")
        self.store.append(self.key, "pair", {"id": "A"})
        self.store.append(self.key, "pair", {"id": "A"})
        with self.assertRaises(ValueError):
            self.store.read(self.key)
        with self.store.conn() as db:
            db.execute("DELETE FROM events WHERE seq=1")
        with self.assertRaises(ValueError):
            self.store.read(self.key)


# One specific business error per workflow. The saved correct observation is the repair.
FAULTS = {
    "report": ("value", "999999"),
    "settlement": ("总手续费", 12345),
    "ar": ("open", {"wrong_invoice": "1.00"}),
    "cash": ("可动用现金", -12345),
    "market_intel": ("urls", ["https://irrelevant.example/"]),
    "import": ("metrics", [["sales", "100.00", "2000-01"]]),
    "threeflow": ("一致", 0),
    "rebate": ("可退税额", 90000),
    "invoice": ("有效进项税额", 0),
    "vatexempt": ("符合无票免税出口额", 0),
    "operator": ("days", []),
}


class Calibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = execute.snapshots()
        cls.worlds, cls.plan = scenarios.generate(19, scope="smoke")
        cls.manifest = engine.compact_plan(cls.worlds, cls.plan, cls.files)
        cls.rows = []
        with execute.worker(cls.files["candidate"]) as worker:
            for case in cls.plan:
                item = engine.measure(worker, case, cls.manifest["sources"]["candidate"])
                cls.rows.append(
                    dict(
                        id=case["id"],
                        documents=case["input"],
                        document_sha256=case["document_sha256"],
                        candidate=item,
                    )
                )

    def test_five_controls_per_workflow(self):
        tested = Counter()
        for case, pair in zip(self.plan, self.rows):
            with self.subTest(flow=case["flow"]):
                name = case["id"]
                correct = pair["candidate"]["grade"]
                self.assertEqual(correct["state"], "pass", correct["errors"])
                faulty = deepcopy(pair["candidate"]["observation"])
                key, value = FAULTS[case["flow"]]
                (faulty["summary"] if key in faulty.get("summary", {}) else faulty)[key] = value
                wrong = judge.grade(case, faulty)
                self.assertIn(key, wrong["errors"])
                ok, bad = {name: correct}, {name: wrong}
                for old, new, protection, want in (
                    (bad, ok, True, "IMPROVED"),
                    (ok, bad, True, "REGRESSION"),
                    (ok, ok, True, "NO_MEASURED_GAIN"),
                    (ok, {}, True, "INCONCLUSIVE"),
                    (bad, ok, False, "BLOCKED"),
                ):
                    self.assertEqual(judge.compare(old, new, protected=protection)[0], want)
                    tested[want] += 1
        self.assertEqual(sum(tested.values()), 55)
        self.assertEqual(set(tested.values()), {11})

    def test_incomplete_or_changed_evidence(self):
        for r in ([], self.rows[:-1], self.rows[::-1]):
            with self.assertRaises(ValueError):
                judge.validate_evidence(self.plan, r, self.manifest)
        for field in ("plan", "evaluator", "protected", "system", "python"):
            with self.assertRaises(ValueError):
                judge.validate_evidence(self.plan, self.rows, dict(self.manifest, **{field: ""}))

    def test_mixed_failures(self):
        old = {p["id"]: p["candidate"]["grade"] for p in self.rows}
        new = deepcopy(old)
        for name in list(old)[:-1]:
            old[name] = dict(old[name], objective=False)
        last = list(new)[-1]
        new[last] = dict(new[last], objective=False, state="fail", errors=["financial"])
        self.assertEqual(judge.compare(old, new)[0], "REGRESSION")

    def test_summary_reports_cost_latency_and_confidence_metrics(self):
        pairs = []
        for row in self.rows:
            item = row["candidate"]
            baseline_item = dict(item, source=self.manifest["sources"]["baseline"])
            pairs.append({
                "id": row["id"], "documents": row["documents"],
                "document_sha256": row["document_sha256"],
                "baseline": baseline_item, "candidate": item,
            })
        record = {
            "state": "completed", "verdict": "NO_MEASURED_GAIN", "reasons": [],
            "active": None, "pairs": pairs, "manifest": self.manifest,
        }
        summary = engine.summary(record)
        metrics = summary["metrics"]
        self.assertEqual(metrics["measured_pairs"], len(self.plan))
        self.assertEqual(set(metrics["per_workflow"]), {case["flow"] for case in self.plan})
        for flow, sides in metrics["per_workflow"].items():
            planned = sum(1 for case in self.plan if case["flow"] == flow)
            for side in ("baseline", "candidate"):
                item = sides[side]
                self.assertEqual(item["cases"], planned)
                self.assertGreaterEqual(item["pass_rate_lower_95"], 0.0)
                self.assertLessEqual(item["pass_rate_lower_95"], item["pass_rate"])
                self.assertIn("p50", item["latency_ms"])
                self.assertIn("p95", item["latency_ms"])
                self.assertGreaterEqual(item["model_calls"], 0)
                self.assertGreaterEqual(item["recorded_cost_yuan"], 0.0)
                self.assertGreaterEqual(item["operator_review_items"], 0)
        self.assertIn("monitoring_accuracy", metrics)
        for side in ("baseline", "candidate"):
            self.assertIn(side, metrics["monitoring_accuracy"])

    def test_order_and_review_boundaries(self):
        _, rows = scenarios.generate(42, scope="invoice")
        req = next(c["input"] for c in rows if c["name"] == "general")
        template = req["files"]["invoices_file"][0]
        for files in self.files.values():
            with execute.worker(files) as run:
                for size in (4999, 5000, 5001, 50000):
                    self.assertEqual(
                        run({"volume": size}),
                        {"gross": size, "handoff": size, "residual": 0},
                    )
                for size in (99, 100, 101):
                    req["files"]["invoices_file"] = [dict(template, 发票号=f"INV{i}") for i in range(size)]
                    result = run(req)
                    self.assertEqual(len(result["flags"]), size)
                    self.assertEqual(result["review_count"], min(100, size))
                    self.assertEqual(result["operator_review_items"], size)


def perfect_month(case):
    """What a seller would see if the application made no mistake at all."""
    days = []
    for day in case["expected"]["days"]:
        pages = []
        for page in day["pages"]:
            rows = [[f["source"], f["ref"], f["cause"], "out_of_window" if f["open"] is False
                     else "open", float(f["amount"]), 1] for f in page["facts"]]
            states = {month.identity(*row[:3]): {row[3]} for row in rows}
            pages.append({"list": rows, "top": [list(key) for key in month.ranking(
                day["day"], page["facts"], states)]})
        days.append({"day": day["day"], "pages": pages})
    history = [[[f["source"], f["ref"], f["cause"], f["sightings"] or 1] for f in page["facts"]]
               for page in case["expected"]["days"][-1]["pages"]]
    return {"http": 200, "denied": True, "days": days, "history": history}


class MonthTests(unittest.TestCase):
    """The 30-day family: its answer key, its fixtures and each of its checks."""

    @classmethod
    def setUpClass(cls):
        _, rows = scenarios.generate(42, scope="operator")
        cls.cases = {row["name"]: row for row in rows}

    def facts(self, name, day, seller=0):
        """{last two digits of the reference: fact} on one day of the answer key."""
        page = self.cases[name]["expected"]["days"][day - 1]["pages"][seller]
        return {f["ref"][-2:] + f["cause"]: f for f in page["facts"]}

    def first(self, name, day):
        page = self.cases[name]["expected"]["days"][day - 1]["pages"][0]
        return [(source, ref[-2:]) for source, ref, _ in month.ranking(day_iso(day), page["facts"], {})]

    def test_answer_key_matches_the_design(self):
        # Repeat: one item, thirty sightings.
        self.assertEqual(self.facts("repeat", 30)["01"]["sightings"], 30)
        self.assertEqual(self.facts("repeat", 30)["01"]["amount"], "18400.00")
        # Fixed: issued 90 days before day 1, paid on day 12.
        self.assertIn("01", self.facts("paid", 11))
        self.assertNotIn("01", self.facts("paid", 12))
        # Grows: a second instalment on day 8 moves it up.
        self.assertEqual(self.first("grows", 7), [("ar", "03"), ("ar", "02"), ("ar", "01")])
        self.assertEqual(self.first("grows", 8), [("ar", "01"), ("ar", "03"), ("ar", "02")])
        # Leaves the window: listed for the whole month, no longer current from day 6.
        self.assertIsNot(self.facts("leaves_window", 5)["01"]["open"], False)
        self.assertTrue(all(self.facts("leaves_window", d)["01"]["open"] is False
                            for d in range(6, 31)))
        # No reference: one entry whose amount follows the lines.
        blank = [self.facts("blank_refs", d)[""] for d in (2, 4, 6, 10)]
        sizes = [float(f["amount"]) for f in blank]
        self.assertTrue(sizes[0] < sizes[1] < sizes[2] and sizes[3] < sizes[2])
        # Reappears: fixed on day 6, back on day 18.
        self.assertEqual([d for d in range(1, 31) if "01" in self.facts("returns", d)],
                         [3, 4, 5, *range(18, 31)])
        # Snooze: 15% growth wakes one on day 4, the other sleeps its seven days.
        asleep = {ref: [d for d in range(1, 31) if not self.facts("snoozed", d)[ref]["open"]]
                  for ref in ("01", "02", "03")}
        self.assertEqual(asleep, {"01": [1, 2, 3], "02": [*range(1, 8)], "03": [10, 11, 12]})
        # Two sellers share references and nothing else.
        self.assertNotIn("01", self.facts("two_sellers", 8, seller=1))
        self.assertIn("01", self.facts("two_sellers", 8, seller=0))
        # A cut-off, foreign or late file proves nothing.
        for name, days in (("cut_off", (15, 18, 22)), ("wrong_file", (15,))):
            for day in days:
                self.assertEqual(self.facts(name, day - 1).keys(), self.facts(name, day).keys())
        self.assertNotIn("03", self.facts("late_file", 20))

    def test_ranking_puts_overdue_before_large_before_small(self):
        def fact(ref, amount, due="", date="2026-04-01"):
            return dict(source="ar", ref=ref, cause="", amount=amount, due=due, date=date, open=True)

        rows = [fact("small", "4999.99"), fact("large", "5000.00"), fact("huge", "90000.00"),
                fact("soon", "10.00", day_iso(8)), fact("later", "20.00", day_iso(9)),
                fact("overdue", "300.00", "2026-03-20"), fact("older", "5000.00", date="2026-03-31")]
        self.assertEqual([ref for _, ref, _ in month.ranking(day_iso(1), rows, {})],
                         ["overdue", "soon", "huge", "older", "large"])

    def test_every_seed_reconciles_and_stays_private(self):
        for seed in (0, 1, 2**31 - 1):
            _, rows = scenarios.generate(seed, scope="operator")
            self.assertEqual(len(rows), 18)
            for case in rows:
                sent = world.encode(case["input"])
                for private in ("sightings", "facts", "must", "expected"):
                    self.assertNotIn(f'"{private}"', sent)
        for upload in self.cases["busy"]["input"]["uploads"]:
            for rows in observe.export_rows(self.cases["busy"]["input"]["files"], upload).values():
                self.assertFalse([k for row in rows for k in row if k.startswith("_")])

    def test_fixture_that_disagrees_with_its_answers_is_rejected(self):
        def lose_ledger_line(case):
            case["input"]["files"]["settlement.ledger"].pop(35)

        def change_amount(case):
            case["input"]["files"]["ar.invoices"][-1]["金额"] = "1.00"

        def forget_problem(case):
            case["expected"]["days"][9]["pages"][0]["facts"].pop()

        def invent_problem(case):
            facts = case["expected"]["days"][9]["pages"][0]["facts"]
            facts.append(dict(facts[0], ref="A999"))

        for change in (lose_ledger_line, change_amount, forget_problem, invent_problem):
            case = deepcopy(self.cases["busy"])
            change(case)
            case["document_sha256"] = world.digest(case["input"])
            with self.subTest(change.__name__), self.assertRaises(ValueError):
                scenarios.validate(case)

    def test_a_perfect_month_passes_and_each_mistake_is_named(self):
        for name, case in self.cases.items():
            if name != "anonymous":
                result = judge.grade(case, perfect_month(case))
                self.assertEqual(result["errors"], [], name)

        def page(seen, day):
            return seen["days"][day - 1]["pages"][0]

        def twice(seen):
            page(seen, 9)["list"][0][5] = 2

        def never_listed(seen):
            for day in seen["days"]:
                rows = day["pages"][0]["list"]
                rows[:] = [r for r in rows if not r[1].endswith("03")]

        def closed_too_early(seen):
            page(seen, 20)["list"].pop(0)

        def still_there(seen):
            page(seen, 12)["list"].append(page(seen, 11)["list"][0])

        def invented(seen):
            page(seen, 4)["list"].append(["threeflow", "X1", "缺流", "open", 5.0, 1])

        def off_by_a_cent(seen):
            page(seen, 4)["list"][0][4] += 0.01

        def swapped(seen):
            page(seen, 4)["top"].reverse()

        def counted_again(seen):
            seen["history"][0][0][3] += 1

        def lost_a_day(seen):
            seen["days"].pop()

        for change, check in ((twice, "duplicates"), (never_listed, "missed"),
                              (closed_too_early, "wrong_closures"), (still_there, "left_open"),
                              (invented, "false_alarms"), (off_by_a_cent, "wrong_amounts"),
                              (swapped, "top_five"), (counted_again, "history"),
                              (lost_a_day, "days")):
            seen = perfect_month(self.cases["paid"])
            change(seen)
            with self.subTest(check):
                result = judge.grade(self.cases["paid"], seen)
                self.assertEqual(result["state"], "fail")
                self.assertIn(check, result["errors"])

    def test_old_worklists_are_scored_like_the_morning_page(self):
        """A revision without the morning page is measured on what it does show: every
        upload adds its rows again. Once the approved baseline has the page, it must pass."""
        case = self.cases["repeat"]
        with execute.worker(execute.snapshots()["baseline"]) as run:
            seen = run(case["input"])
        errors = judge.grade(case, seen)["errors"]
        if seen["http"] == 404:
            self.assertEqual(errors, ["http", "duplicates", "top_five", "history"])
        else:
            self.assertEqual(errors, [])


def day_iso(day):
    return month.on(day)


class StatsTests(unittest.TestCase):
    def test_wilson_lower_is_conservative_and_bounded(self):
        self.assertEqual(stats.wilson_lower(0, 0), 0.0)
        self.assertGreater(stats.wilson_lower(10, 10), 0.7)
        self.assertLess(stats.wilson_lower(10, 10), 1.0)
        self.assertLess(stats.wilson_lower(7, 10), 0.7)
        self.assertLess(stats.wilson_lower(7, 10), stats.wilson_lower(8, 10))

    def test_percentile_is_nearest_rank(self):
        self.assertEqual(stats.percentile([], 95), 0.0)
        self.assertEqual(stats.percentile([4, 1, 3, 2], 50), 2.0)
        self.assertEqual(stats.percentile([4, 1, 3, 2], 95), 4.0)


class IsolationTests(unittest.TestCase):
    def test_worker_write_guard_limits_writes_to_disposable_roots(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as other:
            previous = observe.ALLOWED_WRITE_ROOTS
            observe.ALLOWED_WRITE_ROOTS = (os.path.realpath(temp),)
            try:
                inside = os.path.join(temp, "ok.txt")
                outside = os.path.join(other, "no.txt")
                self.assertTrue(observe._writes_allowed(inside))
                self.assertFalse(observe._writes_allowed(outside))
                observe.offline("open", (outside, "r", 0))
                with self.assertRaises(PermissionError):
                    observe.offline("open", (outside, "w", 0))
                with self.assertRaises(PermissionError):
                    observe.offline("socket.connect", ("127.0.0.1", 80))
            finally:
                observe.ALLOWED_WRITE_ROOTS = previous


class LiveBudgetTests(unittest.TestCase):
    def test_live_evaluation_requires_named_approval_and_positive_budget(self):
        with self.assertRaises(ValueError):
            live_eval.validate_approval(0, "Bruce")
        with self.assertRaises(ValueError):
            live_eval.validate_approval(5, "")
        self.assertEqual(live_eval.validate_approval(5, "Bruce"), 5.0)

    def test_budget_stops_before_a_call_would_exceed_the_ceiling(self):
        budget = live_eval.Budget(1.0)
        self.assertEqual(budget.charge(0.4), 0.4)
        with self.assertRaises(live_eval.BudgetExceeded):
            budget.charge(0.7)
        self.assertEqual(budget.spent, 0.4)


class GateTests(unittest.TestCase):
    def test_default_gates_require_confident_evidence_and_guard_cost_latency(self):
        gates = engine.gate_settings({})
        self.assertEqual(gates["min_confidence"], 0.9)
        base = {"cases": 10, "latency_ms": {"p95": 200.0}, "model_calls": 10,
                "input_tokens": 1000, "output_tokens": 500}
        candidate = dict(base)
        sides = {"ar": {"baseline": base, "candidate": candidate}}
        self.assertEqual(engine.performance_regressions(sides, gates), [])
        slow = dict(candidate, latency_ms={"p95": 1500.0})
        self.assertEqual(engine.performance_regressions(
            {"ar": {"baseline": base, "candidate": slow}}, gates), ["latency:ar"])
        costly = dict(candidate, model_calls=21)
        self.assertEqual(engine.performance_regressions(
            {"ar": {"baseline": base, "candidate": costly}}, gates), ["model_calls:ar"])
        tokeny = dict(candidate, input_tokens=2501)
        self.assertEqual(engine.performance_regressions(
            {"ar": {"baseline": base, "candidate": tokeny}}, gates), ["tokens:ar"])
        with self.assertRaises(ValueError):
            engine.gate_settings({"min_confidence": 1.5})
        with self.assertRaises(ValueError):
            engine.gate_settings({"max_latency_ratio": -1})


if __name__ == "__main__":
    unittest.main()
