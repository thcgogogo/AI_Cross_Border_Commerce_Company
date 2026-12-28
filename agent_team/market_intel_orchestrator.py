"""
market_intel_orchestrator.py — the per-customer 跨境市场情报日报 run driver (PHASE B).

A LINEAR sibling of settlement_orchestrator (copies the cost-recording/lifecycle wiring; NOT
an Orchestrator subclass, shares none of the report team's PLAN→DELEGATE machinery). The
EXPENSIVE web search already happened ONCE in market_intel_engine.collect_daily_intel; this
driver only slices the shared pool to ONE customer and words the prose:

  1. PERSONALIZE  market_intel_engine.personalize_for_watchlist filters the recency-gated
                  pool to this watchlist, assigns 【N】 anchors, and builds the masthead +
                  the date-sorted 截止日期 table + the 数据来源 table (all deterministic, NO LLM).
  2. WRITE        The writer or council returns prose for 今日要点/政策/成本/需求/竞争态势 (JSON), which
                  Python drops into a deterministic 8-section skeleton. A complete
                  deterministic fallback is used if the call fails / returns bad JSON.
  3. AUDIT        a deterministic 【N】 anchor-integrity check (Python): any anchor the writer
                  emitted that the engine didn't produce is flagged via build_audit_warning.
  4. FINISH       persist the report + record the run + render the branded PDF (shared tail).

Python owns the clock, the recency filter, the tables, and the anchor set; the LLM only words
prose around dated, anchored items it is handed. Nothing here touches the shared engine modules.
"""
import datetime
import json
import re

from . import (config, market_intel_engine, metrics_store, usage, verification, workflow_chassis)

_ANCHOR_NUM_RE = re.compile(r"【\s*(\d+)\s*】")   # captures the integer inside 【N】
from .models import RUN_FAILED, RUN_SUCCEEDED
from .providers import KeyRefused, ModelRouter
from .workflow_fusion import step_options

LISTED = "收集到的消息"
_NARRATIVE_KEYS = ("highlights", "policy", "cost", "demand", "competition")


