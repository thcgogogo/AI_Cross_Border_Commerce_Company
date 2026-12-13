// Named workflow runs use the same authenticated endpoints as their dedicated pages.
import * as api from "../api.js";
import { esc } from "../components.js";

export const workflowLauncherHTML = () => `<details class="fusion-workflows">
  <summary class="fusion-splash-btn">运行电商工作流</summary>
  <div data-workflow-body aria-live="polite"></div>
</details>`;

function input(field) {
  const common = `class="field-input" name="${esc(field.name)}" ${field.required ? "required" : ""}`;
  const control = field.kind === "select"
    ? `<select ${common}>${field.options.map(o => `<option value="${esc(o.key)}">${esc(o.display_name_cn)}</option>`).join("")}</select>`
    : `<input ${common} type="${esc(field.kind)}" ${field.multiple ? "multiple" : ""}>`;
  return `<label class="field"><span class="field-label">${esc(field.label)}${field.required ? "（必填）" : ""}</span>${control}</label>`;
}

function showTask(host, definitions, key) {
  const spec = definitions.workflows.find(item => item.id === key);
  const panel = host.querySelector("[data-workflow-form]");
  if (!spec) {
    const planned = definitions.planned.find(item => item.id === key);
    panel.textContent = planned ? `“${planned.label}”尚未上线。` : "请选择已上线的工作流。";
    if (planned?.related) {
      const related = definitions.workflows.find(item => item.id === planned.related);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "fusion-example";
      btn.textContent = `使用${related.label}`;
      btn.onclick = () => {
        host.querySelector("select").value = related.id;
        showTask(host, definitions, related.id);
      };
      panel.append(" ", btn);
    }
    return;
  }
  panel.innerHTML = `<form class="card"><p>${esc(spec.output)} · ${spec.fusion_enabled ? "已启用 Fusion" : "常规流程"}</p>${spec.fields.map(input).join("")}
    ${spec.setup ? `<a href="${esc(spec.setup)}" data-nav>管理关注列表</a>` : ""}
    <button class="run-btn" type="submit">开始${esc(spec.label)}</button></form>
    <p data-run-status role="status"></p>`;
  const form = panel.querySelector("form");
  const status = panel.querySelector("[data-run-status]");
  const picker = host.querySelector("[data-workflow-select]");
  form.onsubmit = async event => {
    event.preventDefault();
    if (form.dataset.running) return;
    form.dataset.running = "1";
    const payload = new FormData(form);
    picker.disabled = true;
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    status.textContent = "正在提交…";
    try {
      const run = await api.startCommerceWorkflow(spec, payload);
      if (!run || !run.job_id) throw new Error("服务器未返回任务编号，请检查工作流历史。");
      poll();
      async function poll() {
        if (!status.isConnected) return;
        try {
          const snapshot = await api.getCommerceWorkflowStatus(spec, run.job_id);
          if (!status.isConnected) return;
          if (snapshot.status === "done") {
            const runId = snapshot.run_id || run.run_id;
            const outcomes = (snapshot.fusion?.steps || []).map(step => step.outcome);
            const labels = [];
            if (outcomes.includes("single_model")) labels.push("部分步骤由单模型完成");
            if (outcomes.includes("judge_failed") || outcomes.includes("unavailable")) {
              labels.push("部分步骤已采用备用流程");
            }
            if (Object.values(snapshot.verification || {}).some(check => check !== "passed")) {
              labels.push("请复核报告中的核验提示");
            }
            status.textContent = ["已完成", ...labels].join("，") + "。";
            if (runId || !spec.result.includes("{run_id}")) {
              const link = document.createElement("a");
              link.href = spec.result.replace("{run_id}", encodeURIComponent(runId));
              link.dataset.nav = "";
              link.textContent = "查看结果 →";
              status.append(" ", link);
            }
            picker.disabled = false;
          } else if (snapshot.status === "error" || snapshot.status === "failed") {
            status.textContent = snapshot.error || "任务执行失败。";
            picker.disabled = false;
          } else {
            const activity = snapshot.activity || [];
            status.textContent = activity.length ? activity[activity.length - 1].message : "处理中…";
            setTimeout(poll, 1500);
          }
        } catch (error) {
          status.textContent = error.message || "暂时无法读取任务状态。";
          const retry = document.createElement("button");
          retry.type = "button";
          retry.textContent = "刷新状态";
          retry.onclick = () => { retry.remove(); poll(); };
          status.append(" ", retry);
          picker.disabled = false;
        }
      }
    } catch (error) {
      status.textContent = error.message || "任务提交失败。";
      picker.disabled = false;
      if (error.status && error.status < 500) {
        delete form.dataset.running;
        submit.disabled = false;
      } else {
        status.textContent += " 提交状态未确认，请先查看工作流历史。";
      }
    }
  };
}

export function wireWorkflowLauncher(el) {
  const details = el.querySelector(".fusion-workflows");
  const host = details.querySelector("[data-workflow-body]");
  async function open(key = "") {
    details.open = true;
    if (host.querySelector("[data-workflow-select]:disabled")) return;
    host.textContent = "加载工作流…";
    try {
      const defs = await api.getCommerceWorkflows();
      if (!host.isConnected) return;
      host.innerHTML = `<label class="field"><span class="field-label">业务任务</span>
        <select class="field-input" data-workflow-select><option value="">选择工作流</option>
          ${defs.workflows.map(s => `<option value="${esc(s.id)}">${esc(s.label)}（${esc(s.id)}）</option>`).join("")}
          <optgroup label="规划中">${defs.planned.map(s => `<option value="${esc(s.id)}">${esc(s.label)}（规划中）</option>`).join("")}</optgroup>
        </select></label><div data-workflow-form></div>`;
      const select = host.querySelector("select");
      select.value = key;
      select.onchange = () => showTask(host, defs, select.value);
      if (key) showTask(host, defs, key);
    } catch (error) {
      host.textContent = error.message || "暂时无法读取工作流。";
    }
  }
  details.ontoggle = () => {
    if (details.open && !host.textContent) open();
  };
  return open;
}
