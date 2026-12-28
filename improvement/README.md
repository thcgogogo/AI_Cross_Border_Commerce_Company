# Independent evaluation

**Company Lab** now runs paired virtual-company simulations and provides a
local monitoring dashboard. See the [operator guide](LAB.md) for the workflow
matrix, controls, evidence and limitations. To open it from the project root,
run `.venv/bin/python -I -B improvement/lab.py serve` and visit
[127.0.0.1:8765](http://127.0.0.1:8765).

## Original regression benchmark

This is the first offline benchmark for the one-person commerce project. It measures
the pinned reference and optionally a candidate. It cannot merge, deploy, schedule
work, update its reference or authorize a release. The application never imports it.

The [initial comparison](initial_comparison.json) is a historical record from
before the extra evidence checks. It contains both the committed
baseline and a separately fingerprinted snapshot of the existing local edits.
The baseline is reproducible from Git. Reproducing the local result also requires
those edits, including the two additional test files.

## Calibration on December 13, 2026

The [calibration record](calibration.json) captures why the verdict changes.
These measurements used existing local application edits as the positive example.

| Snapshot | Pinned tests | Extra tests | Mandatory checks | Verdict |
| --- | ---: | ---: | ---: | --- |
| Committed reference | 530/530 | — | 32/32 | `BASELINE_OK` |
| Existing local source | 530/530 | 12/12 | 32/32 | `IMPROVED` for market intelligence availability |
| Local copy with fee truncation | 530/530 | 12/12 | 19/32 | `REGRESSION` |

For the negative control the runner replaced the displayed total fee in a
disposable copy with its integer part. One synthetic batch showed 1 yuan where
the three platform fees totaled 1.40 yuan. All application tests passed,
but the independent labels caught all 13 affected settlement cases. The positive
availability result remained in place and could not offset the error. The
evaluator self-tests reproduce this fault and a separate one-cent fee error
using the pinned source.

Comparing the same evidence against itself awarded no gain. Preflight also
blocked revision `4d734f3` because that revision lacks protected code and tests.

## Run

Use the project's development environment with `requirements-dev.txt` installed.
The source repository must contain the commit named by the active
[approved baseline](baselines/approved.json) (currently `v11`,
`aa37a8e479b45168519e88c6c21c712846311aef`). Fetch full history if using a shallow
clone. The existing scheduler test needs permission to bind to loopback for its
local debug SMTP server. No provider credentials are required.

From the project root, run the evaluator's own tests, then measure the committed
reference or compare it with local work. Use a new output filename each time.

```sh
.venv/bin/python -I -B improvement/test_evaluator.py -v
.venv/bin/python -I -B improvement/evaluate.py --out /tmp/commerce-baseline.json
.venv/bin/python -I -B improvement/evaluate.py --candidate WORKTREE --out /tmp/commerce-pair.json
```

For a branch under review, use an independently reviewed copy of this evaluator.
Resolve the candidate in the target repository with `--repo`. For example, from
the trusted checkout, compare the other checkout's committed HEAD.

```sh
.venv/bin/python -I -B improvement/evaluate.py --repo /path/to/checkout --candidate HEAD --out /tmp/commerce-head.json
```

The command remeasures the reference on each comparison. It accepts no supplied
scores, pass flags, test filters or baseline reports. JSON records the resolved
revision or local source fingerprint, the evaluator fingerprint, protected files
digest, test inventory digest, module counts, environment versions, elapsed time,
checks and reasons. Treat missing or incomplete reports as inconclusive.

## Reading the judgment

| Verdict | Exit | Meaning |
| --- | ---: | --- |
| `BASELINE_OK` | 0 | The pinned reference passed all mandatory checks. Open objectives can remain. |
| `IMPROVED` | 0 | A complete registered outcome improved and every mandatory check passed. |
| `NO_MEASURED_GAIN` | 1 | No complete new outcome passed, including ties and partial improvements. |
| `REGRESSION` | 2 | A candidate test or mandatory check failed, or a previously met objective check was lost. |
| `BLOCKED` | 3 | The proposed changes violated a protected boundary. |
| `INCONCLUSIVE` | 4 | The reference, environment, inventory or evidence could not support a judgment. |

Only interpret a completed report for the exact candidate it names. A baseline
run also returns zero. Check the verdict and fingerprint before drawing conclusions.
All reports carry `release_authorized: false`.

## Evidence and boundaries

1. **Reference.** [runner.py](runner.py) reads Git objects directly. The scoped
   snapshot covers application code, workflows, assets, templates, migrations,
   scripts, docs, tests and test configuration. `WORKTREE` includes non-ignored
   local files in scope. Runtime data directories, credentials at the repository
   root, local settings and Git metadata are excluded. The comparison never
   checks out a branch over local work.
2. **Protected architecture.** The preflight compares the files in `CORE` byte
   for byte. It also compares Python syntax trees of named Fusion, EvolveR,
   experience and commerce workflow definitions in shared modules, ignoring
   comments and docstrings. It blocks edits to existing tests, fixtures and
   runner configuration. A candidate copy of the judge must match the trusted one.
   Shared integration behavior is additionally exercised by frozen tests.
3. **Application tests.** The baseline manifest fixes the test inventory (2838
   identities for `v11`); every one must run and pass. The test files are dealt into
   four fixed parts (`PARTS` in `runner.py`) that run at the same time, each in its own
   process and folder. The joined names must give the pinned fingerprint.
   Changing a test identity, skipping a test, reporting inconsistent results or
   changing a measured source file during execution prevents a positive judgment.
   New test modules run separately. They can veto a candidate, never earn points.
4. **Independent checks.** [worker.py](worker.py) runs the application in fresh
   processes with synthetic data, temporary SQLite and a minimal environment.
   [benchmark.py](benchmark.py) holds the labels in the parent. Each probe runs
   twice from fresh state. Observations must agree. Financial labels use integer
   fen or explicit expected figures and exact decimal comparisons.
5. **Scope.** The 32 mandatory checks include the catalogue, ten named workflow
   launch and access contracts with Fusion disabled and enabled, a two-account
   watchlist marker, status codes and 19 financial cases. Thirteen settlement
   cases cover ordering, delayed funds, overpayments, shortfalls and tolerance
   boundaries. Six more cover partial receivables, cash FX, inconsistent trade
   documents, duplicate invoices, rebate caps and registration status. These are
   synthetic software contracts. They establish neither regulatory compliance nor
   live provider quality. The existing suite separately covers experience consent,
   isolation, Fusion fallback, replay and workflow-specific execution.
6. **Positive evidence.** The first registered outcome is market intelligence
   availability. Both states must be distinguishable. A disabled service must
   identify the setting and explain how to enable it. An enabled service with
   no collection yet must report that state without the disabled setup hint.
   Passing only one side, adding tests or running faster earns no gain.

## Extending the benchmark

Before evaluating another feature, independently define the operator outcome,
failure cases and expected observations. Add the inputs and labels in
`benchmark.py`, the observation adapter in `worker.py`, and both positive and
negative controls in `test_evaluator.py`. Add hard invariants to `reference()`
and group new outcome checks in `TARGETS`. Require owner review of these changes.
Keep the judge fixed while evaluating a candidate. An improvement outside the
registered outcomes may legitimately produce `NO_MEASURED_GAIN`.

The reference stays fixed until a reviewed baseline change. Before a new
development cycle, promote an accepted revision explicitly and review the test
inventory, protected paths, baseline evidence and controls together. Otherwise
the same earlier gain could be attributed to a later change.

## Approved baselines

The reference commit, test-inventory fingerprint and test count live in
[baselines/approved.json](baselines/approved.json) and are validated when the
evaluator loads. [The baseline guide](baselines/README.md) describes the
promotion process: a new version records the reviewed commit, inventory and
approval, and the previous manifest is archived. Editing the active manifest
changes what every later candidate is measured against and is not a way to
make a verdict pass.

## Budget-approved live evaluations

The offline evaluator uses scripted model replies and cannot establish live
model quality. Live comparison is opt-in only: [live_eval.py](live_eval.py)
wraps the existing settlement pilot's live mode, requires a named approver and
an explicit positive yuan budget, and stops further model calls when the next
call would exceed that ceiling (one call can overshoot by its own cost).

```sh
FUSION_WORKFLOW_MODELS=... .venv/bin/python -I -B improvement/live_eval.py \
  --fixture tests/fixtures/settlement_pilot.json --out /tmp/live-eval \
  --approve-budget-yuan 5 --approved-by "Bruce Tang"
```

The wrapper writes `budget.json` with the approved ceiling and recorded spend.
No live evaluation runs in CI, and no budget is granted by this repository.

## Recursive improvement framework

Stage 3 adds a bounded autonomy loop under [autonomy/](autonomy/): a project
constitution and policy, read-only engineering audit, untrusted online-research
collector, deterministic opportunity scoring, append-only project knowledge,
isolated-worktree cycles, draft-PR payloads, budgets, an emergency stop and
weekly reports. Recurring autonomous implementation remains disabled by
policy; see [ARCHITECTURE.md](autonomy/ARCHITECTURE.md) for the runtime split
between Codex automations, GitHub Actions and isolated self-hosted runners and
for the 20-shadow-development-cycle gate. The `autonomy-shadow` GitHub Actions
workflow is manual-only and additionally requires an explicitly provisioned
self-hosted runner for shadow validation.

## Limits

This local runner is for reviewed code. Separate processes and a Python socket
guard reduce accidental interference. They share the host user's permissions.
Do not execute untrusted pull requests here. Before unattended use, provision an
isolated runner with no secrets, denied outbound traffic, a read-only trusted
evaluator, external evidence storage and independently held evaluation cases.
The included cases are public and deterministic. A passing run cannot establish
that an arbitrary architecture bypass is impossible. Timing is diagnostic only.
