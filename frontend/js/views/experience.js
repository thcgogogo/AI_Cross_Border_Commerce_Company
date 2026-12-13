// Company-owned control panel. A person picks each feedback item and rates actual use.
import { esc } from "../components.js";
import { getExperience, updateExperience, forgetExperience } from "../api.js";

export async function renderExperienceTab(panel) {
  const host = document.createElement("div");
  panel.replaceChildren(host);
  let state;
  try { state = await getExperience(); }
  catch (e) { host.textContent = e.message; return; }

  function draw() {
    const consent = state.enabled && state.operator_enabled;
    const options = state.feedback.flatMap(f => state.steps.filter(
      s => s.run_id === f.run_id && !state.corrections.some(c => c.feedback_id === f.id)
    ).map(s => `<option value="${f.id}" data-step="${esc(s.step)}">报告 ${f.run_id} · ${esc(s.step)} · ${esc(f.comment)}</option>`));
    const pending = state.corrections.filter(c => c.state !== "complete");
    const status = {queued: "等待提炼", processing: "正在提炼", failed: "提炼失败", cancelled: "已取消"};
    host.innerHTML = `<h2>私有经验</h2>
      <p>启用后，你可以选择具体反馈，交由生成该步骤的模型提炼为经验，供本账户后续同类任务参考。</p>
      ${state.operator_enabled ? "" : "<p>本实例的经验学习已关闭。</p>"}
      <button type="button" class="ghost-btn" data-op="consent" ${!state.operator_enabled && !state.enabled ? "disabled" : ""}>
        ${state.enabled ? "关闭本账户学习" : "启用本账户学习"}</button>
      ${options.length && consent ? `<p><label>选择反馈及适用步骤 <select>${options.join("")}</select></label>
      <button type="button" class="ghost-btn" data-op="correct">提交提炼</button></p>` : ""}
      ${pending.map(c => `<p>反馈 #${c.feedback_id} · ${esc(c.step)} · ${esc(status[c.state] || c.state)}</p>`).join("")}
      ${state.principles.map(p => `<section data-pid="${p.id}"><h3>${esc(p.workflow)} · ${esc(p.step)}</h3>
        <p>${esc(p.content?.principle || "此条经验暂不可读")}</p><small>已确认有用 ${p.helpful} 次 · 无用 ${p.unhelpful} 次</small>
        <button type="button" class="ghost-btn" data-op="toggle">${p.enabled ? "停用" : "恢复"}</button>
        <button type="button" class="ghost-btn" data-op="forget">删除</button>
        ${consent ? state.uses.filter(u => u.principle_id === p.id).map(u => `<p data-run="${u.run_id}">
          报告 #${u.run_id} · ${u.helpful === null ? "若本次确实用到了这条经验，请评价效果" : u.helpful ? "已评为有用" : "已评为无用"}
          <button class="ghost-btn" data-op="helpful">已采用，有用</button>
          <button class="ghost-btn" data-op="unhelpful">已采用，无用</button></p>`).join("") : ""}
      </section>`).join("")}
      ${state.enabled || state.steps.length || state.principles.length ? '<p><button class="ghost-btn" data-op="erase">清除本账户全部经验记录</button></p>' : ""}
      <p role="alert"></p>`;
  }
  draw();
  host.onclick = async e => {
    const btn = e.target.closest("button[data-op]");
    if (!btn || btn.disabled) return;
    const op = btn.dataset.op;
    const pid = Number(btn.closest("[data-pid]")?.dataset.pid);
    const p = state.principles.find(item => item.id === pid);
    btn.disabled = true;
    try {
      if (op === "erase" || op === "forget") {
        if (!window.confirm(op === "erase" ? "清除经验、评分及学习记录并关闭学习？" : "删除此经验及其学习记录？")) return;
        state = await forgetExperience(op === "erase" ? { all: true } : { principle_id: pid });
      } else if (op === "consent") {
        state = await updateExperience({ action: "consent", enabled: !state.enabled });
      } else if (op === "correct") {
        const selected = host.querySelector("select").selectedOptions[0];
        state = await updateExperience({action: "correct", feedback_id: Number(selected.value), step: selected.dataset.step});
      } else if (op === "toggle") {
        state = await updateExperience({action: "principle", principle_id: pid, enabled: !p.enabled});
      } else {
        state = await updateExperience({ action: "rate", applied: true, step: p.step, principle_id: pid,
          run_id: Number(btn.closest("[data-run]").dataset.run), helpful: op === "helpful" });
      }
      draw();
    } catch (err) { host.querySelector("[role=alert]").textContent = err.message; }
    finally { btn.disabled = false; }
  };
}
