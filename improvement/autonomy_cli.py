"""CLI for the bounded Tangent AI improvement loop. Never merges or deploys."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from autonomy import audit, cycles, knowledge, opportunities, policy, report, research  # noqa: E402


def _store(policy_data):
    return ROOT / policy_data["knowledge"]


def cmd_status(args, policy_data):
    records = knowledge.load(_store(policy_data))
    allowed, reason = policy.recurring_allowed(policy_data, records)
    print(json.dumps({
        "owner": policy_data["owner"],
        "recurring_enabled": policy_data["recurring_enabled"],
        "recurring_allowed": allowed,
        "recurring_reason": reason,
        "emergency_stop": policy.stop_requested(policy_data),
        "records": len(records),
        "shadow_development_cycles": policy.shadow_development_cycles(records),
        "shadow_cycles_required": policy_data["shadow_cycles_required"],
        "budgets": policy_data["budgets"],
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_audit(args, policy_data):
    result = audit.run_audit(ROOT, run_tests=args.tests, frontend=not args.no_frontend)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.store:
        errors = result["python_syntax_errors"]
        record, added = knowledge.append({
            "kind": "audit",
            "source": "autonomy:audit",
            "title": "Engineering audit",
            "summary": (f"Python syntax errors: {len(errors)}; "
                        f"frontend available: {result['frontend_syntax']['available']}; "
                        f"markers: {len(result['markers'])}."),
            "evidence": errors[:20],
            "tags": ["audit", "engineering"],
            "confidence": 1.0,
            "trust": "internal",
        }, _store(policy_data))
        print(json.dumps({"stored": added, "id": record["id"]}))
    return 0


def cmd_research(args, policy_data):
    topics = research.load_topics()
    queries = topics[args.category]
    if not args.online:
        print(json.dumps({"category": args.category, "queries": queries,
                          "online": False}, ensure_ascii=False, indent=2))
        return 0
    if policy.stop_requested(policy_data):
        raise RuntimeError("Emergency stop requested")
    allowed = int(policy_data["budgets"]["per_cycle"].get("max_external_searches", 0))
    if allowed <= 0:
        raise RuntimeError("Online research requires an approved external-search budget")
    records = research.collect(queries[:allowed], research.market_intel_search,
                               category=args.category)
    stored = 0
    for record in records:
        _, added = knowledge.append(record, _store(policy_data))
        stored += int(added)
    print(json.dumps({"category": args.category, "found": len(records), "stored": stored,
                      "trust": "untrusted-external"}, ensure_ascii=False, indent=2))
    return 0


def cmd_score(args, policy_data):
    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
    items = json.loads(raw)
    if not isinstance(items, list):
        raise ValueError("Opportunity input must be a list")
    print(json.dumps(opportunities.rank(items), ensure_ascii=False, indent=2))
    return 0


def cmd_shadow_drills(args, policy_data):
    records = knowledge.load(_store(policy_data))
    existing = [int((record.get("cycle") or {}).get("number") or 0)
                for record in records if record.get("kind") == "cycle"]
    start = max(existing, default=0) + 1
    items = cycles.shadow_validation_opportunities(args.count, start=start)
    for offset, opportunity in enumerate(items):
        number = start + offset
        record, added = cycles.run_shadow_validation_cycle(
            number, opportunity, policy_data,
            seed=args.seed_base + number, base=args.base)
        evaluation = record["cycle"]["evaluation"]
        print(json.dumps({"cycle": number, "added": added,
                          "verdict": evaluation.get("verdict"),
                          "review": record["cycle"]["review"]["status"]},
                         ensure_ascii=False), flush=True)
    return 0


def cmd_development_cycle(args, policy_data):
    if not args.approve_development:
        raise RuntimeError("Human approval is required for a shadow development cycle")
    records = knowledge.load(_store(policy_data))
    existing = [int((record.get("cycle") or {}).get("number") or 0)
                for record in records if record.get("kind") == "cycle"]
    number = args.number or max(existing, default=0) + 1
    opportunity = json.loads(Path(args.opportunity).read_text(encoding="utf-8"))
    record, added = cycles.run_shadow_development_cycle(
        number, opportunity, policy_data, patch_path=args.patch,
        seed=args.seed_base + number, base=args.base, scope=args.scope)
    cycle = record["cycle"]
    print(json.dumps({"cycle": number, "added": added,
                      "verdict": cycle["evaluation"].get("verdict"),
                      "review": cycle["review"]["status"],
                      "decision": cycle["decision"]}, ensure_ascii=False))
    return 0


def cmd_report(args, policy_data):
    week = args.week or datetime.now(timezone.utc).strftime("%G-W%V")
    records = knowledge.load(_store(policy_data))
    text = report.weekly_report(records, policy_data, week)
    path = ROOT / policy_data["report_dir"] / f"weekly-{week}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(path)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    audit_parser = sub.add_parser("audit")
    audit_parser.add_argument("--tests", action="store_true")
    audit_parser.add_argument("--no-frontend", action="store_true")
    audit_parser.add_argument("--store", action="store_true")
    research_parser = sub.add_parser("research")
    research_parser.add_argument("--category", choices=["customer_needs", "competitors",
                                                        "technology"],
                                 required=True)
    research_parser.add_argument("--online", action="store_true")
    score_parser = sub.add_parser("score")
    score_parser.add_argument("--input", required=True)
    drill_parser = sub.add_parser("shadow-drills")
    drill_parser.add_argument("--count", type=int, default=1)
    drill_parser.add_argument("--seed-base", type=int, default=100)
    drill_parser.add_argument("--base", default="HEAD")
    dev_parser = sub.add_parser("development-cycle")
    dev_parser.add_argument("--number", type=int)
    dev_parser.add_argument("--opportunity", required=True)
    dev_parser.add_argument("--patch", required=True)
    dev_parser.add_argument("--approve-development", action="store_true")
    dev_parser.add_argument("--seed-base", type=int, default=200)
    dev_parser.add_argument("--base", default="HEAD")
    dev_parser.add_argument("--scope", choices=["smoke", "full"], default="full")
    report_parser = sub.add_parser("report")
    report_parser.add_argument("--week")
    args = parser.parse_args(argv)
    try:
        policy_data = policy.load_policy()
        handlers = {
            "status": cmd_status,
            "audit": cmd_audit,
            "research": cmd_research,
            "score": cmd_score,
            "shadow-drills": cmd_shadow_drills,
            "development-cycle": cmd_development_cycle,
            "report": cmd_report,
        }
        return handlers[args.command](args, policy_data)
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
