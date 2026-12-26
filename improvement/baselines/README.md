# Approved baselines

`approved.json` is the single active reference used by the independent
evaluator and the Company Lab. The evaluator no longer hard-codes the commit or
the regression-test inventory: it loads and validates this manifest at import
time.

## Version 8 (active)

| Field | Value |
| --- | --- |
| Version | `v8` |
| Commit | `a66e37f6e066dbb43cbb1cf33f4cdb8fc7d81f1f` |
| Regression tests | 2311 |
| Approval | Bruce Tang, 2026-12-27 |

Version 8 promotes everything merged since v7: readers checked against real export
headers (PR #28), own model keys (#29), 商品素材 (#30, #31) and 聊天, which is now the
front page (#32 to #35). The pinned inventory adds 527 tests in 9 new modules. Two
existing tests required the old menu and 今日 as the first page; they now require the
chat: `test_the_page_is_its_own_section`, and `test_signing_in_opens_the_today_page`,
renamed to `test_signing_in_opens_the_chat`. A third,
`test_an_unchanged_receivables_list_saved_on_a_later_day_shows_what_fell_due`, failed
from 00:00 to 01:00 Shanghai time in v5 to v7 and is corrected. No test was removed or
skipped, and there is no new migration. The protected architecture is unchanged.

That test still needs its files to be two minutes old on the same day, so do not start
a measurement just before 00:00 Shanghai time (16:00 UTC).

## Version 7 (archived)

`archive/v7.json` records 发现新品 steps 2 to 6 (PRs #22 to #26). Its source commit is
`b9a27a05494dfa227605771c6bded99664d7904b` (1784 tests).

## Version 6 (archived)

`archive/v6.json` records 获客 steps 2 to 6 (PRs #15 to #19) and 发现新品 step 1
with migration `0025_discover` (#20). Its source commit is
`04d470710ad06f1c766593ace726e528799ddb0e` (1417 tests).

## Version 5 (archived)

`archive/v5.json` records the lasting items, the 今日 page and the 晨报, file
pickup, 退税 deadlines, and 获客 step 1 with migration `0024_acquisition` (PRs #5
and #8 to #13). It was the first reference with the 今日 page: it passes the daily
operator months of the Company Lab that v4 failed, so a later change has to hold
that score and earns no gain for having the page. Its source commit is
`60c6bfe8481c8aaa25ab9f33577c35b662bc5d1a` (886 tests).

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
