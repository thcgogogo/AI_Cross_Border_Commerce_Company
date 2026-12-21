"""Deterministic opportunity scoring and prioritization."""


def _bounded(value, low, high, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def score(item):
    """Score 0-100 from impact, urgency, confidence, effort and risk.

    Untrusted online research is halved until a human promotes it to internal
    knowledge. Effort and risk are cost dimensions: higher is worse.
    """
    impact = _bounded(item.get("impact"), 0, 10, 5)
    urgency = _bounded(item.get("urgency"), 0, 10, 5)
    effort = _bounded(item.get("effort"), 0, 10, 5)
    risk = _bounded(item.get("risk"), 0, 10, 5)
    confidence = _bounded(item.get("confidence"), 0, 1, 0.5)
    value = (0.35 * impact + 0.20 * urgency + 0.20 * confidence * 10
             + 0.15 * (10 - effort) + 0.10 * (10 - risk))
    if item.get("trust") == "untrusted-external":
        value *= 0.5
    return round(value * 10, 2)


def rank(items):
    ranked = []
    for item in items:
        copy = dict(item)
        copy["priority_score"] = score(copy)
        ranked.append(copy)
    ranked.sort(key=lambda item: (-item["priority_score"],
                                  str(item.get("id") or ""),
                                  str(item.get("title") or "")))
    for index, item in enumerate(ranked, 1):
        item["rank"] = index
    return ranked


def normalize(item):
    if not isinstance(item, dict):
        raise ValueError("Opportunity must be a mapping")
    for key in ("id", "title", "summary"):
        if not isinstance(item.get(key), str) or not item[key].strip():
            raise ValueError("Opportunity needs " + key)
    acceptance = item.get("acceptance", [])
    if not isinstance(acceptance, list) or not acceptance or not all(
            isinstance(row, str) and row.strip() for row in acceptance):
        raise ValueError("Opportunity needs non-empty acceptance criteria")
    output = dict(item)
    for key in ("impact", "urgency", "effort", "risk"):
        output[key] = _bounded(item.get(key), 0, 10, 5)
    output["confidence"] = _bounded(item.get("confidence"), 0, 1, 0.5)
    output["acceptance"] = [row.strip() for row in acceptance]
    return output
