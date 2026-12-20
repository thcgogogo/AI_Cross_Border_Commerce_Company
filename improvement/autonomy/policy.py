"""Load and enforce the project constitution and autonomy safety gates."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
POLICY_FILE = Path(__file__).resolve().with_name("policy.json")


def load_policy(path=None):
    path = Path(path) if path is not None else POLICY_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Unreadable autonomy policy: {path}") from exc
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("Autonomy policy schema must be 1")
    if not isinstance(data.get("owner"), str) or not data["owner"].strip():
        raise ValueError("Autonomy policy needs an owner")
    if type(data.get("shadow_cycles_required")) is not int or data["shadow_cycles_required"] < 0:
        raise ValueError("shadow_cycles_required must be a non-negative integer")
    if type(data.get("recurring_enabled")) is not bool:
        raise ValueError("recurring_enabled must be boolean")
    for key in ("budgets", "emergency_stop", "knowledge", "report_dir",
                "implementation_branch_prefix", "required_approvals"):
        if key not in data:
            raise ValueError("Autonomy policy missing: " + key)
    for group in ("per_cycle", "per_week"):
        if not isinstance(data["budgets"].get(group), dict):
            raise ValueError("Autonomy policy budget missing: " + group)
    return data


def stop_requested(policy):
    """True when the emergency stop file or environment flag is present."""
    env = policy.get("emergency_stop", {}).get("env")
    if env and (os.environ.get(env) or "").strip().lower() in (
            "1", "true", "yes", "on", "stop"):
        return True
    file_name = policy.get("emergency_stop", {}).get("file")
    return bool(file_name and (ROOT / file_name).exists())


def protected_paths():
    """The evaluator's protected architecture set, when available."""
    try:
        import runner
        return set(runner.CORE)
    except Exception:  # noqa: BLE001
        return set()


def shadow_development_cycles(records):
    """Real shadow cycles (implemented candidates, not validation drills)."""
    count = 0
    for record in records:
        if record.get("kind") != "cycle":
            continue
        cycle = record.get("cycle") or {}
        implementation = cycle.get("implementation") or {}
        if (cycle.get("mode") == "shadow"
                and not cycle.get("validation_only")
                and implementation.get("changed")):
            count += 1
    return count


def recurring_allowed(policy, records):
    """Return (allowed, reason). Requires a human-enabled policy and 20 real cycles."""
    if policy.get("recurring_enabled") is not True:
        return False, "Recurring autonomous implementation is disabled by policy"
    count = shadow_development_cycles(records)
    required = policy["shadow_cycles_required"]
    if count < required:
        return False, f"{count} shadow development cycles completed; {required} required"
    return True, ""
