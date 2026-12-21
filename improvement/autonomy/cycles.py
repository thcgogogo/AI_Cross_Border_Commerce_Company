"""Bounded improvement cycles. Shadow cycles never merge or open a PR."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from . import budget, knowledge, opportunities, policy as policy_module, pr

ROOT = policy_module.ROOT


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def week_label(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    year, week, _ = stamp.isocalendar()
    return f"{year}-W{week:02d}"


def _git(repo, *args, check=True):
    result = subprocess.run(["git", "-C", str(repo), *args], text=True,
                            capture_output=True, timeout=120)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or "git command failed")
    return result.stdout


@contextmanager
def isolated_worktree(base="HEAD", repo=None):
    repo = Path(repo) if repo is not None else ROOT
    base_commit = _git(repo, "rev-parse", "--verify", base + "^{commit}").strip()
    temp = tempfile.mkdtemp(prefix="tangent-shadow-")
    candidate = Path(temp) / "candidate"
    try:
        _git(repo, "worktree", "add", "--detach", str(candidate), base_commit)
        yield candidate, base_commit
    finally:
        _git(repo, "worktree", "remove", "--force", str(candidate), check=False)
        shutil.rmtree(temp, ignore_errors=True)


def describe_change(worktree, implementer, summary):
    """Stage the candidate's changes and describe its patch for evidence."""
    changed = []
    for line in _git(worktree, "status", "--porcelain").splitlines():
        if line.strip():
            changed.append(line[3:].strip())
    _git(worktree, "add", "-A")
    diff = _git(worktree, "diff", "--cached", "--no-ext-diff")
    return {
        "implementer": implementer,
        "changed": bool(changed),
        "files": changed,
        "patch_sha256": hashlib.sha256(diff.encode("utf-8")).hexdigest(),
        "summary": summary,
    }


def apply_inert_candidate(worktree, marker):
    """Apply an inert comment-only shadow candidate and return its patch digest."""
    path = Path(worktree) / "app.py"
    text = path.read_text(encoding="utf-8")
    line = f"# {marker}\n"
    if line not in text:
        path.write_text(text.rstrip() + "\n\n" + line, encoding="utf-8")
    return describe_change(worktree, "inert-shadow-comment",
                           "Added an inert marker comment; no runtime behavior change.")


def apply_patch_file(worktree, patch_path):
    path = Path(patch_path)
    if not path.is_file():
        raise ValueError(f"Patch file not found: {path}")
    _git(worktree, "apply", "--check", str(path))
    _git(worktree, "apply", str(path))


def review_patch(worktree):
    changed = []
    for line in _git(worktree, "status", "--porcelain").splitlines():
        if line.strip():
            changed.append(line[3:].strip())
    forbidden = []
    protected = policy_module.protected_paths()
    for name in changed:
        if (name in protected or name in (".env",) or name.endswith((".pem", ".key"))
                or name.startswith("improvement/.local")):
            forbidden.append(name)
    return {
        "status": "blocked" if forbidden else "passed",
        "files": changed,
        "findings": forbidden,
    }


def evaluate_worktree(worktree, *, seed, trusted_root=None, scope="smoke", timeout=900):
    """Run the trusted Company Lab suite against the isolated candidate."""
    trusted_root = Path(trusted_root) if trusted_root is not None else ROOT
    with tempfile.TemporaryDirectory(prefix="shadow-eval-") as temp:
        db = Path(temp) / "lab.sqlite"
        env = dict(os.environ, TANGENT_EVAL_REPO=str(Path(worktree).resolve()),
                   SKIP_DOTENV="1")
        command = [sys.executable, "-I", "-B",
                   str(trusted_root / "improvement" / "lab.py"),
                   "--db", str(db), "run", "--scope", scope,
                   "--seed", str(seed), "--mode", "fusion"]
        result = subprocess.run(command, cwd=trusted_root, env=env, text=True,
                                capture_output=True, timeout=timeout)
    summary = None
    for line in reversed(result.stdout.splitlines()):
        if line.strip().startswith("{"):
            try:
                summary = json.loads(line)
            except ValueError:
                summary = None
            break
    if not isinstance(summary, dict):
        return {"returncode": result.returncode, "error": "No evaluation summary",
                "stderr": result.stderr[-500:]}
    return {
        "returncode": result.returncode,
        "state": summary.get("state"),
        "verdict": summary.get("verdict"),
        "reasons": summary.get("reasons") or [],
        "counts": summary.get("counts") or {},
        "done": summary.get("done"),
        "evaluator": "trusted-company-lab-" + scope,
    }


