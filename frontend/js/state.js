// ===========================================================================
// state.js — session / account / catalog cache shared by every view, plus a
// tiny event bus so the shell can re-render when the session changes.
//
// Most views only need `meta` + `account`. The org chart, industry packs and the
// Fusion model list load lazily, the first time a view asks for them.
// ===========================================================================
import * as api from "./api.js";

export const state = {
  meta: null,            // /api/meta — product identity, currency, templates…
  account: null,         // /api/me account view (or null)
  agents: [],            // org chart (lazily loaded; name_cn drives the feed)
  industries: [],        // industry packs (wizard step 1)
  fusionModels: [],      // Fusion picker list (names + availability, no pricing)
  fusionModelCap: 5,     // models per Fusion turn, from the server (FUSION_MODEL_CAP)
  changelogHasNew: false, // drives the 更新日志 “新功能” badge
  usage: null,           // /api/usage — is this account recorded, was it asked, is it the owner
};

// Event bus: emits "account" (login/logout), "meta", "changelog", "usage", "place" (a page changed the address itself).
export const bus = new EventTarget();
export const emit = (name) => bus.dispatchEvent(new Event(name));

// ---- boot loaders -----------------------------------------------------------
export async function loadMeta() {
  try { state.meta = await api.getMeta(); } catch (e) { state.meta = null; }
  emit("meta");
}

export async function loadMe() {
  try {
    const data = await api.getMe();
    state.account = (data && data.customer) || null;
  } catch (e) {
    state.account = null;
  }
  emit("account");
}

export async function loadChangelogState() {
  try {
    const data = await api.getChangelogState();
    state.changelogHasNew = !!(data && data.has_new);
  } catch (e) {
    state.changelogHasNew = false;
  }
  emit("changelog");
}

export function setAccount(customer) {
  state.account = customer || null;
  usageAsked = null;
  setUsage(null);
  emit("account");
}

// 使用记录 of the account that is signed in; asked for once, whoever needs it first.
let usageAsked = null;
export function loadUsage() {
  const who = state.account;
  if (!who) return Promise.resolve(null);
  usageAsked = usageAsked || api.getUsage().catch(() => null).then((usage) => {
    if (state.account === who) setUsage(usage);
    return state.usage;
  });
  return usageAsked;
}

export function setUsage(usage) {
  state.usage = usage;
  emit("usage");
}

// ---- lazy catalogs ----------------------------------------------------------
export async function loadAgents(force = false) {
  if (state.agents.length && !force) return state.agents;
  try { state.agents = await api.getAgents(); } catch (e) { /* keep whatever we had */ }
  return state.agents;
}

export async function loadIndustries() {
  if (state.industries.length) return state.industries;
  try { state.industries = await api.getIndustries(); } catch (e) { /* optional */ }
  return state.industries;
}

// Fusion picker catalog (names + availability, never pricing). Sign-in required.
export async function loadFusionModels(force = false) {
  if (state.fusionModels.length && !force) return state.fusionModels;
  try {
    const data = await api.getFusionModels();
    state.fusionModels = (data && data.models) || [];
    if (data && typeof data.model_cap === "number") state.fusionModelCap = data.model_cap;
  } catch (e) { /* leave empty; the view shows a friendly message */ }
  return state.fusionModels;
}
export const fusionModelById = (id) => state.fusionModels.find((m) => m.id === id) || null;

