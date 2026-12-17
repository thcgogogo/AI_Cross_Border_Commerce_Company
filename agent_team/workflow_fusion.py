"""Run-scoped adapter from commerce agents to the shared Fusion council."""

import hashlib
import json
import os
import time

from . import config, experience
from .llm import LLMError
from .providers import ModelRouter

WORKFLOW_VERSION = 1
WORKFLOWS = frozenset({
    "report", "settlement", "ar", "cash", "market_intel", "import",
    "threeflow", "rebate", "invoice", "vatexempt", "fusion_agent",
})


def workflow_enabled(workflow):
    selected = {key.strip() for key in os.getenv("FUSION_WORKFLOWS", "").split(",")}
    return workflow in WORKFLOWS and (workflow in selected or "all" in selected)


def step_options(router, step, validate=None):
    """Keep the existing single-provider and explicitly injected router interfaces."""
    if not getattr(router, "fusion_enabled", False):
        return {}
    return {"step": step, "validate": validate}


def workflow_router(workflow, company_id, run_id, *, cost_listener=None,
                    memory=None, legacy_factory=ModelRouter):
    if workflow not in WORKFLOWS:
        raise ValueError("Unknown commerce workflow")
    if not workflow_enabled(workflow):
        return legacy_factory(cost_listener=cost_listener)
    # All customer-facing callers open the owned Run before model work begins.
    from . import metrics_store
    run = metrics_store.get_run(run_id) if run_id and company_id else None
    if not run or run["company_id"] != company_id:
        raise LLMError("Fusion workflow requires an owned run")
    if memory is not None:
        snap = memory.snapshot()
        if snap.get("run_id") not in (None, run_id) or snap.get("company_id") not in (None, company_id):
            raise LLMError("Workflow memory belongs to a different run")
        if snap.get("owner_account_id"):
            from .customers import CustomerStore
            account = CustomerStore().get_by_id(snap["owner_account_id"])
            if not account or account["email"] != metrics_store.get_company_account_email(company_id):
                raise LLMError("Workflow memory belongs to a different account")
    return FusionWorkflowRouter(workflow, company_id, run_id, memory, cost_listener)


class FusionWorkflowRouter:
    """The caller owns input loading, workflow effects, and the per-run cost tally."""
    fusion_enabled = True
    last_stop_reason = None

    def __init__(self, workflow, company_id, run_id, memory, cost_listener):
        from . import fusion_runtime
        self.workflow = workflow
        self.company_id = company_id
        self.run_id = run_id
        self.memory = memory
        self.cost_listener = cost_listener
        self.last_fusion = None
        # Freeze membership and the reconciliation model for this run.
        self.models = tuple(fusion_runtime.workflow_models())
        preferred_judge = config.fuser_fallback_model()
        self.fuser = preferred_judge if preferred_judge in self.models else next(iter(self.models), None)
        self.step_timeout = fusion_runtime.bounded_setting("FUSION_STEP_TIMEOUT_SECONDS", 120, 1, 900)
        self.max_steps = int(fusion_runtime.bounded_setting("FUSION_MAX_STEPS_PER_RUN", 48, 1, 500))
        self.deadline = time.monotonic() + fusion_runtime.bounded_setting(
            "FUSION_RUN_TIMEOUT_SECONDS", 900, 1, 7200)
        self.exhausted = False
        self.trace = []
        if self.memory is not None:
            self.memory.start_fusion_workflow(workflow, WORKFLOW_VERSION, self.models)

    def _decide(self, messages, model, max_tokens, web_search, step, validate=None):
        from . import fusion_runtime
        started = time.monotonic()
        if len(self.trace) >= self.max_steps or started >= self.deadline:
            self.last_fusion = fusion_runtime.CouncilResult("unavailable", [], note="Run limit reached")
            if not self.exhausted and self.memory is not None:
                self.memory.record_fusion_step({"step": step, "outcome": "unavailable",
                                                "reason": "run_limit"})
                self.memory.log("ceo", "已达到本次任务的模型调用上限。", type="warning")
            self.exhausted = True
            raise LLMError("Fusion run limit reached")
        try:
            messages, principle_ids = experience.with_principles(
                self.company_id, self.run_id, self.workflow, step, messages)
        except Exception:
            principle_ids = []
            if self.memory is not None:
                self.memory.log("ceo", "经验检索暂不可用，继续使用本次资料。", type="info")
        evidence_hash = hashlib.sha256(json.dumps(
            messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        models = list(self.models)
        if web_search and (config.get_agent(step) or {}).get("requires_web_search"):
            models = [member for member in models if config.model_supports_web_search(member)]
        council = fusion_runtime.run_council(
            messages, models=models, preferred_model=model,
            fuser=self.fuser if self.fuser in models else next(iter(models), None),
            deadline_seconds=min(self.step_timeout, max(0, self.deadline - time.monotonic())),
            max_tokens=max_tokens, web_search=web_search, validate=validate)
        self.last_fusion = council
        for usage in council.usage:
            if self.cost_listener:
                self.cost_listener(usage["model"], usage["input_tokens"], usage["output_tokens"])
        def call_status(row):
            return "ok" if row["ok"] else row.get("error_code", "provider_error")

        calls = council.answers + ([council.judge] if council.judge else [])
        event = {"step": step, "outcome": council.outcome, "model": council.model,
                 "evidence_sha256": evidence_hash,
                 "elapsed_ms": round(1000 * (time.monotonic() - started)),
                 "members": [{"model": row["model"], "status": call_status(row)}
                             for row in council.answers],
                 "judge_status": call_status(council.judge) if council.judge else None,
                 "usage_complete": all("input_tokens" in row and not row.get("usage_unconfirmed")
                                       for row in calls),
                 "usage": council.usage}
        self.trace.append(event)
        if self.memory is not None:
            self.memory.record_fusion_step(event)
        if council.outcome not in ("fused", "single_model") or not council.text:
            raise LLMError("Fusion %s: %s" % (step, council.outcome))
        try:
            experience.record_use(self.company_id, self.run_id, self.workflow, step,
                                  principle_ids, model=council.model)
        except Exception:
            if self.memory is not None:
                self.memory.log("ceo", "经验使用记录暂不可用。", type="info")
        return council.text

    def complete(self, system_prompt, user_content, model=config.OPUS, effort="high",
                 max_tokens=8000, max_retries=3, web_search=False, step="writer",
                 validate=None):
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}]
        return self._decide(messages, model, max_tokens, web_search, step, validate)

    def complete_with_tools(self, system_prompt, user_content, tool_specs, tool_executor,
                            model=config.OPUS, effort="high", max_tokens=12000,
                            max_retries=3, max_iterations=12, web_search=False,
                            step="tools", validate=None):
        from .fusion_tools import run_council_tools
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}]

        def decide(turns, validate):
            return self._decide(turns, model, max_tokens, web_search, step, validate)

        return run_council_tools(decide=decide, messages=messages,
                                 tool_specs=tool_specs, executor=tool_executor,
                                 scope=(self.company_id, self.run_id, self.workflow, step),
                                 max_iterations=max_iterations)