def _execute_cycle(number, opportunity, policy, candidate_fn, *, validation_only,
                   source, tags, trust, seed, base, repo, knowledge_path,
                   evaluator, scope):
    if policy_module.stop_requested(policy):
        raise RuntimeError("Emergency stop requested; no cycle started")
    repo = Path(repo) if repo is not None else ROOT
    opportunity = opportunities.normalize(opportunity)
    opportunity["priority_score"] = opportunities.score(opportunity)
    seed = 42 + number if seed is None else seed
    started_at = _now()
    started = time.monotonic()
    usage = budget.empty_usage()
    with isolated_worktree(base, repo) as (worktree, base_commit):
        implementation = candidate_fn(worktree)
        review = review_patch(worktree)
        evaluation = (evaluator(worktree, seed=seed) if evaluator is not None
                      else evaluate_worktree(worktree, seed=seed, scope=scope))
    usage["minutes"] = round((time.monotonic() - started) / 60.0, 4)
    finished_at = _now()
    try:
        budget.check_usage(usage, policy["budgets"]["per_cycle"])
        budget_status = "within"
    except ValueError as exc:
        budget_status = "exceeded: " + str(exc)
    label = "Shadow validation" if validation_only else "Shadow development"
    if review["status"] != "passed":
        decision = "blocked_by_review"
    elif evaluation.get("verdict") in ("REGRESSION", "BLOCKED"):
        decision = "rejected"
    elif validation_only:
        decision = "not_submitted (shadow validation)"
    else:
        decision = "draft_ready_for_human_review"
    cycle = {
        "number": number,
        "mode": "shadow",
        "validation_only": validation_only,
        "week": week_label(started_at),
        "started_at": started_at,
        "finished_at": finished_at,
        "base": base_commit,
        "opportunity": opportunity,
        "acceptance": opportunity["acceptance"],
        "implementation": implementation,
        "evaluation": evaluation,
        "review": review,
        "decision": decision,
        "pr": pr.draft({
            "opportunity": opportunity,
            "evaluation": evaluation,
            "implementation": implementation,
        }),
        "lessons": [
            ("Validation-only shadow cycle: the inert candidate was never eligible for merge."
             if validation_only else
             "Shadow development cycle: candidate is eligible only for human-reviewed draft work."),
            f"Independent evaluation verdict: {evaluation.get('verdict')}.",
        ],
        "usage": usage,
        "budget_status": budget_status,
    }
    record = knowledge.normalize({
        "kind": "cycle",
        "source": source,
        "title": f"{label} cycle {number}: {opportunity['title']}",
        "summary": (f"{label} cycle {number}; independent evaluation verdict "
                    f"{evaluation.get('verdict')}; no external action."),
        "evidence": [f"patch:{implementation['patch_sha256']}",
                     f"seed:{seed}", f"base:{base_commit}"],
        "tags": tags,
        "confidence": 1.0,
        "trust": trust,
        "cycle": cycle,
    })
    record, added = knowledge.append(
        record, knowledge_path if knowledge_path is not None else ROOT / policy["knowledge"])
    return record, added


def run_shadow_validation_cycle(number, opportunity, policy, *, seed=None, base="HEAD",
                                repo=None, knowledge_path=None, evaluator=None):
    """One full shadow validation cycle with an inert candidate; never submits or merges."""
    return _execute_cycle(
        number, opportunity, policy,
        lambda worktree: apply_inert_candidate(
            worktree, f"Shadow validation cycle {number}: inert candidate; no behavior change."),
        validation_only=True, source="autonomy:shadow-validation",
        tags=["cycle", "shadow", "validation"], trust="synthetic",
        seed=seed, base=base, repo=repo, knowledge_path=knowledge_path,
        evaluator=evaluator, scope="smoke")


def run_shadow_development_cycle(number, opportunity, policy, *, patch_path=None,
                                 change_fn=None, seed=None, base="HEAD", repo=None,
                                 knowledge_path=None, evaluator=None, scope="full",
                                 implementer="external-patch"):
    """Evaluate a real candidate produced by an approved implementer in isolation."""
    if (patch_path is None) == (change_fn is None):
        raise ValueError("Provide exactly one of patch_path or change_fn")

    def candidate(worktree):
        if patch_path is not None:
            apply_patch_file(worktree, patch_path)
        else:
            change_fn(worktree)
        return describe_change(worktree, implementer,
                               "Candidate change applied in an isolated worktree.")

    return _execute_cycle(
        number, opportunity, policy, candidate,
        validation_only=False, source="autonomy:shadow-development",
        tags=["cycle", "shadow", "development"], trust="internal",
        seed=seed, base=base, repo=repo, knowledge_path=knowledge_path,
        evaluator=evaluator, scope=scope)


def shadow_validation_opportunities(count=20, start=1):
    items = []
    for number in range(start, start + count):
        items.append({
            "id": f"shadow-validation-{number:02d}",
            "title": f"Shadow validation {number:02d}: bounded loop rehearsal",
            "summary": ("Exercise the full autonomy loop with an inert isolated candidate "
                        "to verify budgets, isolation, independent evaluation, review, "
                        "knowledge capture and reporting. This is not a business change."),
            "impact": 1, "urgency": 1, "effort": 1, "risk": 1, "confidence": 1.0,
            "acceptance": [
                "The cycle uses an isolated worktree and a comment-only candidate.",
                "Independent Company Lab smoke evaluation completes and records a verdict.",
                "Policy review passes and no protected file is touched.",
                "No PR is submitted, no branch is merged, and no external action occurs.",
                "The cycle is appended to project knowledge and included in the weekly report.",
            ],
            "trust": "synthetic",
        })
    return items