class MarketIntelOrchestrator:
    def __init__(self, memory, pool, watchlist, *, company_name=None, period_label=None,
                 llm=None, cost_listener=None,
                 company_id=None, run_id=None, account_id=None):
        self.memory = memory
        self.pool = pool or {}
        self.watchlist = watchlist or {}
        self.company_name = company_name or ""
        self.period_label = period_label or (pool or {}).get("period_label")
        self.company_id = company_id
        self.run_id = run_id
        self.account_id = account_id
        self._run_cost = 0.0

        def _tally(model, input_tokens, output_tokens):
            try:
                self._run_cost += config.cost_cny(model, input_tokens, output_tokens)
            except Exception:
                pass
            usage.model_call(run_id, model, input_tokens, output_tokens)
            if cost_listener:
                cost_listener(model, input_tokens, output_tokens)

        if llm is not None:
            self.llm = llm
            self.llm.cost_listener = _tally
        else:
            self.llm = workflow_chassis.run_models(
                "market_intel", company_id, run_id, memory=memory, cost_listener=_tally,
                legacy_factory=ModelRouter)

        self.memory.set_company_id(company_id)
        self.memory.set_run_id(run_id)

    # ----------------------------------------------------------------------
    def run(self):
        try:
            self.memory.set_status("running")
            self.memory.log("ceo", "市场情报团队已就位，正在为本店生成跨境市场情报日报。",
                            type="thinking")
            p = self._personalize()                      # deterministic slice + anchors
            final = self._write_report(p)
            # Section 8 lives in the report BODY (a markdown table) — set EMPTY structured
            # sources so the shared PDF renderer skips its own table (no double / no banner).
            self.memory.set_sources([], "ok")
            self._persist(p, final)
            self.memory.log("ceo", "跨境市场情报日报已生成。", type="success")
            self._finish_run(RUN_SUCCEEDED, final=final)
        except ValueError as e:
            self.memory.log("ceo", f"跨境市场情报日报未能完成：{e}", type="error")
            self._finish_run(RUN_FAILED, error=str(e))
        except Exception as e:
            self.memory.log("ceo", f"跨境市场情报日报中断：{e}", type="error")
            self._finish_run(RUN_FAILED, error=f"{type(e).__name__}: {e}")
            raise

    # ----------------------------------------------------------------------
    def _personalize(self):
        # Anchor the masthead coverage + the 截止日期 window to WHEN the pool was collected
        # (not the run's wall-clock), so an on-demand run mid-week stays consistent with the
        # week the pool actually covers.
        as_of = None
        try:
            as_of = datetime.date.fromisoformat((self.pool or {}).get("collected_at") or "")
        except ValueError:
            as_of = None
        p = market_intel_engine.personalize_for_watchlist(
            self.pool, self.watchlist, self.company_name, today=as_of)
        self.memory.log(
            "ceo",
            f"已按本店关注列表筛选出 {p['kept_count']} 条情报，"
            f"其中 {p['deadline_count']} 条带时间节点。",
            type="info")
        return p

    # ----------------------------------------------------------------------
    def _write_report(self, p):
        """Generate five narrative sections (JSON), assembled into the
        fixed 8-section skeleton with the deterministic tables. Falls back to the
        engine's deterministic prose if the call fails or returns bad JSON, and is nothing but
        that prose for a seller without a key."""
        det = p.get("det_sections") or {}
        narrative = dict(det)   # start from the deterministic baseline
        if self.llm is None:
            return self._assemble(p, narrative) + "\n\n" + workflow_chassis.no_words(lists=LISTED)
        def valid_narrative(raw):
            try:
                obj = json.loads(raw)
            except (TypeError, ValueError):
                return False
            if not isinstance(obj, dict) or not all(isinstance(obj.get(k), str)
                    and obj[k].strip() for k in _NARRATIVE_KEYS):
                return False
            used = {int(n) for k in _NARRATIVE_KEYS for n in _ANCHOR_NUM_RE.findall(obj[k])}
            return bool(used) and used <= p["anchor_set"]

        checked = False
        try:
            if getattr(self.llm, "fusion_enabled", False) and not p.get("anchor_set"):
                raise ValueError("本期缺少可核验的来源")
            raw = self.llm.complete(
                system_prompt=config.market_intel_writer()["system_prompt"],
                user_content=self._writer_prompt(p),
                model=config.market_intel_writer_model(),
                effort=config.market_intel_writer().get("effort", "low"),
                max_tokens=config.market_intel_writer().get("max_tokens", 6000),
                **step_options(self.llm, "market_intel.report", valid_narrative),
                web_search=False,   # collection already happened; never search at write time
            )
            parsed = _extract_json_object(raw)
            checked = True
            for k in _NARRATIVE_KEYS:
                v = (parsed.get(k) or "").strip() if isinstance(parsed, dict) else ""
                if v:
                    narrative[k] = v
        except KeyRefused as e:
            self.memory.log("ceo", f"没有写文字说明：{e}", type="warning")
            return (self._assemble(p, dict(det)) + "\n\n"
                    + workflow_chassis.no_words(str(e), LISTED))
        except Exception as e:
            self.memory.log("ceo", f"情报归纳改用系统结果直接生成（{e}）。", type="info")

        # --- Deterministic 【N】 anchor-integrity check (Python owns verification). Any
        #     anchor in the writer's prose that the engine didn't produce is flagged.
        anchor_set = p.get("anchor_set") or set()
        prose_blob = "\n".join(narrative.get(k, "") for k in _NARRATIVE_KEYS)
        used = {int(m) for m in _ANCHOR_NUM_RE.findall(prose_blob)}
        orphans = sorted(used - anchor_set)
        if getattr(self.llm, "fusion_enabled", False):
            self.memory.record_workflow_check("source_anchors", "passed" if checked else "not_checked")
        warning = ""
        if orphans:
            warning = verification.build_audit_warning(
                [f"【{a}】" for a in orphans])
            self.memory.log(
                "ceo", f"自动核验发现 {len(orphans)} 个未匹配溯源锚点，已加注人工确认提示。",
                type="warning")

        return warning + self._assemble(p, narrative)

    def _assemble(self, p, narrative):
        """Build the final 8-section report: deterministic framing + tables (Python) with
        the narrative prose dropped in. Section order matches the product spec (picture 1).
        The 竞争态势 narrative always carries the deterministic 竞品价格 note (from the engine)."""
        sec = dict(market_intel_engine._SECTION_TITLES)
        det = p.get("det_sections") or {}
        # 竞品价格 note must survive even if the LLM omitted it — append it when missing.
        competition = narrative.get("competition") or det.get("competition") or "无重大变动"
        note = market_intel_engine._COMPETITION_PRICE_NOTE
        if note not in competition:
            competition = competition + "\n\n_" + note + "_"
        parts = [
            f"# {sec['masthead']}", p["masthead_md"],
            f"\n## {sec['highlights']}", narrative.get("highlights") or "无重大变动",
            f"\n## {sec['deadlines']}", p["deadlines_md"],
            f"\n## {sec['policy']}", narrative.get("policy") or "无重大变动",
            f"\n## {sec['cost']}", narrative.get("cost") or "无重大变动",
            f"\n## {sec['demand']}", narrative.get("demand") or "无重大变动",
            f"\n## {sec['competition']}", competition,
            f"\n## {sec['sources']}", p["sources_md"],
        ]
        return "\n".join(parts)

    def _writer_prompt(self, p):
        return (
            f"本期覆盖范围：\n{p['masthead_md']}\n\n"
            "=== 系统采集结果 (PRE-COMPUTED, 已按发布日期核验时效 — 只能在这些条目内写作，"
            "逐字保留【N】锚点，不得新增或改写) ===\n"
            f"{p['facts_block']}\n\n"
            "请据此输出 JSON（键：highlights / policy / cost / demand / competition）。"
            "务必保留【N】锚点，不要引入任何上面没有的情报、日期或来源。")

    # ----------------------------------------------------------------------
    def _persist(self, p, final):
        if not (self.company_id and self.run_id):
            return
        payload = {
            "period_label": self.period_label,
            "masthead_md": p.get("masthead_md"),
            "source_rows": p.get("source_rows") or [],
            "highlight_count": p.get("highlight_count", 0),
            "deadline_count": p.get("deadline_count", 0),
            "kept_count": p.get("kept_count", 0),
            "report_markdown": final,
        }
        try:
            metrics_store.save_mi_report(
                self.company_id, self.run_id, payload,
                account_id=self.account_id, period_label=self.period_label)
        except Exception as e:
            if getattr(self.llm, "fusion_enabled", False):
                raise
            self.memory.log("ceo", f"跨境市场情报日报保存时出现问题（{e}）。", type="info")

    def _finish_run(self, status, final=None, error=None):
        workflow_chassis.finish_workflow_run(
            self.memory, self.company_id, self.run_id, status,
            final=final, error=error,
            cost_yuan=self._run_cost, report_title="跨境市场情报日报",
            period_label=self.period_label, period_prefix="覆盖周期：")


# ---------------------------------------------------------------------------
def _extract_json_object(text):
    """Tolerantly pull a JSON object out of a model reply (handles ```json fences / prose
    around it). Returns {} on failure — the caller then keeps the deterministic baseline."""
    if not text:
        return {}
    s = str(text).strip()
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        obj = json.loads(s[start:end + 1])
        return obj if isinstance(obj, dict) else {}
    except (ValueError, TypeError):
        return {}
