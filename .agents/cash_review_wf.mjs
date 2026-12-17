export const meta = {
  name: 'cash-capstone-review',
  description: 'Adversarial multi-agent review of the cash-position capstone (Phases 1-3)',
  phases: [
    { title: 'Review', detail: 'parallel finders, one per dimension' },
    { title: 'Verify', detail: 'adversarially refute each finding' },
  ],
};

const FINDING_ITEM = {
  type: 'object',
  additionalProperties: false,
  properties: {
    title: { type: 'string' },
    severity: { type: 'string', enum: ['critical', 'high', 'medium', 'low'] },
    file: { type: 'string' },
    detail: { type: 'string' },
    suggested_fix: { type: 'string' },
  },
  required: ['title', 'severity', 'file', 'detail', 'suggested_fix'],
};
const FINDINGS = {
  type: 'object',
  additionalProperties: false,
  properties: { findings: { type: 'array', items: FINDING_ITEM } },
  required: ['findings'],
};
const VERDICT = {
  type: 'object',
  additionalProperties: false,
  properties: {
    real: { type: 'boolean' },
    severity: { type: 'string', enum: ['critical', 'high', 'medium', 'low'] },
    reason: { type: 'string' },
    fix: { type: 'string' },
  },
  required: ['real', 'reason'],
};

const CONTEXT = [
  'You are reviewing a NEW additive feature in a Flask multi-agent SaaS at',
  '/Users/brucetang/Company_Agent_Demo: the cash-position + runway capstone, a forward-looking cash view',
  'that CONSUMES the existing cross-border finance hub reconciled outputs. Deterministic-engine +',
  '1-LLM-writer linear workflow, baked in as the lead tab of the hub.',
  '',
  'Files: agent_team/cash_position_engine.py, cash_position_orchestrator.py, cash_templates.py;',
  'agent_team/metrics_store.py (new latest_settlement_summary + cash settings/report CRUD);',
  'agent_team/models.py (RUN_KIND_CASH_POSITION + CashPositionSettings + CashPositionReport);',
  'agent_team/config.py; migrations/versions/0019_cash_position.py; app.py (/api/cash/* + jobs);',
  'frontend/js/views/cash_position.js, cross_border.js; frontend/js/main.js, api.js, views/workflow_hub.js;',
  'tests/test_cash_position.py.',
  '',
  'HARD INVARIANTS:',
  '1. The deterministic engine owns EVERY number; the LLM only explains (never computes/alters a figure).',
  '2. Committed (deterministic) is separated from FORECAST (sales-driven, low-confidence): the sales forecast',
  '   must NEVER affect the committed runway, the crunch, or the affordability solver.',
  '3. Decision-support only: NO auto-action (no auto-PO/settlement/payment), NO financial advice.',
  '4. The capstone consumes the hub READ-ONLY and must NOT modify any of the three existing sections',
  '   (report engine / cross-border engines+orchestrators / market-intel). Allowed edits are ADDITIVE only',
  '   (new run-kind, new tables, new routes, a new hub tab entry + mount branch in cross_border.js, the',
  '   default-tab flip in main.js, a hub-card copy tweak, a feature flag, new read-only metrics_store helpers).',
  '5. Customer surfaces never expose model names, tokens, or per-token money (founder-gating by policy).',
  '6. cash_position is gated to basic+pro and is NOT quota-consuming (not in QUOTA_RUN_KINDS); the synchronous',
  '   /api/cash/solve + /api/cash/scenario create NO Run row and call NO LLM.',
  '7. No fabricated data: timing/FX are editable PROVISIONAL defaults; CCC/inventory deferred (no module).',
  '',
  'You have Read/Grep/Bash (read-only). DO NOT modify any file. Report ONLY real defects, no style nits.',
].join('\n');

