"""Small deterministic statistics helpers for Company Lab evidence.

These are descriptive summaries, not a release gate by themselves. The Wilson
lower bound is the lower end of the 95% Wilson score interval for a binomial
pass rate; it is deliberately conservative so a small sample cannot look
better than it is.
"""
import math


def wilson_lower(successes, total, z=1.96):
    """One-sided lower confidence bound for a pass rate. 0 for an empty sample."""
    if total <= 0:
        return 0.0
    successes = max(0, min(int(successes), int(total)))
    p = successes / total
    denom = 1 + (z * z) / total
    centre = p + (z * z) / (2 * total)
    margin = z * math.sqrt((p * (1 - p) + (z * z) / (4 * total)) / total)
    return max(0.0, (centre - margin) / denom)


def percentile(values, q):
    """Nearest-rank percentile. Returns 0.0 for an empty sample."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return 0.0
    rank = max(1, math.ceil((q / 100.0) * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]
