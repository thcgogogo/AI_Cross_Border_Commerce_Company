// ===========================================================================
// report_new.js — 生成报告. Zero-prompt surface: the report types
// composed from /api/meta's goal templates + 自定义分析 (its 补充说明
// textarea IS the goal), industry from the company profile, drag-drop files,
// one 开始生成 button, then the live customer-filtered feed. On completion
// it lands on the report view at /reports/<run_id>.
// ===========================================================================
import * as api from "../api.js";
import { state, loadAgents, loadIndustries } from "../state.js";
import { esc, fmtBytes, statusPillHTML, renderMarkdown } from "../components.js";
import { tellOwnerHTML } from "../errors.js";
import { startRunFeed } from "../run_feed.js";
import { askForKey } from "./model_keys.js";

// A generic boss-report goal for a 自定义分析 left without 补充说明 — the page
// must stay zero-typing even on the custom card (plan §2 rule 3).
const CUSTOM_FALLBACK_GOAL =
  "基于本次上传的最新经营数据，生成一份面向企业老板的经营分析报告，使用商务汇报体中文："
  + "核心结论、关键指标变化、与历史数据对比、风险与异常提醒、三条建议行动。";

export function mount(el, ctx) {
  const navigate = ctx.navigate;
  let files = [];          // the staged File objects (name/size shown, removable)
  let typeCode = null;     // selected report-type card (template code or "custom")
  let running = false;
  let stopFeed = null;     // the live feed's stop() — cleared in cleanup

  const templates = (state.meta && state.meta.report_goal_templates) || [];
  if (templates.length) typeCode = templates[0].code; // first = default (经营周报)

  // A hard load of /new starts with an empty org chart — without it the live
  // feed would show raw agent ids ("report_writer") instead of 报告撰写人.
  loadAgents();

  ctx.head({ title: "选好类型，放入数据，就得到一份报告。", say: "不用写任何提示词，每个数字都可溯源。" });
  el.innerHTML = `<div id="rnKey"></div>
    <div id="rnForm" class="sec fin-form">
      <div class="choices" id="rnTypes" role="group" aria-label="报告类型"></div>
      <label class="field" id="rnCustomWrap" hidden><span class="field-label">补充说明（可选）</span>
        <textarea id="rnCustom" class="field-input" rows="3"
          placeholder="想分析什么？例如：对比各渠道的退货率变化，并给出改进建议。"></textarea></label>
      <div class="drop-zone" id="rnDrop" tabindex="0" role="button">
        <div class="dz-title">拖拽文件到这里，或点击选择</div>
        <div class="dz-sub">Excel（.xlsx）或 CSV 都可以，单文件 ≤ 25MB</div>
        <input id="rnFile" type="file" multiple accept=".csv,.xlsx,.xls" hidden>
      </div>
      <ul class="file-list" id="rnFiles"></ul>
      <label class="field fin-one"><span class="field-label">所属行业</span><select id="rnIndustry" class="ob-select"></select></label>
      <p class="form-error" id="rnErr" role="alert" hidden></p>
      <div class="acts"><button type="button" class="go" id="rnStart">开始生成</button></div>
    </div>
    <div id="rnLive" class="sec" hidden>
      <h2>AI 团队正在为你工作</h2>
      <p>全程直播每位专家的进展，完成后自动打开报告。</p>
      <p id="rnPill">${statusPillHTML("starting")}</p>
      <ul class="feed run-feed" id="rnFeed" aria-live="polite"></ul>
      <div id="rnResult"></div>
    </div>`;

  const $ = (id) => el.querySelector("#" + id);

  // ---- report-type cards ----------------------------------------------------
  const TYPE_CARDS = templates.map((t) => ({
    code: t.code, label: t.label,
    sub: t.code === "monthly" ? "本月核心结论、环比与趋势对比、下月行动建议"
                              : "本周核心结论、关键指标环比、下周行动建议",
  })).concat([{ code: "custom", label: "自定义分析", sub: "想分析什么都可以，补充一句说明即可" }]);

  function renderTypes() {
    $("rnTypes").innerHTML = TYPE_CARDS.map((c) => `
      <button type="button" class="rn-type" data-code="${esc(c.code)}" aria-pressed="${typeCode === c.code}"><span><b>${esc(c.label)}</b><small>${esc(c.sub)}</small></span></button>`).join("");
    $("rnCustomWrap").hidden = typeCode !== "custom";
  }
  renderTypes();
  askForKey($("rnKey")).then((missing) => {          // before the seller looks for files
    if (missing && $("rnForm")) $("rnForm").hidden = true;
  });
  $("rnTypes").addEventListener("click", (e) => {
    const btn = e.target.closest(".rn-type");
    if (!btn) return;
    typeCode = btn.dataset.code;
    renderTypes();
  });

  // ---- industry (prefilled from the company profile, sent as the override) ---
  (async () => {
    const [industries, profile] = await Promise.all([
      loadIndustries(),
      api.getBrainProfile().then((d) => (d && d.profile) || {}).catch(() => ({})),
    ]);
    const sel = $("rnIndustry");
    if (!sel) return; // view unmounted while loading
    const current = (profile.industry || "").trim();
    const opts = (industries || []).map((p) => {
      const selected = p.key === current || p.display_name_cn === current;
      return `<option value="${esc(p.key)}" ${selected ? "selected" : ""}>${esc(p.display_name_cn)}</option>`;
    });
    sel.innerHTML = `<option value="auto">通用（按数据自动判断）</option>` + opts.join("");
  })();

  // ---- file zone --------------------------------------------------------------
  function renderFiles() {
    $("rnFiles").innerHTML = files.map((f, i) => `
      <li class="file-item">
        <span class="file-name">${esc(f.name)}</span>
        <span class="file-size">${esc(fmtBytes(f.size))}</span>
        <button type="button" class="file-rm" data-i="${i}" title="移除" aria-label="移除 ${esc(f.name)}">&times;</button>
      </li>`).join("");
  }
  function addFiles(list) {
    for (const f of list || []) {
      if (!f || !f.name) continue;
      if (files.some((x) => x.name === f.name && x.size === f.size)) continue;
      files.push(f);
    }
    renderFiles();
  }
  const drop = $("rnDrop");
  drop.addEventListener("click", () => $("rnFile").click());
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("rnFile").click(); }
  });
  $("rnFile").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.remove("drag");
  }));
  drop.addEventListener("drop", (e) => addFiles(e.dataTransfer && e.dataTransfer.files));
  $("rnFiles").addEventListener("click", (e) => {
    const btn = e.target.closest(".file-rm");
    if (!btn) return;
    files.splice(Number(btn.dataset.i), 1);
    renderFiles();
  });

  // ---- start the run ------------------------------------------------------------
  function showError(msg, code) {
    const p = $("rnErr");
    p.hidden = false;
    p.innerHTML = esc(msg) + (code ? tellOwnerHTML(code) : "");
  }

  function composedGoal() {
    if (typeCode === "custom") {
      const text = ($("rnCustom").value || "").trim();
      return text || CUSTOM_FALLBACK_GOAL;
    }
    const t = templates.find((x) => x.code === typeCode);
    return (t && t.goal) || CUSTOM_FALLBACK_GOAL;
  }

  $("rnStart").addEventListener("click", async () => {
    if (running) return;
    $("rnErr").hidden = true;
    if (!files.length) { showError("请先添加至少一个数据文件（Excel 或 CSV）。"); return; }
    const btn = $("rnStart");
    btn.disabled = true; btn.textContent = "启动中…";
    const fd = new FormData();
    fd.append("goal", composedGoal());
    const industry = $("rnIndustry").value;
    if (industry && industry !== "auto") fd.append("industry", industry);
    files.forEach((f) => fd.append("files", f));
    let jobId;
    try {
      jobId = (await api.startRun(fd)).job_id;
    } catch (e) {
      btn.disabled = false; btn.textContent = "开始生成";
      showError(e.message || "启动失败，请稍后重试。");
      return;
    }
    running = true;
    $("rnForm").hidden = true;
    $("rnLive").hidden = false;
    stopFeed = startRunFeed(jobId, {
      listEl: $("rnFeed"),
      onUpdate(snap) { const p = $("rnPill"); if (p) p.innerHTML = statusPillHTML(snap.status); },
      onDone(snap) {
        if (snap.run_id != null && snap.run_id !== "") {
          navigate(`/reports/${snap.run_id}`);
          return;
        }
        // No run row (company brain was unavailable) — show the result inline.
        const box = $("rnResult");
        if (box) {
          box.innerHTML = `<h2>报告已生成</h2><div class="prose">${renderMarkdown(snap.final_report || "")}</div>`;
        }
      },
      onError(msg) {
        running = false;
        $("rnLive").hidden = true;
        $("rnForm").hidden = false;
        const b = $("rnStart");
        b.disabled = false; b.textContent = "开始生成";
        showError("生成出错：" + (msg || "未知错误"), "run_failed");
      },
    });
  });

  return () => { if (stopFeed) stopFeed(); };
}
