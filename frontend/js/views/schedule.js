// ===========================================================================
// schedule.js — 定时与送达 (plan §3.6, B5). Three editors:
// ① 定时任务 — preset 每周一 08:00, frequency picker 每周/每月/高级(cron),
//   report type from the goal templates, data source and an active toggle;
// ② 送达渠道 — the account email plus the 企业微信群机器人 webhook (saved as a
//   branding field) with 发送测试消息 per channel;
// ③ 数据收件箱 — the staged files the next "最新上传" fire will use, with
//   drag-drop add and per-file remove (no run is started).
// ===========================================================================
import * as api from "../api.js";
import { runsSite } from "../errors.js";
import { cityOf } from "../market.js";
import { loadUsage, state } from "../state.js";
import { esc, fmtBytes, skeleton } from "../components.js";

// Weekdays are composed as NAMES (mon…sun), never numbers: APScheduler's
// from_crontab numbers day_of_week 0=Monday (not the crontab-standard
// 0=Sunday), so numeric weekdays mean different days to different readers.
// Names mean the same day under both conventions.
const WEEKDAYS = [["mon", "周一"], ["tue", "周二"], ["wed", "周三"], ["thu", "周四"],
                  ["fri", "周五"], ["sat", "周六"], ["sun", "周日"]];
const WEEKDAY_CN = { mon: "周一", tue: "周二", wed: "周三", thu: "周四",
                     fri: "周五", sat: "周六", sun: "周日" };
// Numeric weekdays in legacy rows are shown per the ENGINE that fires them
// (APScheduler: 0=Monday … 6=Sunday) — the label must tell the truth.
const WEEKDAY_NUM_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

// "0 8 * * mon" → 每周一 08:00; "0 9 1 * *" → 每月1日 09:00; fancier → raw.
export function cronLabel(expr) {
  const m = /^(\d{1,2})\s+(\d{1,2})\s+(\S+)\s+(\S+)\s+(\S+)$/.exec((expr || "").trim());
  if (m) {
    const time = `${String(+m[2]).padStart(2, "0")}:${String(+m[1]).padStart(2, "0")}`;
    const dow = m[5].toLowerCase();
    if (m[3] === "*" && m[4] === "*" && WEEKDAY_CN[dow]) return `每${WEEKDAY_CN[dow]} ${time}`;
    if (m[3] === "*" && m[4] === "*" && /^[0-6]$/.test(dow)) return `每${WEEKDAY_NUM_CN[+dow]} ${time}`;
    if (/^\d{1,2}$/.test(m[3]) && m[4] === "*" && m[5] === "*") return `每月${+m[3]}日 ${time}`;
    if (m[3] === "*" && m[4] === "*" && m[5] === "*") return `每天 ${time}`;
  }
  return `自定义（${expr}）`;
}

// next_run_at arrives as Asia/Shanghai wall-clock ISO ("…T08:00:00+08:00") —
// the clock the customer set ("每周一 08:00"). Format from the string, not via
// Date, so a browser in another timezone doesn't silently shift the label.
export function fmtNextRun(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || "");
  if (!m) return "";
  return `${+m[2]}月${+m[3]}日 ${m[4]}:${m[5]}`;
}

const goalLabel = (goal) => {
  const t = ((state.meta && state.meta.report_goal_templates) || []).find((x) => x.goal === goal);
  return t ? t.label : "经营周报";
};

// 今日晨报 and 自动收取文件 are set up on 设置; here they can be paused or deleted
// like any job.
export const isDigest = (job) => job.engine_kind === "today_digest";
export const isPickup = (job) => job.engine_kind === "file_pickup";
const jobTypeLabel = (job) => (isDigest(job) ? "今日页摘要" : goalLabel(job.goal_template));

const channelLabel = (c) => ({ email: "邮箱", wechat: "企业微信", service_account: "服务号" }[c] || c);

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  el.innerHTML = skeleton({ lines: 4, title: true });
  await loadUsage();                    // only the owner knows where files lie on the server
  return renderEditors(el, ctx);
}

