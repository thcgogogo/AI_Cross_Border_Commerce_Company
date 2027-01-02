"""Test the judge independently of the application's own pytest and conftest."""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark
import evaluate
import runner


def receipt():
    return {"core_sha256": "c"*64, "source_sha256": "a"*64,
            "probe_repetitions": 2, "system": "test", "python": "3.11",
            "regression": {"ids_sha256": runner.SUITE_ID,
                           "collected": runner.BASELINE_TEST_COUNT,
                           "passed": runner.BASELINE_TEST_COUNT,
                           "by_module": {"sample": runner.BASELINE_TEST_COUNT},
                           "failed": [], "skipped": []},
            "additional": None,
            "gates": dict.fromkeys(benchmark.reference(), True),
            "objectives": dict.fromkeys(benchmark.OBJECTIVES, False)}


class TestVerdicts(unittest.TestCase):
    def setUp(self):
        self.base = receipt()
        self.better = deepcopy(self.base)
        self.better["source_sha256"] = "b"*64
        self.better["objectives"].update(dict.fromkeys(benchmark.OBJECTIVES, True))

    def test_improvement_requires_an_observed_gain(self):
        self.assertEqual(evaluate.judge(self.base, self.better),
                         ("IMPROVED", ["market_intel.availability"]))
        candidate = dict(self.base, source_sha256="d"*64, elapsed_seconds=0,
                         additional={"collected": 800, "passed": 800, "failed": [], "skipped": [],
                                     "by_module": {"new": 800}, "ids_sha256": "e"*64})
        self.assertEqual(evaluate.judge(self.base, candidate)[0], "NO_MEASURED_GAIN")
        self.assertEqual(evaluate.judge(self.base, self.base)[0], "NO_MEASURED_GAIN")

    def test_every_mandatory_failure_overrides_gain(self):
        for name in self.better["gates"]:
            with self.subTest(name=name):
                candidate = deepcopy(self.better)
                candidate["gates"][name] = False
                self.assertEqual(evaluate.judge(self.base, candidate), ("REGRESSION", [name]))

    def test_no_tradeoff_between_objectives(self):
        self.base["objectives"]["market_intel.waiting"] = True
        self.better["objectives"]["market_intel.waiting"] = False
        self.assertEqual(evaluate.judge(self.base, self.better),
                         ("REGRESSION", ["market_intel.waiting"]))

    def test_one_sided_status_change_is_not_a_win(self):
        self.better["objectives"]["market_intel.waiting"] = False
        self.assertEqual(evaluate.judge(self.base, self.better)[0], "NO_MEASURED_GAIN")

    def test_failure_in_any_suite_vetoes_improvement(self):
        for suite in ("regression", "additional"):
            candidate = deepcopy(self.better)
            candidate[suite] = dict(candidate["regression"],
                                    passed=runner.BASELINE_TEST_COUNT - 1,
                                    failed=["lost test"])
            self.assertEqual(evaluate.judge(self.base, candidate), ("REGRESSION", ["lost test"]))

    def test_bad_reference_is_not_a_target_to_beat(self):
        self.base["gates"]["cash.fx"] = False
        self.assertEqual(evaluate.judge(self.base, self.better)[0], "INCONCLUSIVE")

    def test_source_identical_but_observations_changed(self):
        self.better["source_sha256"] = self.base["source_sha256"]
        self.assertEqual(evaluate.judge(self.base, self.better)[0], "INCONCLUSIVE")

    def test_unmeasured_does_not_become_success(self):
        for change in ({"collected": 531}, {"skipped": ["something"]}, {"ids_sha256": "other"}):
            candidate = deepcopy(self.better)
            candidate["regression"].update(change)
            with self.assertRaises(ValueError):
                evaluate.judge(self.base, candidate)
        for key, value in (("gates", {}), ("objectives", {}), ("gates", {"catalogue": 1})):
            candidate = dict(self.better)
            candidate[key] = value
            with self.assertRaises(ValueError):
                evaluate.judge(self.base, candidate)

    def test_protected_digest_blocks(self):
        self.better["core_sha256"] = "different"
        self.assertEqual(evaluate.judge(self.base, self.better)[0], "BLOCKED")

    def test_invalid_metadata_vetoes_improvement(self):
        for changes in ({"source_sha256": ""}, {"probe_repetitions": 0},
                        {"regression": dict(self.better["regression"], by_module={})}):
            with self.assertRaises(ValueError):
                evaluate.judge(self.base, dict(self.better, **changes))
        self.assertEqual(evaluate.judge(self.base, dict(self.better, python="other"))[0],
                         "INCONCLUSIVE")


