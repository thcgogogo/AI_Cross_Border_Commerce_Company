# Fusion commerce workflows

Sign in, open Fusion and choose **运行电商工作流**. The command `/workflow` lists
tasks and `/workflow settlement` opens reconciliation. Check the required inputs,
submit the form and follow the result link. The same endpoints serve the dedicated
pages. A command by itself opens a form. It does not start a run or call a model.

## Rollout and rollback

Apply migrations through `0022` with `alembic upgrade head` on an Alembic-managed
installation before starting the app and scheduler. The local SQLite startup path
creates the new tables. Both workers must use the same database, state volumes,
encryption keys and provider settings.

The default workflow allowlist is empty. To pilot settlement, set the following
values in the environment of both processes and restart them. The example requires
the corresponding DeepSeek and DashScope keys.

```dotenv
FUSION_WORKFLOWS=settlement
FUSION_WORKFLOW_MODELS=deepseek-v4-flash,qwen3.7-plus
EVOLVER_ENABLED=0
```

The roster controls which providers receive workflow evidence. Each selected
member and the judge see the relevant documents and context. With an empty
roster setting, the server selects one available text model per provider up to
`FUSION_MODEL_CAP`. The domestic preset filters the roster. Local mode selects
the local model alone. Workflow models take precedence over individual role
pickers. `FUSER_MODEL` selects the judge if that model is on the roster. The
first available roster member is the fallback. Chat and chat Agent mode use
the chat model picker.

1. Run the [blinded settlement comparison](settlement-pilot.md) on sanitized,
   independently labeled examples. Choose quality, latency and cost limits
   before the comparison. The offline fixture exercises the harness only.
2. Add workflow IDs to `FUSION_WORKFLOWS` in small groups. For example,
   `settlement,ar,cash` enables three workflows. Verify each with representative
   inputs and outages. Compare report quality, provider usage, latency, fallback
   frequency and final records against the previous path. Require zero foreign
   account data, duplicate effects or changes to engine figures. Check scheduled
   runs and handoffs separately. Keep learning off during comparisons.
3. Use `FUSION_WORKFLOWS=all` to enable all listed paths after review. To roll
   back, remove a workflow ID or set an empty value, then restart both services.
   Existing records and receipts can be read with either setting. Let active
   runs finish before restarting workers.

## Workflow contracts

| ID | Inputs and result | Council responsibility |
| --- | --- | --- |
| `settlement` | Platform statement, bank file, optional ledger → reconciliation and exception list | Rank and review engine cases with exact source, amount, currency and cause checks. |
| `ar` | Invoices, receipts, optional customers → aging and payment reminder drafts | Write from anchored facts, audit amounts and propose draft wording. A person initiates sending. |
| `cash` | Saved balances, assumptions, settlement and rebate results → cash runway | Explain the computed projection with anchored figures and audit the report. |
| `market_intel` | Dated public search pool and the account watchlist → daily digest | Write narrative against the filtered source index. Collection and date filtering run in code. |
| `threeflow`, `rebate`, `invoice`, `vatexempt` | Role-specific uploads → transaction, rebate, invoice or exemption checks | Prioritize up to three of the first 100 exception rows. Python renders the original issues. A clean run needs no model call. |
| `report` | Goal and optional documents → report, sources and generated files | Plan, delegate to specialist roles, extract metrics, write, synthesize and audit. Includes scheduled reports, onboarding and chat handoffs. |
| `import` | Historical spreadsheets → company metrics | Validate structured extractions against values in the source text. File failures remain visible. |
| `fusion_agent` | Chat prompt and attachments → downloadable files | Select one schema-checked tool decision per round. This switch controls the chat Agent toggle. |

`GET /api/workflows` returns the ten launchable tasks, their form fields,
endpoints and availability. Product scoring, listing and pricing, live order
capture and invoice issuance are roadmap entries. Invoice auditing is available.

## Interpreting a run

The server pins a workflow version, model roster and judge for each run.
Job snapshots contain the step name, an input digest, elapsed time, provider
outcomes and reported token counts. Status responses omit the token counts.
Historical imports expose per-step outcomes in the import progress response.

* `fused` means at least two candidates and the judge produced acceptable output.
* `single_model` means one usable candidate survived.
* `judge_failed` and `unavailable` trigger a workflow fallback or a visible
  failure. Chat can display an explicitly unfused answer.
* Verification is independent. `not_checked` indicates a missing check.
  `failed` means a check rejected evidence or flagged numbers. A passed numeric
  audit alone cannot establish the correctness of every claim in free text.

Defaults are four active calls per provider sharing the same `DATA_DIR`,
120 seconds per council step, 48 steps and a 900-second window for model work
per business run. Tune `FUSION_PROVIDER_CONCURRENCY`, `FUSION_STEP_TIMEOUT_SECONDS`,
`FUSION_MAX_STEPS_PER_RUN` and `FUSION_RUN_TIMEOUT_SECONDS`. The limits bound
fan-out and waiting time. Provider billing depends on token use. A late response
may incur charges even when usage is unconfirmed. Chat Agent mode is separately
bounded to eight rounds and uses the same per-step limit.

File writes and report deliveries claim durable receipts before execution.
Replaying a claimed operation reuses the recorded result or reports an uncertain
outcome. API clients should reuse the same `request_id` when retrying a chat
Agent turn. Check the destination and delivery history before repeating an
uncertain delivery. For payment reminders, the owner can reconcile an unknown
send in the AR view. A confirmed non-delivery permits a new manual send.

## Private experience

After establishing the workflow baseline, set `EVOLVER_ENABLED=1`. Each account
also opts in under **企业大脑 → 经验学习**. Run a Fusion workflow, add a written
report correction, and select the feedback and recorded step in the same tab.
The following command processes one pending correction for company 7 using
the original step's model. Replace 7 with the intended company's ID.

```sh
.venv/bin/python scripts/distill_experience.py --company-id 7 --limit 1
```

The batch worker accepts a limit of one to five and uses provider inference.
It sends the selected correction, vote, workflow and step plus up to eight
existing principles for deduplication. It stores the distilled strategy and
condition/relation/action triples. Retrieval selects up to three relevant
principles for the same company, workflow and step. Only explicit ratings
of applied strategies change their usefulness scores. The implementation
adapts retrieval with fixed model weights.

Turning off account consent cancels queued work and discards results still in
flight. Setting `EVOLVER_ENABLED=0` freezes inference and retrieval installation-wide.
Users can disable or erase principles and clear all experience records. The
separate feedback, accounting records, chat transcripts and run history retain
their existing lifecycles.
