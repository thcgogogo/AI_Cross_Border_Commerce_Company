"""Cycle and weekly development-budget accounting."""
USAGE_KEYS = ("minutes", "model_calls", "tokens", "spend_cny", "external_searches")


def empty_usage():
    return {key: 0.0 for key in USAGE_KEYS}


def add_usage(left, right):
    return {key: float(left.get(key, 0.0)) + float(right.get(key, 0.0))
            for key in USAGE_KEYS}


def _limit(budget, key):
    mapping = {
        "minutes": "max_minutes",
        "model_calls": "max_model_calls",
        "tokens": "max_tokens",
        "spend_cny": "max_spend_cny",
        "external_searches": "max_external_searches",
    }
    if mapping[key] not in budget:
        return float("inf")
    return float(budget[mapping[key]])


def check_usage(usage, budget, label="cycle"):
    """Raise ValueError if a usage record exceeds a budget."""
    for key in USAGE_KEYS:
        try:
            used = float(usage.get(key, 0.0))
        except (TypeError, ValueError):
            raise ValueError(f"Invalid {label} usage: {key}")
        if used < 0:
            raise ValueError(f"Invalid {label} usage: {key}")
        if used > _limit(budget, key):
            raise ValueError(
                f"{label} {key} budget exceeded: {used} > {_limit(budget, key)}")
    return True


def weekly_usage(records, week):
    """Sum cycle usage for ISO week labels such as 2026-W51."""
    total = empty_usage()
    for record in records:
        if record.get("kind") != "cycle":
            continue
        cycle = record.get("cycle") or {}
        if cycle.get("week") != week:
            continue
        total = add_usage(total, cycle.get("usage") or {})
    return total


def check_weekly(usage, policy, week):
    return check_usage(usage, policy["budgets"]["per_week"], f"week {week}")
