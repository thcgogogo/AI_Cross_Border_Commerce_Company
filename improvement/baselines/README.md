# Approved baselines

`approved.json` is the single active reference used by the independent
evaluator and the Company Lab. The evaluator no longer hard-codes the commit or
the regression-test inventory: it loads and validates this manifest at import
time.

## Version 5 (active)

| Field | Value |
| --- | --- |
| Version | `v5` |
| Commit | `60c6bfe8481c8aaa25ab9f33577c35b662bc5d1a` |
| Regression tests | 886 |
| Approval | Bruce Tang, 2026-12-23 |

Version 5 promotes everything merged since v4: the lasting items, the 今日 page
and the 晨报, with their fixes (PRs #5, #8, #9 and #12), file pickup (#10), 退税
deadlines (#11), and 获客 step 1 with migration `0024_acquisition` (#13). The
pinned inventory adds 313 tests in 8 new modules. The only edit to an existing
test moves the migration-head pin in `tests/test_migration_0020.py` from 0023 to
0024; no test was removed or skipped. The protected architecture is unchanged.

The reference now has the 今日 page, so it passes the daily operator months of
the Company Lab that v4 failed. A change there has to hold that score; it no
longer earns a gain for having the page.

## Version 4 (archived)

`archive/v4.json` records daily operator step 1 (PR #2): every finance engine
dates each exception and records what its input files cover, with migration
`0023_operator_items`. Its source commit is
`778c61ac13acc065ce31a8139541a509cfb2d913` (573 tests).

## Version 3 (archived)

`archive/v3.json` records the Stage 2 promotion: sealed datasets, replicated
runs, mandatory confidence and performance/cost gates, workload and monitoring
metrics, worker write isolation, and the budget-approved live-evaluation
wrapper. Its source commit is `8e95d552d462eee6a4027e7b8e3d83d3832a2685`
(551 tests).

## Version 2 (archived)

`archive/v2.json` records the Stage 1 promotion. It added the 21 regression
tests and the stabilization fixes to the original 530-test reference. Its
source commit is `67e46239ff5f168bd57f66f5c7613816fcf39b9d`.

## Version 1 (archived)

`archive/v1.json` records the original pinned reference
(`f3c71e3a72b3128529578b7400ef7c6cabebe5b3`, 530 tests). It is kept for the
historical calibration record; it is no longer the active reference.

## Promoting a new baseline

A baseline promotion is an architectural decision, not an ordinary fix. It
requires review and Bruce's explicit approval before it becomes active.

1. Confirm all existing controls pass on the proposed commit and that the
   protected architecture (`runner.CORE` and named handlers) is unchanged.
2. Record the new revision, the full regression-test inventory hash and its
   count. Never update the count by dropping or skipping tests.
3. Review `benchmark.py`, the test inventory, protected paths, the positive and
   negative controls and the calibration record together.
4. Archive the previous manifest under `baselines/archive/<version>.json`, then
   replace `approved.json` with the new version. Set `approved_by` to the
   reviewer, not to an automation.
5. Remeasure the reference and confirm `BASELINE_OK` before comparing new work.

Never edit `approved.json` to make a candidate verdict pass. Changing the
reference changes what every later improvement is measured against.

## Required fields

`schema` (must be `1`), `version`, `commit` (full 40-character hash),
`test_inventory_sha256` (64 hex characters), `regression_test_count` (positive
integer), `approved` (`true`), `approved_by`, `approved_at` and
`approval_note`. The loader rejects an incomplete, malformed or unapproved
manifest.
