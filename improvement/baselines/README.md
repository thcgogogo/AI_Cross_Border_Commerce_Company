# Approved baselines

`approved.json` is the single active reference used by the independent
evaluator and the Company Lab. The evaluator no longer hard-codes the commit or
the regression-test inventory: it loads and validates this manifest at import
time.

## Version 13 (active)

| Field | Value |
| --- | --- |
| Version | `v13` |
| Commit | `6cca933998b10b781d837ed3f6f540776e9fbc35` |
| Regression tests | 3341 |
| Approval | Bruce Tang, 2026-12-30 |

Version 13 promotes the steps that made the app ready for other sellers, and the new design of
every page (#61): payment reminders from the seller's own mailbox (#55, #56), problems and
messages that reach the owner (#57), the faults found in the rehearsal (#58), a seller's first
day (#59), and limits for one account with terms of use (#60). There is no new migration.

Two protected test files changed, both because the design did. **43 of the 3000 test names of
v12 are gone**, and 23 took their place:

- `tests/test_new_look.py` described the old look and is rewritten. 42 colour pairs of the old
  look are gone. The new look has fewer colours and grounds, so the same check now covers 16
  pairs. Six checks are new: the font files, the Chinese characters they hold, the menu, two for
  the place of the planet, and the credit for the map. The other tests keep their names and read
  the new files.
- `test_the_tab_is_there_without_any_product` in `tests/test_discover.py` is now
  `test_the_page_is_there_without_any_product`, because 发现新品 is a page in the menu.

The other 361 new tests are in 20 new modules. No test is skipped. The protected application
code is unchanged. The commit is the last one of #61 and part of `main`.

`tests/test_account_data.py` has one test for each table. So a new table changes the inventory
by itself, and the change that adds it cannot be measured against this version.

Do not measure across 00:00 Shanghai time (16:00 UTC): some tests read the date once, and
one needs its files to be two minutes old on the same day.

In one process the suite took about 14 min 45 s on 2026-12-28, and `runner.child` stops a
process at 15 minutes. So the evaluator deals the test files into four fixed parts (`PARTS` in
`runner.py`) and runs them at the same time. The slowest part took 4 min 50 s that day, and
5 min 42 s with the 3000 tests of v12 on 2026-12-29 (about 8 min 30 s while another
comparison ran on the same computer). The whole measurement of v13 took 7 min 32 s on
2026-12-30, so its slowest part took less than that. A part that is stopped or lost gives
`INCONCLUSIVE`, never a result from the other three. When the slowest part comes near 10
minutes on a quiet computer, change `PARTS` before the next promotion.

## Version 12 (archived)

`archive/v12.json` records password links, invitations and notices by email (PR #52), the rule
that each seller's own key pays for the AI they use (#53), the evaluator in four parts (#50)
and two tests that no longer fail by chance (#51). Its source commit is
`39f5e05a635d8a94a43d019d4fc13ff88863ef22` (3000 tests).

## Version 11 (archived)

`archive/v11.json` records accounts and passwords with migration `0027_account_access` (PR
#48) and the new look with its fixes (#46, #47). Its source commit is
`aa37a8e479b45168519e88c6c21c712846311aef` (2838 tests).

## Version 10 (archived)

`archive/v10.json` records the usage records (PR #44): the owner page, sales totals by month,
and a seller's copy and deletion of their data, with migration `0026_usage_records`. Its
source commit is `72d64a8d0696ceb89149b21086779a657bea900d` (2703 tests).

## Version 9 (archived)

`archive/v9.json` records the fix for report feedback (PR #37), 商品视频 (#38), the
corrections from the chat trials (#39, #40) and the current Alibaba models (#41, #42). It gave
five tests fixed names that had held the day they ran. Its source commit is
`45aeb28f0a504d6df7a7e79b85a71506e2b0e79b` (2553 tests).

## Version 8 (archived)

`archive/v8.json` records the export readers (PR #28), own model keys (#29), 商品素材
(#30, #31) and 聊天 as the front page (#32 to #35). It can no longer be measured, because
five of its test names hold the date 2026-12-27. Its source commit is
`a66e37f6e066dbb43cbb1cf33f4cdb8fc7d81f1f` (2311 tests).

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
   count. Never update the count by dropping or skipping tests. The hash must
   not depend on the day (`tests/test_fixed_test_names.py`).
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
