"""Tests for the bounded recursive-improvement framework."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "improvement"))

from autonomy import (audit, budget, cycles, knowledge, opportunities, policy, pr,  # noqa: E402
                      report, research)


class KnowledgeAndPolicyTests(unittest.TestCase):
    def test_knowledge_is_append_only_deduped_and_private_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "records.jsonl"
            item = {
                "kind": "lesson", "source": "test", "title": "A lesson",
                "summary": "Keep deterministic engines authoritative.",
                "evidence": ["docs/example.md"], "tags": ["test"], "confidence": 0.8,
            }
            first, added = knowledge.append(item, path)
            again, added_again = knowledge.append(item, path)
            self.assertTrue(added)
            self.assertFalse(added_again)
            self.assertEqual(first["id"], again["id"])
            self.assertEqual(len(knowledge.load(path)), 1)
            with self.assertRaises(ValueError):
                knowledge.append(dict(item, title="sk-" + "x" * 24), path)
            with self.assertRaises(ValueError):
                knowledge.append(dict(item, summary="Contact seller@example.com"), path)
            with self.assertRaises(ValueError):
                knowledge.append(dict(item, password="never"), path)

    def test_policy_requires_policy_switch_and_twenty_real_shadow_cycles(self):
        baseline = policy.load_policy()
        self.assertFalse(policy.recurring_allowed(baseline, [])[0])
        enabled = dict(baseline, recurring_enabled=True)
        self.assertFalse(policy.recurring_allowed(enabled, [])[0])
        development = [{
            "kind": "cycle", "cycle": {
                "mode": "shadow", "validation_only": False,
                "implementation": {"changed": True},
            }
        } for _ in range(20)]
        validation = [{
            "kind": "cycle", "cycle": {
                "mode": "shadow", "validation_only": True,
                "implementation": {"changed": True},
            }
        } for _ in range(20)]
        self.assertTrue(policy.recurring_allowed(enabled, development)[0])
        self.assertFalse(policy.recurring_allowed(enabled, validation)[0])


class BudgetAndScoringTests(unittest.TestCase):
    def test_budgets_reject_overspend_and_sum_weekly_usage(self):
        data = policy.load_policy()
        usage = budget.empty_usage()
        usage["spend_cny"] = 1.0
        with self.assertRaises(ValueError):
            budget.check_usage(usage, data["budgets"]["per_cycle"])
        records = [{
            "kind": "cycle", "cycle": {
                "week": "2026-W51",
                "usage": {"minutes": 2.0, "spend_cny": 0.0, "model_calls": 0,
                          "tokens": 0, "external_searches": 0},
            }
        }]
        self.assertEqual(budget.weekly_usage(records, "2026-W51")["minutes"], 2.0)
        budget.check_weekly(budget.weekly_usage(records, "2026-W51"), data, "2026-W51")

    def test_opportunity_scoring_prefers_value_and_halves_untrusted_research(self):
        base = {
            "id": "a", "title": "A", "summary": "s", "acceptance": ["works"],
            "impact": 9, "urgency": 8, "effort": 2, "risk": 2, "confidence": 0.9,
        }
        untrusted = dict(base, id="b", trust="untrusted-external")
        self.assertGreater(opportunities.score(base), opportunities.score(untrusted))
        ranked = opportunities.rank([untrusted, base])
        self.assertEqual(ranked[0]["id"], "a")
        self.assertEqual([item["rank"] for item in ranked], [1, 2])


class AuditAndResearchTests(unittest.TestCase):
    def test_audit_finds_syntax_errors_and_markers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "good.py").write_text("VALUE = 1\n", encoding="utf-8")
            (root / "bad.py").write_text("def broken(:\n", encoding="utf-8")
            (root / "notes.md").write_text("TODO: review this\n", encoding="utf-8")
            result = audit.run_audit(root, frontend=False)
            self.assertEqual(len(result["python_syntax_errors"]), 1)
            self.assertTrue(any(item["file"] == "notes.md" for item in result["markers"]))

    def test_research_results_are_untrusted_deduped_records(self):
        def search(query):
            return [
                {"title": "Seller need", "url": "https://example.test/a",
                 "snippet": "Cash flow", "published": "2026-12-01"},
                {"title": "Duplicate", "url": "https://example.test/a",
                 "snippet": "again"},
            ]
        records = research.collect(["q"], search, category="customer_needs")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["trust"], "untrusted-external")
        self.assertIn("research", records[0]["tags"])
        self.assertIn("customer_needs", records[0]["tags"])


class CycleAndReportTests(unittest.TestCase):
    def test_shadow_cycle_uses_isolated_worktree_and_records_verdict(self):
        with tempfile.TemporaryDirectory() as temp:
            policy_data = policy.load_policy()
            knowledge_path = Path(temp) / "records.jsonl"
            opportunity = cycles.shadow_validation_opportunities(1)[0]
            record, added = cycles.run_shadow_validation_cycle(
                1, opportunity, policy_data,
                evaluator=lambda worktree, seed: {
                    "verdict": "NO_MEASURED_GAIN", "reasons": [], "state": "completed",
                    "counts": {"pass": 10}, "done": 10, "evaluator": "fake",
                },
                knowledge_path=knowledge_path,
            )
            self.assertTrue(added)
            self.assertTrue(record["cycle"]["validation_only"])
            self.assertEqual(record["cycle"]["evaluation"]["verdict"], "NO_MEASURED_GAIN")
            self.assertEqual(record["cycle"]["review"]["status"], "passed")
            self.assertEqual(len(knowledge.load(knowledge_path)), 1)
            draft = record["cycle"]["pr"]
            self.assertTrue(draft["draft"])
            self.assertFalse(draft["submitted"])
            self.assertFalse(pr.submit_draft(draft)["submitted"])

    def test_emergency_stop_blocks_a_cycle(self):
        with tempfile.TemporaryDirectory() as temp:
            policy_data = policy.load_policy()
            stop_path = Path(temp) / "STOP"
            stop_path.write_text("stop", encoding="utf-8")
            policy_data["emergency_stop"] = dict(policy_data["emergency_stop"],
                                                 file=str(stop_path))
            self.assertTrue(policy.stop_requested(policy_data))
            opportunity = cycles.shadow_validation_opportunities(1)[0]
            with self.assertRaises(RuntimeError):
                cycles.run_shadow_validation_cycle(
                    1, opportunity, policy_data,
                    knowledge_path=Path(temp) / "records.jsonl")

    def test_shadow_development_cycle_marks_real_candidate_and_counts_toward_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            policy_data = policy.load_policy()
            knowledge_path = Path(temp) / "records.jsonl"
            opportunity = cycles.shadow_validation_opportunities(1)[0]

            def change(worktree):
                path = Path(worktree) / "app.py"
                path.write_text(path.read_text(encoding="utf-8")
                                + "\n# test-only shadow change\n", encoding="utf-8")

            record, added = cycles.run_shadow_development_cycle(
                1, opportunity, policy_data, change_fn=change,
                evaluator=lambda worktree, seed: {
                    "verdict": "NO_MEASURED_GAIN", "reasons": [], "state": "completed",
                    "counts": {"pass": 10}, "done": 10, "evaluator": "fake",
                },
                knowledge_path=knowledge_path,
            )
            self.assertTrue(added)
            self.assertFalse(record["cycle"]["validation_only"])
            self.assertEqual(policy.shadow_development_cycles(
                knowledge.load(knowledge_path)), 1)

    def test_weekly_report_contains_cycles_and_verdicts(self):
        record = {
            "kind": "cycle", "cycle": {
                "number": 1, "week": "2026-W51", "validation_only": True,
                "opportunity": {"title": "A test opportunity"},
                "evaluation": {"verdict": "NO_MEASURED_GAIN"},
                "lessons": ["A recorded lesson"],
                "usage": {"minutes": 1.0, "spend_cny": 0.0, "model_calls": 0,
                          "tokens": 0, "external_searches": 0},
            }
        }
        text = report.weekly_report([record], policy.load_policy(), "2026-W51")
        self.assertIn("A test opportunity", text)
        self.assertIn("NO_MEASURED_GAIN", text)
        self.assertIn("A recorded lesson", text)


if __name__ == "__main__":
    unittest.main()