const DIMENSIONS = [
  {
    key: 'engine-correctness',
    extra: [
      'DIMENSION: deterministic engine correctness + the committed-vs-forecast invariant.',
      'Read agent_team/cash_position_engine.py fully and cash_templates.py. Verify the week roll',
      '(available = prev + inflows - outflows; locked tracked separately); multi-currency (USD at editable',
      'fx_rate, CNY passthrough, unknown handled); committed in-transit schedule from settlement orders',
      '(date + lag, arrived excluded); reserve release + expected refund scheduling and rebate mode-gating;',
      'crunch on the committed line only; the forecast overlay (weekly_sales band) NOT altering committed',
      'weekly/crunch/min_balance; max_safe_restock closed-form; affordability re-roll; scenario levers',
      '(sales_delta moves only forecast; rebate/po delay move committed); the restock deposit/balance split +',
      'qty*unit_cost + plain back-compat; bridge self-audit; graceful degradation on missing hub data.',
      'Hunt for double-counting, sign/off-by-one in week bucketing, unconverted currency, forecast leaking',
      'into committed, divide-by-zero or crashes on empty inputs.',
    ].join('\n'),
  },
  {
    key: 'hub-readonly-untouched',
    extra: [
      'DIMENSION: read-only hub consumption + three-sections-untouched (invariant 4).',
      'Run: git status ; then git diff --stat ; then inspect diffs of any hub files that appear:',
      'settlement_engine.py, settlement_orchestrator.py, crossborder_orchestrator.py, rebate_engine.py,',
      'invoice_audit_engine.py, threeflow_engine.py, vatexempt_engine.py, ar_*.py, market_intel_*.py, and',
      'frontend recon.js/ar.js/cb_engine.js/market_intel.js. These must NOT be modified. cross_border.js may',
      'only gain a cash tab entry + mount branch; main.js only the default-tab flip; workflow_hub.js only a',
      'copy tweak. Confirm the capstone reads the hub only via latest_settlement_summary /',
      'read_reconciled_received / latest_crossborder_summary, and that latest_settlement_summary is a NEW',
      'additive read over already-persisted summary_json. Flag ANY modification to a hub engine/orchestrator/route.',
    ].join('\n'),
  },
  {
    key: 'routes-gating-safety',
    extra: [
      'DIMENSION: routes, gating, quota, founder-gating, customer-safety, no-auto-action.',
      'Read the /api/cash/* routes + _run_cash_position + _deliver_cash_position + _run_cash_position_cadence in',
      'app.py, and cash_position_orchestrator.py. Verify every mutating/run/solve/scenario route requires login',
      'AND the cash_position feature (basic+pro), free returns 402; RUN_KIND_CASH_POSITION in RUN_KINDS but NOT',
      'QUOTA_RUN_KINDS; the synchronous solve/scenario endpoints create NO Run row and invoke NO LLM; result',
      'payloads expose NO model names/tokens/per-token money and enforce ownership; the LLM writer cannot compute',
      'numbers and the orchestrator takes NO action; the cadence job skips non-feature accounts and honors',
      'weekly/daily; budget cutoff falls back to a deterministic report. Flag any gating bypass, quota leak,',
      'machinery leak, missing ownership check, or action-taking.',
    ].join('\n'),
  },
  {
    key: 'persistence-migration-tests',
    extra: [
      'DIMENSION: persistence, migration, scheduling, test adequacy.',
      'Read agent_team/models.py (the two new tables), migrations/versions/0019_cash_position.py, the',
      'metrics_store cash CRUD, and tests/test_cash_position.py. Verify the migration is idempotent (_has_table',
      'guards), down_revision is 0018_market_intel, indexes + unique constraints match the models, no ALTER TYPE',
      'needed; save_cash_settings is a correct partial upsert; list_active_cash_settings filters active=True;',
      'report upsert keyed (company,run); JSON round-trips; the cadence system job is wired and inert-safe; and the',
      'tests cover the invariants (committed-vs-forecast separation, solver boundary, gating, no-run-row, ownership,',
      'graceful degradation, restock split/back-compat, seam None). Flag missing-coverage of an invariant or any',
      'schema/migration mismatch (e.g. a model column not created by the migration).',
    ].join('\n'),
  },
];

function verifyPrompt(f) {
  return CONTEXT + '\n\nADVERSARIALLY VERIFY this claimed defect. READ THE ACTUAL CODE at ' + f.file +
    ' and related code before judging. Try hard to REFUTE it: set real=false if the code already handles it,' +
    ' if it is a style nit, if it depends on data that cannot occur, or if you are at all uncertain. Only' +
    ' real=true when you can cite the concrete wrong line(s) and the failing case.\n\nCLAIM [' + f.severity +
    '] ' + f.title + '\nWHERE: ' + f.file + '\nDETAIL: ' + f.detail + '\nSUGGESTED FIX: ' + f.suggested_fix;
}

phase('Review');

async function reviewDimension(d) {
  const rev = await agent(CONTEXT + '\n\n' + d.extra,
    { label: 'review:' + d.key, phase: 'Review', schema: FINDINGS });
  const finds = (rev && rev.findings) || [];
  if (!finds.length) return [];
  const verified = await parallel(finds.map(function (f) {
    return async function () {
      const v = await agent(verifyPrompt(f),
        { label: 'verify:' + String(f.title || '').slice(0, 28), phase: 'Verify', schema: VERDICT });
      return { title: f.title, file: f.file, detail: f.detail, suggested_fix: f.suggested_fix,
        severity: f.severity, dimension: d.key, verdict: v };
    };
  }));
  return verified.filter(Boolean);
}

const perDim = await parallel(DIMENSIONS.map(function (d) {
  return function () { return reviewDimension(d); };
}));

const all = perDim.flat().filter(Boolean);
const confirmed = all.filter(function (f) { return f.verdict && f.verdict.real; });
log('reviewed ' + all.length + ' candidate findings; ' + confirmed.length + ' survived verification');

return {
  confirmed_count: confirmed.length,
  candidate_count: all.length,
  confirmed: confirmed.map(function (f) {
    return {
      severity: (f.verdict && f.verdict.severity) || f.severity,
      dimension: f.dimension, title: f.title, file: f.file, detail: f.detail,
      fix: (f.verdict && f.verdict.fix) || f.suggested_fix, reason: f.verdict && f.verdict.reason,
    };
  }),
};