// ---------------------------------------------------------------------------
// The three editors.
// ---------------------------------------------------------------------------
async function renderEditors(body, ctx) {
  const templates = (state.meta && state.meta.report_goal_templates) || [];
  const account = state.account || {};

  body.innerHTML = `
    <section class="sec">
      <h2>定时任务</h2>
      <div id="schJobs">${skeleton({ lines: 2 })}</div>
      <p class="sch-ok" id="schOk" role="status" hidden></p>
      <details class="fin-more" id="schNew"><summary>新建定时任务</summary>
        <div class="fin-form">
          <div class="fin-two">
            <label class="field"><span class="field-label">任务名称</span>
              <input id="schName" class="field-input" type="text" value="每周经营周报"></label>
            <label class="field"><span class="field-label">报告类型</span>
              <select id="schType" class="ob-select">
                ${templates.map((t, i) => `<option value="${esc(t.code)}" ${i === 0 ? "selected" : ""}>${esc(t.label)}</option>`).join("")}
              </select></label>
          </div>
          <div class="tabs fin-one" id="schFreqTabs" role="group" aria-label="生成频率">
            <button type="button" class="tab freq-tab on" data-freq="weekly">每周</button>
            <button type="button" class="tab freq-tab" data-freq="monthly">每月</button>
            <button type="button" class="tab freq-tab" data-freq="cron">高级</button>
          </div>
          <div class="fin-two" id="schFreqWeekly">
            <label class="field"><span class="field-label">哪一天</span><select id="schWeekday" class="ob-select">
              ${WEEKDAYS.map(([v, l]) => `<option value="${v}" ${v === "mon" ? "selected" : ""}>${l}</option>`).join("")}
            </select></label>
            <label class="field"><span class="field-label">时间</span><input id="schTimeW" class="field-input" type="time" value="08:00"></label>
          </div>
          <div class="fin-two" id="schFreqMonthly" hidden>
            <label class="field"><span class="field-label">每月</span><select id="schMonthDay" class="ob-select">
              ${Array.from({ length: 28 }, (_, i) => `<option value="${i + 1}">${i + 1} 日</option>`).join("")}
            </select></label>
            <label class="field"><span class="field-label">时间</span><input id="schTimeM" class="field-input" type="time" value="08:00"></label>
          </div>
          <div class="fin-one" id="schFreqCron" hidden>
            <label class="field"><span class="field-label">cron 表达式</span>
              <input id="schCron" class="field-input" type="text" placeholder="例如 0 8 * * mon"></label>
          </div>
          <label class="field fin-one"><span class="field-label">数据来源</span>
            <select id="schSource" class="ob-select">
              <option value="latest_upload" selected>最新上传（数据收件箱里的文件）</option>
              ${runsSite() ? `<option value="fixed_files">固定文件（指定路径）</option>` : ""}
            </select></label>
          <label class="field fin-one" id="schFixedWrap" hidden><span class="field-label">固定文件路径（每行一个，相对项目目录）</span>
            <textarea id="schFixed" class="field-input" rows="2" placeholder="assets/示例销售数据.csv"></textarea></label>
          <div class="acts fin-chans">
            <label><input type="checkbox" id="schChEmail" checked>送到邮箱</label>
            <label><input type="checkbox" id="schChWechat">送到企业微信群机器人</label>
            <label><input type="checkbox" id="schActive" checked>立即启用</label>
          </div>
          <div class="acts"><button type="button" class="go" id="schSave">保存定时任务</button></div>
        </div>
      </details>
      <p class="form-error" id="schErr" role="alert" hidden></p>
    </section>

    <section class="sec">
      <h2>送达渠道</h2>
      <div class="rows two">
        <div><span><b>邮箱</b><small>${esc(account.email || "")}（账号邮箱）</small>
          <small class="chan-result" id="chanResEmail" role="status" hidden></small></span>
          <button type="button" class="quiet s chan-test" data-channel="email">发送测试消息</button></div>
        <div><span><b>企业微信群机器人</b>
          <input id="schWebhook" class="field-input" type="text" aria-label="Webhook 地址" placeholder="粘贴群机器人的 Webhook 地址">
          <small class="chan-result" id="chanResWechat" role="status" hidden></small></span>
          <span class="acts"><button type="button" class="quiet s" id="schWebhookSave">保存</button>
          <button type="button" class="quiet s chan-test" data-channel="wechat">发送测试消息</button></span></div>
      </div>
      <details class="fin-more"><summary>怎么添加群机器人</summary>
        <ol class="acq-notes">
          <li>在企业微信里打开要接收报告的群，点右上角「···」→「添加群机器人」</li>
          <li>新建机器人（名字随意，例如「经营周报」），创建后复制它的 Webhook 地址</li>
          <li>粘贴到上面并保存，点「发送测试消息」确认群里能收到</li>
        </ol></details>
    </section>

    <section class="sec">
      <h2>数据收件箱</h2>
      <p>下次报告将使用这些文件。</p>
      <ul class="file-list" id="inboxFiles"></ul>
      <div class="drop-zone" id="inboxDrop" tabindex="0" role="button">
        <div class="dz-title">拖拽文件到这里，或点击添加</div>
        <div class="dz-sub">Excel（.xlsx）或 CSV，单文件 ≤ 25MB</div>
        <input id="inboxFile" type="file" multiple accept=".csv,.xlsx,.xls" hidden>
      </div>
      <p class="form-error" id="inboxErr" role="alert" hidden></p>
      <p class="sample">提示：在「生成报告」页上传文件会<b>替换</b>这里的全部文件；定时任务触发时若收件箱为空，会在没有数据文件的情况下生成报告。</p>
    </section>`;

  const $ = (id) => body.querySelector("#" + id);

  // ---- ① schedule card ------------------------------------------------------
  let freq = "weekly";
  $("schFreqTabs").addEventListener("click", (e) => {
    const tab = e.target.closest(".freq-tab");
    if (!tab) return;
    freq = tab.dataset.freq;
    body.querySelectorAll(".freq-tab").forEach((t) => t.classList.toggle("on", t === tab));
    $("schFreqWeekly").hidden = freq !== "weekly";
    $("schFreqMonthly").hidden = freq !== "monthly";
    $("schFreqCron").hidden = freq !== "cron";
  });
  $("schSource").addEventListener("change", () => {
    $("schFixedWrap").hidden = $("schSource").value !== "fixed_files";
  });

  function composeCron() {
    if (freq === "weekly") {
      const [h, m] = ($("schTimeW").value || "08:00").split(":");
      return `${+m} ${+h} * * ${$("schWeekday").value}`;
    }
    if (freq === "monthly") {
      const [h, m] = ($("schTimeM").value || "08:00").split(":");
      return `${+m} ${+h} ${$("schMonthDay").value} * *`;
    }
    return ($("schCron").value || "").trim();
  }

  function jobRowHTML(j) {
    const chans = (j.delivery_channels || []).map(channelLabel).join(" + ") || "未设置渠道";
    const next = j.next_run_at ? `下次：${esc(fmtNextRun(j.next_run_at))}` : "已暂停";
    const sub = isPickup(j)
      ? `每 5 分钟看一次文件夹 · 只算数字，不发送 · ${j.active ? `<a href="/settings" data-nav>在「设置」里查看</a>` : next}`
      : `${esc(cronLabel(j.cron_expr))} · ${esc(jobTypeLabel(j))} · ${esc(chans)} · ${next}`;
    return `<div class="sch-job" data-id="${esc(j.id)}">
        <span><b>${esc(j.name_cn)}</b><small>${sub}</small></span>
        <span class="acts">
          <label class="toggle" title="${j.active ? "已启用" : "已暂停"}">
            <input type="checkbox" class="sch-toggle" aria-label="启用「${esc(j.name_cn)}」" ${j.active ? "checked" : ""}><span class="tknob"></span>
          </label>
          <button type="button" class="link-btn sch-del">删除</button>
        </span>
      </div>`;
  }

  function renderJobs(jobs) {
    // The next REPORT decides what stands above the line.
    const next = jobs.filter((j) => !isDigest(j) && !isPickup(j) && j.active && j.next_run_at)
      .sort((a, b) => new Date(a.next_run_at) - new Date(b.next_run_at))[0];
    ctx.head(next ? { title: `下一份报告，${fmtNextRun(next.next_run_at)} 自动送到。`, city: cityOf("CN") }
      : { title: "还没有会自己送到的报告。", say: "设定「每周一 08:00」，报告自动生成并送到企业微信和邮箱。" });
    $("schJobs").innerHTML = jobs.length
      ? `<div class="rows two">${jobs.map(jobRowHTML).join("")}</div>`
      : `<p class="muted">还没有定时任务。用下面的表单创建一个，默认就是「每周一 08:00」。</p>`;
    if (!jobs.length) $("schNew").open = true;
  }

  // A failed list fetch is NOT "no jobs yet" (B1) — offer a retry instead of
  // the empty-state copy, which would invite re-creating existing jobs.
  let jobs = [];
  async function loadJobs() {
    try {
      jobs = (await api.getScheduledJobs()).jobs || [];
    } catch (e) {
      const box = $("schJobs");
      if (!box || !body.isConnected) return;
      box.innerHTML = `<p class="muted">列表暂时加载不出来，可能是网络波动。
        <button type="button" class="link-btn" id="schJobsRetry">重试</button></p>`;
      box.querySelector("#schJobsRetry").addEventListener("click", () => {
        box.innerHTML = skeleton({ lines: 2 });
        loadJobs();
      });
      return;
    }
    if (!body.isConnected) return;
    renderJobs(jobs);
  }
  await loadJobs();

  $("schJobs").addEventListener("click", async (e) => {
    const row = e.target.closest(".sch-job");
    if (!row) return;
    const id = Number(row.dataset.id);
    if (e.target.closest(".sch-del")) {
      if (!window.confirm("确定删除这个定时任务？")) return;
      try {
        jobs = (await api.deleteScheduledJob(id)).jobs || [];
        renderJobs(jobs);
      } catch (err) { showErr(err.message); }
      return;
    }
    const tog = e.target.closest(".sch-toggle");
    if (tog) {
      try {
        jobs = (await api.updateScheduledJob({ id, active: tog.checked })).jobs || [];
        renderJobs(jobs);
      } catch (err) {
        tog.checked = !tog.checked;
        showErr(err.message);
      }
    }
  });

  function showErr(msg) {
    $("schOk").hidden = true;
    const p = $("schErr");
    p.hidden = false;
    p.textContent = msg || "操作失败，请稍后重试。";
  }

  $("schSave").addEventListener("click", async () => {
    $("schErr").hidden = true; $("schOk").hidden = true;
    const cron = composeCron();
    if (!cron) { showErr("请填写生成频率。"); return; }
    const t = templates.find((x) => x.code === $("schType").value) || templates[0] || {};
    const channels = [];
    if ($("schChEmail").checked) channels.push("email");
    if ($("schChWechat").checked) channels.push("wechat");
    const payload = {
      name_cn: ($("schName").value || "").trim() || "每周经营周报",
      cron_expr: cron,
      goal_template: t.goal || "生成上周经营周报",
      source_mode: $("schSource").value,
      fixed_file_paths: $("schSource").value === "fixed_files"
        ? ($("schFixed").value || "").split("\n").map((s) => s.trim()).filter(Boolean) : [],
      delivery_channels: channels,
      active: $("schActive").checked,
    };
    const btn = $("schSave");
    btn.disabled = true; btn.textContent = "保存中…";
    try {
      const data = await api.createScheduledJob(payload);
      jobs = data.jobs || [];
      renderJobs(jobs);
      const created = jobs.find((j) => j.id === data.job_id);
      $("schOk").hidden = false;
      $("schOk").textContent = `已创建「${payload.name_cn}」${created && created.next_run_at ? `，下次运行：${fmtNextRun(created.next_run_at)}` : ""}`;
    } catch (err) {
      showErr(err.message);
    }
    btn.disabled = false; btn.textContent = "保存定时任务";
  });

  // ---- ② 送达渠道 -------------------------------------------------------------
  try {
    const branding = (await api.getBrainBranding()).branding || {};
    if (body.isConnected) {
      $("schWebhook").value = branding.wechat_webhook || "";
      $("schChWechat").checked = !!branding.wechat_webhook;
    }
  } catch (e) { /* the field just starts empty */ }

  $("schWebhookSave").addEventListener("click", async () => {
    const btn = $("schWebhookSave");
    const res = $("chanResWechat");
    btn.disabled = true; btn.textContent = "保存中…";
    try {
      const fd = new FormData();
      fd.append("wechat_webhook", ($("schWebhook").value || "").trim());
      await api.saveBrainBranding(fd);
      res.hidden = false; res.className = "chan-result ok";
      res.textContent = "已保存。点「发送测试消息」确认群里能收到。";
    } catch (err) {
      res.hidden = false; res.className = "chan-result err";
      res.textContent = err.message;
    }
    btn.disabled = false; btn.textContent = "保存";
  });

  body.querySelectorAll(".chan-test").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const channel = btn.dataset.channel;
      const res = $(channel === "email" ? "chanResEmail" : "chanResWechat");
      btn.disabled = true; btn.textContent = "发送中…";
      try {
        const data = await api.deliveryTest(channel);
        res.hidden = false;
        if (data && data.ok) {
          res.className = "chan-result ok";
          res.textContent = channel === "email" ? "测试邮件已发出，请检查收件箱。" : "测试消息已发出，请查看企业微信群。";
        } else {
          res.className = "chan-result err";
          res.textContent = (data && data.error) || "发送失败，请稍后重试。";
        }
      } catch (err) {
        res.hidden = false; res.className = "chan-result err";
        res.textContent = err.message;
      }
      btn.disabled = false; btn.textContent = "发送测试消息";
    });
  });

  // ---- ③ 数据收件箱 ------------------------------------------------------------
  function renderInbox(data) {
    const files = (data && data.files) || [];
    $("inboxFiles").innerHTML = files.length
      ? files.map((f) => `
        <li class="file-item">
          <span class="file-name">${esc(f.name)}</span>
          <span class="file-size">${esc(fmtBytes(f.size || 0))}</span>
          <button type="button" class="file-rm" data-name="${esc(f.name)}" title="移除" aria-label="移除 ${esc(f.name)}">&times;</button>
        </li>`).join("")
      : `<li class="muted">收件箱是空的。拖入最近的经营数据，下次定时报告就会用上。</li>`;
  }

  function showInboxErr(msg) {
    const p = $("inboxErr");
    p.hidden = !msg;
    p.textContent = msg || "";
  }

  try { renderInbox(await api.getUploadsLatest()); } catch (e) { /* empty state */ }
  if (!body.isConnected) return;

  async function addInboxFiles(fileList) {
    const files = Array.from(fileList || []).filter((f) => f && f.name);
    if (!files.length) return;
    showInboxErr("");
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    try { renderInbox(await api.modifyUploads(fd)); } catch (err) { showInboxErr(err.message); }
  }

  const drop = $("inboxDrop");
  drop.addEventListener("click", () => $("inboxFile").click());
  drop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("inboxFile").click(); }
  });
  $("inboxFile").addEventListener("change", (e) => { addInboxFiles(e.target.files); e.target.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.remove("drag");
  }));
  drop.addEventListener("drop", (e) => addInboxFiles(e.dataTransfer && e.dataTransfer.files));
  $("inboxFiles").addEventListener("click", async (e) => {
    const btn = e.target.closest(".file-rm");
    if (!btn) return;
    showInboxErr("");
    try { renderInbox(await api.removeUploads([btn.dataset.name])); } catch (err) { showInboxErr(err.message); }
  });
}