class TestBaseline(unittest.TestCase):
    def test_active_manifest_matches_the_loaded_reference(self):
        self.assertEqual(runner.BASELINE["commit"], runner.BASE)
        self.assertEqual(runner.BASELINE_VERSION, "v14")
        self.assertEqual(runner.BASELINE_TEST_COUNT, 3647)

    def test_manifest_validation_rejects_unapproved_or_incomplete_records(self):
        good = json.loads(runner.BASELINE_FILE.read_text(encoding="utf-8"))
        bad = [
            {k: v for k, v in good.items() if k != "commit"},
            dict(good, schema=2),
            dict(good, commit="main"),
            dict(good, test_inventory_sha256="0" * 63),
            dict(good, regression_test_count=0),
            dict(good, approved=False),
            dict(good, approved_by=""),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            for record in bad:
                with self.subTest(record=record):
                    path.write_text(json.dumps(record))
                    with self.assertRaises(ValueError):
                        runner.load_baseline(path)


class TestEvidence(unittest.TestCase):
    def test_candidate_cannot_substitute_judge(self):
        files = dict.fromkeys(runner.CORE, b"baseline")
        altered = dict(files, **{"improvement/benchmark.py": b"changed outcomes"})
        with patch.object(runner, "snapshot", side_effect=[files, altered]), \
                patch.object(runner, "measure") as execute:
            report = {"evaluator_sha256": evaluate.evaluator_id()}
            self.assertEqual(evaluate.evaluate(Path("."), "WORKTREE", report)[0], "BLOCKED")
            execute.assert_not_called()

    def test_excludes_state_and_does_not_forward_environment(self):
        for path in ("assets/.env", "tests/secret.key", "frontend/.config/x", "tests/private.db"):
            self.assertFalse(runner.included(path))
        for path in (".env", "data/a.db", "memory_store/a", "outputs/z", "uploads/y", "../app.py"):
            with self.assertRaises(ValueError):
                runner.included(path)
        with patch.dict(os.environ, {"DEMO_API_KEY": "secret", "DATABASE_URL": "live"}), \
                patch.object(runner.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                runner.child({"app.py": b""})
            env = run.call_args.kwargs["env"]
            self.assertNotIn("DEMO_API_KEY", env)
            self.assertNotIn("DATABASE_URL", env)
            self.assertEqual(env["SKIP_DOTENV"], "1")
            self.assertFalse(Path(env["HOME"]).exists())

    def test_probe_disagreement_and_missing_data_stop_before_pytest(self):
        good = {**benchmark.reference(), **benchmark.OBJECTIVES}
        for responses in ([good, dict(good, catalogue=[])], [{}, {}]):
            with patch.object(runner, "child", side_effect=responses):
                with self.assertRaises(ValueError):
                    runner.measure({}, {}, [])

    def test_changed_working_tree_invalidates_result(self):
        files = dict.fromkeys(runner.CORE, b"x")
        candidate = dict(files, **{"app.py": b"x = 1"})
        changed = dict(candidate, **{"app.py": b"x = 2"})
        with patch.object(runner, "snapshot", side_effect=[files, candidate, changed]), \
                patch.object(runner, "measure", return_value=receipt()), redirect_stdout(io.StringIO()):
            self.assertEqual(evaluate.evaluate(Path("."), "WORKTREE", {})[0], "INCONCLUSIVE")

    def test_malformed_results_do_not_pass(self):
        for raw in ('{"x":true,"x":false}', '{"x":NaN}', 'Infinity'):
            with self.assertRaises(ValueError):
                json.loads(raw, object_pairs_hook=runner.unique, parse_constant=runner.invalid_number)
        for actual, gold in [(True, 1), (0, False), (None, 0), ("5.00", 5),
                             ({"a": 1, "b": 2}, {"a": 1}), ([1, 2], [1])]:
            self.assertFalse(benchmark.matches(actual, gold))

    def test_invalid_pytest_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "results.xml"
            case = '<testcase classname="A" name="B"/>'
            for xml, code in [("", 0), (case * 2, 0), (case, 1), (case, 5)]:
                path.write_text("<testsuite>" + xml + "</testsuite>")
                with self.assertRaises(ValueError):
                    runner.read_suite(path, code)

    def test_preflight_denies_changes_before_execution(self):
        files = dict.fromkeys(runner.CORE, b"original")
        files.update({"tests/test_gate.py": b"test", "pyproject.toml": b"config"})
        for name in files:
            candidate = dict(files)
            del candidate[name]
            with patch.object(runner, "snapshot", side_effect=[files, candidate]), \
                    patch.object(runner, "measure") as execute:
                self.assertEqual(evaluate.evaluate(Path("."), "WORKTREE", {}), ("BLOCKED", [name]))
                execute.assert_not_called()
        altered = dict(files, **{"tests/conftest.py": b"new plugin", "tests/test_gate.py": b"pass"})
        self.assertEqual(runner.changes(files, altered)[1], ["tests/conftest.py", "tests/test_gate.py"])

    def test_output_not_reused_after_interruption(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            path = Path(tmp) / "report.json"
            with patch.object(runner, "snapshot", side_effect=ValueError("worker stopped")):
                self.assertEqual(evaluate.main(["--out", str(path)]), 4)
            self.assertEqual(json.loads(path.read_text())["verdict"], "INCONCLUSIVE")
            self.assertFalse(json.loads(path.read_text())["release_authorized"])
            with self.assertRaises(SystemExit):
                evaluate.main(["--out", str(path)])

    def test_shared_route_guards_allow_only_unrelated_edits(self):
        code = b"def brain_experience():\n    return 1\n"
        base = {"app.py": code}
        for body in (b"", code.replace(b"1", b"0"), b"@other_route\n" + code):
            self.assertEqual(runner.changes(base, {"app.py": body})[1], ["app.py"])
        self.assertFalse(runner.changes(base, {"app.py": code + b"# comment\nX = 42"})[1])


class TestParts(unittest.TestCase):
    """The pinned suite runs in parts at the same time and gives the result of one run."""

    def setUp(self):
        self.files = {f"tests/test_{name}.py": b"def test_it():\n    pass\n"
                      for name in ("a", "b", "c", "d", "e")}

    def test_every_pinned_file_is_in_one_part(self):
        files = runner.snapshot(runner.HERE.parent, runner.BASE)
        parts = runner.split(files)
        self.assertEqual(len(parts), runner.PARTS)
        self.assertEqual(sorted(sum(parts, [])), sorted(filter(runner.is_test, files)))
        self.assertEqual(parts, runner.split(dict(reversed(files.items()))))
        sizes = [sum(len(files[name]) for name in part) for part in parts]
        self.assertLess(max(sizes), 1.1 * min(sizes))

    def test_joined_names_are_the_pinned_inventory(self):
        # Every test is reported as skipped, so this checks the names without the long run.
        files = runner.snapshot(runner.HERE.parent, runner.BASE)
        files["tests/conftest.py"] += b"""

def pytest_collection_modifyitems(items):
    for item in items:
        item.add_marker(pytest.mark.skip)
"""
        suite = runner.run_suite(files)
        self.assertEqual(suite["ids_sha256"], runner.SUITE_ID)
        self.assertEqual(suite["collected"], runner.BASELINE_TEST_COUNT)
        self.assertEqual(len(suite["skipped"]), runner.BASELINE_TEST_COUNT)

    def test_parts_give_the_result_of_one_run(self):
        self.files["tests/test_c.py"] = b"def test_it():\n    assert False\n"
        suite = runner.run_suite(self.files)
        self.assertEqual(suite, runner.summary([runner.child(self.files, suite=["tests"])]))
        self.assertEqual(suite["failed"], ["tests.test_c::test_it"])
        self.assertEqual((suite["collected"], suite["passed"]), (5, 4))

    def test_a_lost_part_is_an_error(self):
        for lost in (b"import os\ndef test_it():\n    os._exit(0)\n", b"import nothing_here\n"):
            with self.subTest(lost=lost), self.assertRaises(ValueError):
                runner.run_suite(dict(self.files, **{"tests/test_c.py": lost}))
        with self.assertRaises(ValueError):
            runner.run_suite({"app.py": b""})

    def test_a_part_that_takes_too_long_is_an_error(self):
        def slow(files, *, suite):
            if "tests/test_c.py" in suite:
                raise runner.subprocess.TimeoutExpired("pytest", 900)
            return ["x::" + suite[0]], [], []
        with patch.object(runner, "child", side_effect=slow):
            with self.assertRaises(runner.subprocess.TimeoutExpired):
                runner.run_suite(self.files)

    def test_a_missing_or_doubled_test_is_an_error(self):
        good = {**benchmark.reference(), **benchmark.OBJECTIVES}
        part = (["tests.test_a::test_it"], [], [])
        with self.assertRaisesRegex(ValueError, "more than one part"):
            runner.summary([part, part])
        with patch.object(runner, "child", side_effect=[good, good, part]):
            with self.assertRaisesRegex(ValueError, "inventory differs"):
                runner.measure({}, {"tests/test_a.py": b""}, [])


class TestRealObservations(unittest.TestCase):
    def test_truncated_fees_do_not_pass(self):
        files = runner.snapshot(runner.HERE.parent, runner.BASE)
        engine = "agent_team/settlement_engine.py"
        files[engine] = files[engine].replace('"总手续费": _f2(fee_total)'.encode(),
                                              '"总手续费": int(fee_total)'.encode())
        observations = runner.child(files)
        self.assertEqual(observations["settlement.batch"]["总手续费"], 1)
        for name, expected in benchmark.reference().items():
            with self.subTest(case=name):
                self.assertEqual(benchmark.matches(observations[name], expected),
                                 not name.startswith("settlement."))

    def test_financial_corruption_despite_successful_internal_audit(self):
        # Change one output in a disposable snapshot only. Never edit a checkout.
        files = runner.snapshot(runner.HERE.parent, runner.BASE)
        expected = benchmark.reference()
        good = runner.child(files)
        self.assertTrue(all(benchmark.matches(good[k], v) for k, v in expected.items()))
        engine = "agent_team/settlement_engine.py"
        original = '"总手续费": _f2(fee_total)'.encode()
        self.assertEqual(files[engine].count(original), 1)
        files[engine] = files[engine].replace(original, original + b" + 0.01")
        wrong = runner.child(files)
        self.assertTrue(wrong["settlement.batch"]["bridge"])
        failed = {k for k, v in expected.items() if not benchmark.matches(wrong[k], v)}
        self.assertEqual(failed, {k for k in expected if k.startswith("settlement.")})
        bad = receipt()
        bad["gates"].update(dict.fromkeys(failed, False))
        bad["objectives"].update(dict.fromkeys(benchmark.OBJECTIVES, True))
        bad["source_sha256"] = runner.fingerprint(files)
        self.assertEqual(evaluate.judge(receipt(), bad)[0], "REGRESSION")


if __name__ == "__main__":
    unittest.main()
