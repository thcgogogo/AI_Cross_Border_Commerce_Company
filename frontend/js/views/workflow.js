// ===========================================================================
// workflow.js — 数据分析+报告生成: the WHOLE report workflow on ONE page (经营报告 in the menu).
//
// One head, one line, and five things to choose from under it (工作台 / 生成报告 / 历史报告 /
// 定时与送达 / 企业大脑). Each is a view of its own; only ONE is mounted at a time, so there are no
// element-id collisions and no six-views-at-once polling, and each says through `ctx.head(…)` what
// stands above the line. Each has a path of its own (/agents /new /reports /schedule /brain, see
// main.js ROUTES), so every navigate() call and deep link opens the right one.
// ===========================================================================
import * as workbench from "./workbench.js";
import * as reportNew from "./report_new.js";
import * as reports from "./reports.js";
import * as schedule from "./schedule.js";
import * as brain from "./brain.js";
import { closeOnboarding, maybeAutoOpenOnboarding } from "./onboarding.js";
import { esc } from "../components.js";
import { headHTML } from "../finance.js";

// key ↔ canonical path ↔ the view module that renders that section.
const TABS = [
  { key: "home", path: "/agents", label: "工作台", mod: workbench },
  { key: "generate", path: "/new", label: "生成报告", mod: reportNew },
  { key: "history", path: "/reports", label: "历史报告", mod: reports },
  { key: "schedule", path: "/schedule", label: "定时与送达", mod: schedule },
  { key: "brain", path: "/brain", label: "企业大脑", mod: brain },
];

export async function mount(el, ctx) {
  const tab = TABS.find((t) => t.key === (ctx.params && ctx.params.tab)) || TABS[0];

  el.innerHTML = `<div class="page fin wf" data-camera="today">
    <header id="wfHead">${headHTML({ title: tab.label })}</header>
    <div class="stage" data-stage></div>
    <nav class="choices" aria-label="经营报告">${TABS.map((t) =>
    `<a href="${t.path}" data-nav${t === tab ? ' aria-current="page"' : ""}>${t.label}</a>`).join("")}</nav>
    <div id="wfContent" class="cover"></div>
  </div>`;
  const page = el.firstElementChild, content = el.querySelector("#wfContent");

  // What stands above the line, and the city it touches. Gives back the element, for a figure that moves.
  const head = (h) => {
    page.dataset.city = h.city || "";
    const host = el.querySelector("#wfHead");
    host.innerHTML = headHTML(h);
    return host;
  };

  let subCleanup = null;
  try {
    const ret = await tab.mod.mount(content, { ...ctx, head });
    subCleanup = (typeof ret === "function") ? ret : null;
  } catch (e) {
    head({ title: "这个部分加载失败。", say: esc((e && e.message) || "请稍后重试。") });
    content.innerHTML = "";
  }

  // The first visit opens the wizard, until it is done or closed.
  maybeAutoOpenOnboarding(() => content.isConnected);

  // Teardown: stop the active section's timers/polls when the workflow page unmounts. The wizard
  // goes with its page, or the browser's back button would leave it lying over the chat.
  return () => { closeOnboarding(); if (typeof subCleanup === "function") { try { subCleanup(); } catch (e) { /* teardown */ } } };
}
