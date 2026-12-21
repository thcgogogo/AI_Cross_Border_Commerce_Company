"""Weekly management report for the bounded autonomy loop."""
from . import budget


def weekly_report(records, policy, week):
    cycles = [record for record in records
              if record.get("kind") == "cycle"
              and (record.get("cycle") or {}).get("week") == week]
    verdicts = {}
    for record in cycles:
        verdict = ((record.get("cycle") or {}).get("evaluation") or {}).get("verdict")
        verdicts[verdict] = verdicts.get(verdict, 0) + 1
    usage = budget.weekly_usage(records, week)
    development = [record for record in cycles
                   if not (record.get("cycle") or {}).get("validation_only")]
    lessons = sorted({lesson for record in cycles
                      for lesson in (record.get("cycle") or {}).get("lessons") or []})
    rows = []
    for record in cycles:
        cycle = record.get("cycle") or {}
        opportunity = cycle.get("opportunity") or {}
        evaluation = cycle.get("evaluation") or {}
        rows.append(
            f"| {cycle.get('number')} | {opportunity.get('title', '')} | "
            f"{evaluation.get('verdict')} | "
            f"{'validation' if cycle.get('validation_only') else 'development'} |")
    lines = [
        f"# Weekly autonomy report — {week}",
        "",
        f"- Cycles recorded: **{len(cycles)}** "
        f"({len(development)} shadow development, "
        f"{len(cycles) - len(development)} validation-only)",
        f"- Verdicts: {verdicts or 'none'}",
        f"- Usage: {usage}",
        f"- Emergency stop requested: **{policy.get('emergency_stop', {}).get('file')}** "
        "(see policy for the live check)",
        "",
        "## Cycles",
        "",
        "| # | Opportunity | Verdict | Type |",
        "| ---: | --- | --- | --- |",
        *rows,
        "",
        "## Lessons",
        "",
        *(f"- {lesson}" for lesson in lessons or ["No lessons recorded yet."]),
        "",
        "## Decisions requiring Bruce",
        "",
        "- Review any shadow development cycles and decide whether to request a real draft PR.",
        "- Recurring autonomous implementation remains disabled unless policy and the "
        "20 real shadow-cycle gate both permit it.",
        "- Any live-model or online-research budget must be approved explicitly.",
        "",
    ]
    return "\n".join(lines)
