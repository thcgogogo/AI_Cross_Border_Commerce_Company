# Settlement pilot

The reconciliation engine supplies all totals and the worklist. The council selects up to three facts and proposes a review order and evidence checks for up to eight exceptions of greatest absolute value. Each exception must retain its source identifiers, exact amount, currency (null if unavailable), status and cause. An L1 reference identifies a normalized order record. With an Amazon adapter this may represent several export lines. An L3 reference identifies the period residual, which cannot be attributed to an individual order. The remaining exceptions are available in the regular worklist.

The settlement result API returns `review.outcome` and `review.verification` separately. A passed review with a single responding member is labeled single-model in the report. A judge failure, unusable output or insufficient evidence keeps the engine report. For records created before this feature `review` is null. The ordinary single-writer path uses its existing number audit with an explicit unchecked outcome when the auditor is unavailable.

## Compare reports before enabling the workflow

From the project root, prepare a blind evaluation using the supplied synthetic case:

```sh
.venv/bin/python scripts/evaluate_settlement_fusion.py prepare tests/fixtures/settlement_pilot.json /tmp/settlement-trial
```

This offline simulation exercises the report format and grading process. It uses temporary SQLite, makes zero provider calls, cannot issue a release pass and sends no deliveries. Use a fresh output directory for each comparison. For a release comparison, construct a fixture with the same JSON structure using sanitized representative exports. An independent reviewer must label the five expected totals and the complete ordered exception list before generating reports. Include disputed equal amounts on different orders, missing inputs, unknown causes and multiple periods.

For measured baseline and council outputs, export the provider keys for both the configured legacy writer/auditor and council, set `FUSION_WORKFLOW_MODELS` to the intended roster, and pass `--live` to `prepare`. This sends fixture evidence to configured providers and incurs model costs. The comparison looks at the reporting stage on identical engine results. Full workflow timing, saturation and cross-workflow release gates require separate evaluation.

Give only `review.json` to a reviewer. Its A/B assignments are randomized per case. The reviewer reads the original records and both reports, puts `"A"`, `"B"` or `"tie"` in each `preference` field, and records the counts of unsupported claims, for example `"unsupported_claims": {"A": 0, "B": 1}`. Leave the records and report text intact. Keep `key.json` with the evaluator until scoring.

```sh
.venv/bin/python scripts/evaluate_settlement_fusion.py score /tmp/settlement-trial/review.json /tmp/settlement-trial/key.json --min-quality 0.6 --max-p95-seconds 60 --max-mean-yuan 1.0
```

Choose thresholds before review. The example numbers above illustrate CLI arguments. A tie earns half a point. A live pass requires the chosen quality, cost and latency thresholds on these cases, zero unsupported council claims, complete fused and validated reviews, usable legacy outputs for comparison, and exact agreement with the independent fixture labels. The output reports both arms' observed p95 latency and mean model cost at catalog prices. One fixture can check the harness, but establishing quality requires a representative sample and human review.
