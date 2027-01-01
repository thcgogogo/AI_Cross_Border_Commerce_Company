// ===========================================================================
// views/workflow_hub.js — /workflow: the three workflows, one row each. No page leads here any more
// (the menu names each of them), but older links do.
// ===========================================================================
import { esc } from "../components.js";

const FLOWS = [
  ["/agents", "数据分析 + 报告生成", "上传数据，AI 团队生成可溯源的经营报告，并按时送达。"],
  ["/cross-border", "跨境财务", "现金位置、资金跑道、回款核对、收汇结汇、三流合一、进项发票、退税，一站核对。"],
  ["/markets", "跨境市场情报日报", "设置关注的平台、市场和类目，每天早 8 点自动汇总政策、成本、需求、竞争态势与截止事项。"],
];

export async function mount(el) {
  el.innerHTML = `<div class="page" data-camera="soon">
    <h1>选择一个工作流。</h1>
    <div class="stage" data-stage></div>
    <div class="sec cover"><div class="rows two">${FLOWS.map(([path, title, text]) =>
    `<a href="${path}" data-nav><span><b>${esc(title)}</b><small>${esc(text)}</small></span><span class="quiet s">打开</span></a>`).join("")}</div></div>
  </div>`;
}
