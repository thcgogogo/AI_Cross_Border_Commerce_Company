# Bounded autonomy architecture

The framework separates discovery, implementation, evaluation and decision.
No layer may merge, deploy, send external communications or spend without
Bruce's explicit approval. The machine-readable rules are in
[policy.json](policy.json); the human version is [CONSTITUTION.md](CONSTITUTION.md).

## Runtime split

| Layer | Where it runs | May do | Must not do |
| --- | --- | --- | --- |
| Codex automation | Isolated self-hosted checkout | Read policy/knowledge; run audits and approved research; score opportunities; propose or implement on its own branch; invoke the evaluator; prepare a draft PR | Merge, deploy, push to `main`, bypass policy, use production credentials, exceed budget |
| GitHub Actions | Hosted or isolated self-hosted runner | Run regression tests, autonomy tests, read-only audit, weekly report and manual shadow validation | Hold production secrets or authorize a merge |
| Self-hosted runner | Disposable container/VM with no production keys and restricted egress | Execute shadow cycles and independent evaluation; upload evidence artifacts | Touch production data or make external business changes |

The manual `autonomy-shadow` workflow is gated by the
`AUTONOMY_SELF_HOSTED` repository variable so a runner is not used until one is
provisioned. The normal `regression` workflow runs the autonomy self-tests on
every push and pull request.

## Loop state

- **Policy and constitution:** `improvement/autonomy/policy.json`, `CONSTITUTION.md`.
- **Knowledge:** `improvement/knowledge/records.jsonl` (append-only, privacy-checked).
- **Reports:** `improvement/reports/weekly-<ISO week>.md`.
- **Emergency stop:** create `improvement/.local/EMERGENCY_STOP`, or set
  `TANGENT_AUTONOMY_STOP=1`. Every cycle checks it before changing anything.
- **Budgets:** per-cycle and weekly model/token/search/money limits; default is
  zero external spend. A cycle that cannot fit is blocked.

## Commands

```sh
.venv/bin/python -I -B improvement/autonomy_cli.py status
.venv/bin/python -I -B improvement/autonomy_cli.py audit
.venv/bin/python -I -B improvement/autonomy_cli.py score --input backlog.json
.venv/bin/python -I -B improvement/autonomy_cli.py shadow-drills --count 1
.venv/bin/python -I -B improvement/autonomy_cli.py development-cycle \
  --opportunity opportunity.json --patch candidate.diff --approve-development
.venv/bin/python -I -B improvement/autonomy_cli.py report --week 2026-W51
```

`shadow-drills` creates an isolated git worktree, applies an explicitly
inert comment-only candidate, runs the trusted Company Lab smoke suite against
that worktree (`TANGENT_EVAL_REPO`), performs a policy review, records the
verdict and draft PR payload in knowledge, and removes the worktree. It never
submits a PR or merges.

`development-cycle` is the reviewed implementer entry point. It accepts a
unified diff from an approved implementer (for example a Codex automation)
and requires the explicit `--approve-development` flag. It isolates the
candidate in a worktree, checks the changed paths, runs the trusted evaluator
(full suite by default), records the outcome and never merges or submits the
draft PR. These cycles, not validation drills, count toward the 20-cycle gate.

## Codex automation contract

An automation must use this repository's policy and CLI as its control plane.
It may generate a patch or a branch, but it must:

1. check `stop_requested` and budgets before starting;
2. keep all work in an isolated worktree or branch;
3. pass the candidate through the trusted evaluator and the policy review;
4. never submit a PR unless a human explicitly enables the draft-PR gate;
5. never set `recurring_enabled` or modify `shadow_cycles_required`;
6. record the outcome, failure and lesson in knowledge and include it in the
   weekly report.

The currently shipped cycle runner is validation-only. Real autonomous
implementation requires connecting a reviewed implementer (for example a Codex
automation) to the same pipeline and completing **20 real shadow development
cycles**. Validation-only drills do not satisfy that gate.

## Decision gate

Recurring autonomous implementation is enabled only when all are true:

- `policy.json` has `recurring_enabled: true` set by Bruce;
- at least 20 `kind: cycle` records have `mode: shadow`, `validation_only:
  false`, and an implemented change;
- the weekly report and budget ledger are current;
- the runner is isolated, has no production credentials and a read-only
  trusted evaluator.

Current state: recurring implementation is **disabled**, and the shipped
cycles are validation-only (20 validation rehearsals recorded; 0 real shadow
development cycles).
