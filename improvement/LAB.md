# Company Lab

Run the lab from the project root with the development dependencies installed.
The commands below use the project virtual environment.

```sh
.venv/bin/python -I -B improvement/lab.py serve
```

Open [the local monitor](http://127.0.0.1:8765). Stop the foreground process
with Ctrl+C. The server binds to loopback only. Choose **New run**, select
the suite and existing application configuration, choose a seed and start.
A full run uses five company profiles in rotation. Choosing a single profile
sends all cases to that company. A seed reproduces the simulated inputs.
Different seeds vary the amounts, identifiers and profile assignment.

## Reading a run

- **Overview** shows candidate outcomes. Each cell is a matched scenario.
  Open one to inspect expected values, baseline and candidate observations,
  original input records, execution outcome and workflow steps.
- **Scenarios** filters by company, workflow, state or text.
- **Comparison** compares the pinned revision with the measured working copy.
  A service readiness improvement can coexist with unresolved failures.
- **Companies** shows synthetic day 90 closing balances. Select a company for
  its daily bank balance chart and posting journal. The chart is in CNY.
- **Run history** shows the most recent 100 local runs.
- **Integrity** shows the source, evaluator and dataset fingerprints. The
  hash chain detects accidental changes and incomplete writes. It is local,
  unsigned evidence. It provides no protection against a malicious host.
- **Metrics** (run summary): every completed run reports, per workflow and for
  both sides, the pass rate with a 95% Wilson lower bound, latency
  p50/p95, model calls, input/output token counts and recorded model cost.
  It also reports the review items an operator would need to handle and the
  accuracy of the service-readiness probes (market-intelligence on/off state).
  Offline model costs are deterministic token proxies, not real provider spend.
- **Evidence** downloads the paired observations and the input records
  as JSON. The original regenerated binary PDF and spreadsheet files stay
  inside the disposable workers. The observations record the specific
  deliverable checks, not a copy of every generated artifact.

**Pause**, **Resume** and **Cancel** take effect at case boundaries.
The monitor checks the execution log on each refresh. A lost connection
hides the results until they can be reconciled. Restarting after a crash
marks an unfinished run interrupted. **Replay** creates a new run and
requires the original plan, source, environment and evaluator fingerprints.
Changes require a fresh comparison. No live jobs are resumed implicitly.

## Batch execution and tests

Use another database for CLI runs while the server is active.

```sh
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-trial.sqlite run --scope smoke
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-trial.sqlite run --scope full --seed 42 --mode fusion
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-trial.sqlite run --scope full --seed 42 --mode standard
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-trial.sqlite export RUN_ID
.venv/bin/python -I -B improvement/test_evaluator.py -v
.venv/bin/python -I -B improvement/test_lab.py -v
.venv/bin/python -I -B improvement/test_dashboard.py -v
```

The browser test additionally requires Playwright and Chrome. It runs a fresh
paired comparison, uses a temporary database and serves browser requests
through Flask's local test client. The lab uses a POSIX file lock. One process
owns a history database at a time. The default data directory is
`improvement/.local/` and is excluded from Git. No workers run on a schedule.

## Private datasets, replicates and confidence

`lab.py pack` writes a sealed JSON dataset containing private expected answers.
Keep it outside the candidate checkout (or under an ignored directory); workers
only receive case inputs, never the expected labels. A missing, unreadable or
tampered pack fails closed.

```sh
.venv/bin/python -I -B improvement/lab.py pack --out /tmp/private-full.json --scope full --seed <private>
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-private.sqlite run --dataset /tmp/private-full.json --min-confidence 0.9
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-replicated.sqlite run --scope full --seed 42 --replicates 2 --min-confidence 0.9
```

`--replicates` independently regenerates the suite with distinct seeds and
company codes, giving each case a unique replica suffix. `--min-confidence`
requires the 95% Wilson lower bound of a gained workflow's pass rate
to meet the threshold; critical failures still override. Both options are
additive to the existing full/smoke suite.

The run's default quality gates are mandatory: a gained workflow needs the
Wilson gate (default 0.90), and the candidate must not exceed the baseline's
per-workflow p95 latency by more than 5x with a 1,000 ms absolute increase,
or double its model calls or total tokens. These thresholds are conservative
and can be tightened per run with the CLI flags; set a ratio to 0 to disable
that individual check. Latency gates apply only once a workflow has at least
three measured cases and are still noisy by nature; substantive performance
claims need repeated runs.

CLI exit codes follow [the reference evaluator](README.md). A completed
simulation can return a nonzero result. Code 1 means no measured gain,
2 means regression, 3 means blocked and 4 means inconclusive. Check the
verdict, evidence and affected workflow before diagnosing a runner problem.

## Coverage

| Workflow | Cases | Ground truth and failure controls |
| --- | ---: | --- |
| Settlement | 24 | Bank receipts, pending funds, fees, refunds, tolerance, residuals and PDF fee |
| Accounts receivable | 17 | Payment identity, balances, dates, unapplied funds and delivery status |
| Cash | 17 | Opening cash, FX, shortfalls, outflow and linked rebate |
| Market intelligence | 16 | Watchlist, dated articles, duplicate sources and readiness |
| Data import | 16 | Uploaded rows, persisted values, owner, period and failure state |
| Business report | 15 | Parsed metric, quoted value, source, PDF and model fallback |
| Trade matching | 13 | Missing flows, totals, identity, quantity and upstream orders |
| Invoice audit | 13 | Deduplication, validity, tax amounts, exceptions and rate figures |
| Export rebate | 13 | Configured estimates, caps, settlement evidence and upstream invoices |
| VAT exemption | 12 | Registration, cost documents, eligibility and configured estimates |
| Daily operator month | 18 | Thirty days of uploads: repeats, misses, closures, amounts and the first five |

The 174 cases include 51 standard, 78 exception and 45 recovery cases.
Smoke runs cover one standard case per workflow. The pilot covers settlement.
Individual workflow scopes use self-contained fixtures. In the full run a
day 60 chain shares one company and reporting period across settlement,
invoice, trade matching, rebate and cash. Other cases are controlled
variations of company records. The journal remains independent of application
outputs. The other hypothetical product integrations from the planning
discussion are outside this benchmark.

The fixture generator records dated transactions in integer fen. It validates
double-entry postings, document totals, order references and chronology before
execution. The malformed future-dated article is a deliberate input. Each
application receives generated CSV/XLSX documents, a prepared watchlist
and/or settings. The private expected answers stay in the parent judge.
Workers use separate temporary SQLite databases, synthetic accounts, no
provider secrets, disabled learning and a Python network guard. A simulated
transport exercises the existing workflow configuration. The original pinned
regression suite separately exercises private learning with synthetic consent.

## The daily operator month

One `operator` case is a whole month for one seller. Every day (or week) the
seller exports the previous 30 days of 对账 and 三流合一 data and the full list
of unpaid 应收 invoices. The worker writes those files, runs them through the
real engines and the lasting-item ingest, makes the seller's clicks through the
real routes, and records what `/api/today` shows at the end of each day.
[month.py](simulator/month.py) plants the problems. It knows when each one
starts, changes and is fixed, so its answer key never looks at application
output, and a second calculation over the emitted files must agree with it.

```sh
.venv/bin/python -I -B improvement/lab.py --db /tmp/lab-month.sqlite run --scope operator
```

| Check | Fails when |
| --- | --- |
| `duplicates` | One problem is listed more than once |
| `missed` | A real problem was never listed |
| `wrong_closures` | A problem disappears while it is still unsolved |
| `left_open` | A problem is still listed after a file proved it fixed |
| `false_alarms` | Something is listed that is not a problem |
| `wrong_amounts` | An amount differs from the newest file |
| `top_five` | The five to act on first, or their order, are wrong |
| `history` | An item's history counts more or fewer exports than showed it |

Closures the seller is asked to confirm are accepted until the confirming click.
Where files cannot settle a question (papers that may still be on their way, a
problem on the first day of the range, the day of a cut-off file), either
answer is accepted.

A revision without the morning page is scored on its old worklists, where each
upload adds its rows again. Baseline `v4` therefore failed every case, and a
candidate that passed all 18 was a measurable gain (the 0.90 confidence gate
needs 35 passes, so with `--replicates 2`). Baselines from `v5` on have the page
and pass all 18, so the expected result is now a tie, and a new failure is a
regression.

**Findings (December 22, 2026).** The first runs passed 16 of 18 and found two
defects. Both are fixed, and all 18 pass:

- `file_edges`: platforms and banks cut each file by its own dates, so the first
  days of an export hold receipts and payouts for orders placed before it. 三流合一
  listed those as missing papers and 对账 as an unexplained gap. In a month with
  two planted problems, 31 of the 35 listed items were not problems.
- `late_file`: an older file uploaded after newer ones listed a problem that the
  newer files already showed was fixed.

The papers in these months arrive after fixed delays, and the answer key accepts an
order whose papers are still on their way whether it is listed or not. So the months
did not show a third problem: every such order was listed at once. With 10 orders a
day and payments after 1–14 days, that was about 75 open items in a month with nothing
wrong. This is fixed too, and so is the same problem with payments in 退税, which has
no operator months. [test_file_edges.py](../tests/test_file_edges.py) covers both, with
delays that vary.

## Interpreting results

A missing, unreadable or mismatched record cannot earn an improvement.
A new failed check or lost objective produces a regression. A shared unresolved
failure prevents a positive verdict. A candidate must meet every applicable
check for the improved workflow. Scores apply only to the selected scope.
A smoke pass cannot certify the full matrix.

Run the [independent regression benchmark](README.md) alongside this suite.
Neither result authorizes a release. These tests cover offline behavior with
scripted model replies. They cannot establish live model reasoning quality,
real provider cost, legal eligibility or production readiness. Cases and labels
are available in this repository. The local workers share operating system
permissions with the controller. Use reviewed source only. Before accepting
untrusted candidate code, provision separate restricted runners and a
privately held evaluation set outside the development environment.
