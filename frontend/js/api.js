// ===========================================================================
// api.js — every server call in one place (extracted from the old app.js).
// All helpers return parsed JSON and throw ApiError(message, status, data)
// on a non-2xx response, so views can show err.message directly.
// ===========================================================================

export class ApiError extends Error {
  constructor(message, status, data) {
    super(message);
    this.status = status;
    this.data = data || {};
  }
}

// storage.js, work.js and terms.js listen beside every page: "refused" (what stops the account stands
// on top of the page too), "started" (a piece of work, which may have to wait its turn) and "uploaded".
const tell = (what, detail) => {
  if (globalThis.dispatchEvent) globalThis.dispatchEvent(new CustomEvent(what, { detail }));
};

async function request(url, opts = {}) {
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON body */ }
  if (!res.ok) {
    const msg = (data && data.error) || `请求失败（${res.status}）`;
    if (data && data.code) tell("refused", data.code);
    throw new ApiError(msg, res.status, data);
  }
  if (opts.method === "POST" && data && data.job_id) tell("started", data.job_id);
  if (globalThis.FormData && opts.body instanceof FormData) tell("uploaded");
  return data;
}

const getJSON = (url) => request(url);
const postJSON = (url, body) => request(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body || {}),
});
const postForm = (url, formData) => request(url, { method: "POST", body: formData });
const patchJSON = (url, body) => request(url, {
  method: "PATCH",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body || {}),
});
const delJSON = (url) => request(url, { method: "DELETE" });

// ---- boot / catalog ---------------------------------------------------------
export const getMeta = () => getJSON("/api/meta");
export const getMe = () => getJSON("/api/me");
export const getCommerceWorkflows = () => getJSON("/api/workflows");
export const startCommerceWorkflow = (workflow, fields) => workflow.encoding === "json"
  ? postJSON(workflow.endpoint, Object.fromEntries(fields)) : postForm(workflow.endpoint, fields);
export const getCommerceWorkflowStatus = (workflow, jobId) =>
  getJSON(workflow.status.replace("{job_id}", encodeURIComponent(jobId)));
export const getAgents = () => getJSON("/api/agents");
export const getIndustries = () => getJSON("/api/industries");
export const getChangelogState = () => getJSON("/api/changelog/state");

// ---- 使用记录: the notice, the switch, the copy and the end of an account; /owner ---------------
export const getUsage = () => getJSON("/api/usage");
export const chooseUsage = (recording, place) => postJSON("/api/usage", { recording, place });
export const clearUsage = () => delJSON("/api/usage");
export const recordPage = (path) => postJSON("/api/usage/page", { path });
export const getMessages = () => getJSON("/api/messages");
export const writeMessage = (text, page, code) => postJSON("/api/messages", { text, page, code });
export const readMessages = () => postJSON("/api/messages/read");
export const getTerms = () => getJSON("/api/terms");
export const acceptTerms = (version) => postJSON("/api/terms", { version });
export const getOwnerTerms = () => getJSON("/api/owner/terms");
export const getWork = () => getJSON("/api/work");
export const getStorage = (look) => getJSON(`/api/storage${look ? "?look=1" : ""}`);
export const tidyStorage = () => postJSON("/api/storage/tidy");
export const exportURL = "/api/account/export";
export const deleteAccount = (password) => postJSON("/api/account/delete", { password });
export const getOwnerUsage = (days, account) =>
  getJSON(`/api/owner/usage?days=${days}${account ? `&account=${account}` : ""}`);
export const ownerCsvURL = (table, days) => `/api/owner/usage/csv?table=${table}&days=${days}`;

// ---- who may sign in: the one-time links of the owner, and what the owner does on /owner ---------
export const checkLink = (kind, token) => postJSON("/api/link", { kind, token });
export const acceptInvite = (payload) => postJSON("/api/invite", payload);
export const forgotPassword = (email) => postJSON("/api/forgot", { email });
export const resetByLink = (token, password) => postJSON("/api/reset-link", { token, password });
export const changePassword = (password, new_password) =>
  postJSON("/api/account/password", { password, new_password });
export const getOwnerAccounts = () => getJSON("/api/owner/accounts");
export const getOwnerHistory = (id) => getJSON(`/api/owner/history?account=${encodeURIComponent(id)}`);
export const getOwnerStorage = () => getJSON("/api/owner/storage");
export const setOwnerStorage = (id, gb) =>
  postJSON(`/api/owner/accounts/${encodeURIComponent(id)}/storage`, { gb });
export const inviteSeller = (email, byEmail = false) =>
  postJSON("/api/owner/invitations", { email, by_email: byEmail });
export const getOwnerProblems = () => getJSON("/api/owner/problems");
export const getOwnerMessages = () => getJSON("/api/owner/messages");
export const readOwnerMessages = (account) => postJSON("/api/owner/messages/read", { account });
export const translateMessage = (id) => postJSON("/api/owner/messages/translate", { id });
export const translateAnswer = (account, text) => postJSON("/api/owner/answers/translate", { account, text });
export const sendAnswer = (account, answer) => postJSON("/api/owner/answers", { account, ...answer });
export const sendTestMail = () => postJSON("/api/owner/mail/test");
export const withdrawInvite = (id) => delJSON(`/api/owner/invitations/${id}`);
export const makeResetLink = (id) => postJSON(`/api/owner/accounts/${encodeURIComponent(id)}/reset-link`);
export const setBlocked = (id, blocked) =>
  postJSON(`/api/owner/accounts/${encodeURIComponent(id)}/blocked`, { blocked });

// ---- auth -------------------------------------------------------------------
export const login = (email, password) => postJSON("/api/login", { email, password });
export const logout = () => postJSON("/api/logout");
export const logoutAll = () => postJSON("/api/logout-all");
export const signup = (payload) => postJSON("/api/signup", payload);
export const sendCode = (payload) => postJSON("/api/send-code", payload);
export const resetPassword = (payload) => postJSON("/api/reset-password", payload);

// ---- agent-team runs ----------------------------------------------------------
export const startRun = (formData) => postForm("/api/run", formData);
export const getJobStatus = (jobId) => getJSON(`/api/status/${encodeURIComponent(jobId)}`);

// ---- reports / feedback / learning loop --------------------------------------
export const getReports = () => getJSON("/api/reports");
export const getReport = (runId) => getJSON(`/api/reports/${encodeURIComponent(runId)}`);
export const sendFeedback = (payload) => postJSON("/api/feedback", payload);
export const saveFeedbackPreference = (id) => postJSON("/api/feedback/save-preference", { id });
export const confirmGlossaryTerms = (answers) => postJSON("/api/glossary/confirm", { answers });

// ---- 对账 / 平台结算核对 (settlement reconciliation) ---------------------------
export const getReconPlatforms = () => getJSON("/api/recon/platforms");
export const startRecon = (formData) => postForm("/api/recon/run", formData);
export const getReconResult = (runId) => getJSON(`/api/recon/result/${encodeURIComponent(runId)}`);
export const getReconHistory = () => getJSON("/api/recon/reports");
export const getReconExceptions = (params = {}) => {
  const q = new URLSearchParams(params).toString();
  return getJSON(`/api/recon/exceptions${q ? "?" + q : ""}`);
};
export const classifyReconException = (excId, label) =>
  postJSON(`/api/recon/exceptions/${encodeURIComponent(excId)}/classify`, { label });
export const reconLedgerUrl = (runId) => `/api/recon/ledger/${encodeURIComponent(runId)}`;

// 市场情报周报
export const getMarketIntelWatchlist = () => getJSON("/api/market-intel/watchlist");
export const saveMarketIntelWatchlist = (watchlist) =>
  postJSON("/api/market-intel/watchlist", watchlist);
export const startMarketIntel = () => postJSON("/api/market-intel/run", {});
export const getMarketIntelResult = (runId) =>
  getJSON(`/api/market-intel/result/${encodeURIComponent(runId)}`);
export const getMarketIntelHistory = () => getJSON("/api/market-intel/reports");
export const getMarketIntelDelivery = () => getJSON("/api/market-intel/delivery");
export const saveMarketIntelDelivery = (body) => postJSON("/api/market-intel/delivery", body);

// ---- 应收账款管理 + 催收 (AR aging + dunning) ----------------------------------
export const getArPacks = () => getJSON("/api/ar/packs");
export const startAr = (formData) => postForm("/api/ar/run", formData);
export const getArResult = (runId) => getJSON(`/api/ar/result/${encodeURIComponent(runId)}`);
export const getArHistory = () => getJSON("/api/ar/reports");
export const getArFlags = (params = {}) => {
  const q = new URLSearchParams(params).toString();
  return getJSON(`/api/ar/flags${q ? "?" + q : ""}`);
};
export const classifyArFlag = (flagId, label) =>
  postJSON(`/api/ar/flags/${encodeURIComponent(flagId)}/classify`, { label });
export const arLedgerUrl = (runId) => `/api/ar/ledger/${encodeURIComponent(runId)}`;
export const getArDunning = (params = {}) => {
  const q = new URLSearchParams(params).toString();
  return getJSON(`/api/ar/dunning${q ? "?" + q : ""}`);
};
export const editArDunning = (id, body) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/edit`, { body });
export const approveArDunning = (id) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/approve`, {});
export const dismissArDunning = (id) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/dismiss`, {});
export const reconcileArDunning = (id, received) =>
  postJSON(`/api/ar/dunning/${id}/reconcile`, { received });
export const sendArDunning = (id, payload) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/send`, payload);
export const markArDunningSent = (id, body) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/mark-sent`, { body });
export const undoArDunningSent = (id) =>
  postJSON(`/api/ar/dunning/${encodeURIComponent(id)}/undo-sent`, {});

// ---- 现金位置 / 资金跑道 (cash position + runway — the 跨境财务 capstone) -----------
export const getCashSettings = () => getJSON("/api/cash/settings");
export const saveCashSettings = (body) => postJSON("/api/cash/settings", body);
export const startCash = (body = {}) => postJSON("/api/cash/run", body);
export const getCashResult = (runId) =>
  getJSON(`/api/cash/result/${encodeURIComponent(runId)}`);
export const getCashHistory = () => getJSON("/api/cash/reports");
// Phase 2 — synchronous, deterministic solver + scenarios (no run, instant).
export const cashSolve = (body = {}) => postJSON("/api/cash/solve", body);
export const cashScenario = (levers = {}) => postJSON("/api/cash/scenario", { levers });

// ---- 跨境财务 (cross-border finance hub) — 贸易方式 settings --------------------
export const getCrossBorderSettings = () => getJSON("/api/cross-border/settings");
export const saveCrossBorderSettings = (payload) => postJSON("/api/cross-border/settings", payload);

// ---- 跨境财务 evidence engines (三流合一 / 退税 / 发票审核 / 无票免税) ------------
// One kind-parameterized surface; `kind` ∈ threeflow|rebate|invoice|vatexempt.
export const getCbConfig = (kind) => getJSON(`/api/crossborder/${encodeURIComponent(kind)}/config`);
export const startCb = (kind, formData) => postForm(`/api/crossborder/${encodeURIComponent(kind)}/run`, formData);
export const getCbResult = (kind, runId) =>
  getJSON(`/api/crossborder/${encodeURIComponent(kind)}/result/${encodeURIComponent(runId)}`);
export const getCbHistory = (kind) => getJSON(`/api/crossborder/${encodeURIComponent(kind)}/reports`);
export const getCbFlags = (kind, params = {}) => {
  const q = new URLSearchParams(params).toString();
  return getJSON(`/api/crossborder/${encodeURIComponent(kind)}/flags${q ? "?" + q : ""}`);
};
export const classifyCbFlag = (flagId, label) =>
  postJSON(`/api/crossborder/flags/${encodeURIComponent(flagId)}/classify`, { label });
export const scheduleCb = (kind, formData) =>
  postForm(`/api/crossborder/${encodeURIComponent(kind)}/schedule`, formData);

// ---- 今日 (the morning page: lasting items across uploads) ------------------------
// `since` is this browser's previous visit (ISO time), for "自上次查看以来".
export const getToday = (since) =>
  getJSON(`/api/today${since ? "?since=" + encodeURIComponent(since) : ""}`);
export const todayDecide = (itemId, action) =>
  postJSON(`/api/today/items/${encodeURIComponent(itemId)}/decide`, { action });
export const todaySnooze = (itemId, days) =>
  postJSON(`/api/today/items/${encodeURIComponent(itemId)}/snooze`, { days });
export const todayUndo = (itemId) =>
  postJSON(`/api/today/items/${encodeURIComponent(itemId)}/undo`);
export const todayHistory = (itemId) =>
  getJSON(`/api/today/history?item=${encodeURIComponent(itemId)}`);
export const todayConfirmHeld = (runId) =>
  postJSON(`/api/today/held/${encodeURIComponent(runId)}/confirm`);
export const todayRejectHeld = (runId) =>
  postJSON(`/api/today/held/${encodeURIComponent(runId)}/reject`);
// 今日晨报: the seller's setting {enabled, time, channels, next_run_at, last_deliveries, …}.
export const getTodayDigest = () => getJSON("/api/today/digest");
export const saveTodayDigest = (payload) => postJSON("/api/today/digest", payload);
// 自动收取文件: {enabled, folder, checking, waiting, problems, recent, …}.
export const getTodayPickup = () => getJSON("/api/today/pickup");
export const saveTodayPickup = (enabled) => postJSON("/api/today/pickup", { enabled });
export const checkTodayPickup = () => postJSON("/api/today/pickup/check");

// ---- 商品素材 (its list of products; Listing 改进 and 商品图片 are further down) --------
export const getStudio = () => getJSON("/api/studio");
export const addStudioProduct = (product) => postJSON("/api/studio/products", product);
const studioProduct = (p) => `/api/studio/products/${encodeURIComponent(p.platform)}/${encodeURIComponent(p.product_id)}`;
export const editStudioProduct = (p, product) => postJSON(studioProduct(p), product);
export const deleteStudioProduct = (p) => delJSON(studioProduct(p));

// ---- 获客 (product costs, and the most each product can spend to win an order) --------
// {platforms, currencies, stale_days, products: [{…costs, limit, tiktok}], actions}.
export const getAcquisition = () => getJSON("/api/acquisition");
export const saveAcqProduct = (id, product) =>
  postJSON(`/api/acquisition/products${id ? "/" + encodeURIComponent(id) : ""}`, product);
export const deleteAcqProduct = (id) =>
  delJSON(`/api/acquisition/products/${encodeURIComponent(id)}`);
export const saveAcqTiktok = (id, values) =>
  postJSON(`/api/acquisition/products/${encodeURIComponent(id)}/tiktok`, values);
export const importAcqProducts = (formData) => postForm("/api/acquisition/products/import", formData);
// 广告词清理: {verdicts, counts, terms, markets, blocked, handled, …}.
export const getAcqAds = () => getJSON("/api/acquisition/ads");
// Ad reports. The day each file was saved says how far its orders are complete: a file has no
// line for a day without clicks.
// The files and, for each, the day it was saved on this computer.
function datedFiles(files) {
  const form = new FormData();
  for (const file of files) {
    const saved = new Date(file.lastModified);
    form.append("files", file);
    form.append("saved_on", [saved.getFullYear(), saved.getMonth() + 1, saved.getDate()]
      .map((n) => String(n).padStart(2, "0")).join("-"));
  }
  return form;
}
export function importAcqAds(files, currency) {
  const form = datedFiles(files);
  form.append("currency", currency);
  return postForm("/api/acquisition/ads", form);
}
export const clearAcqAds = () => delJSON("/api/acquisition/ads");
export const saveAcqBrand = (words) => postJSON("/api/acquisition/ads/brand", { words });
export const getAcqTraffic = () => getJSON("/api/acquisition/traffic");
export const importAcqTraffic = (formData) => postForm("/api/acquisition/traffic", formData);
export const deleteAcqTraffic = (report) => delJSON(`/api/acquisition/traffic?${new URLSearchParams(report)}`);
const acqListing = (id, part = "") => `/api/acquisition/listing/${encodeURIComponent(id)}${part}`;
export const getAcqListings = () => getJSON("/api/acquisition/listing");
export const getAcqListing = (id) => getJSON(`/api/acquisition/listing?product=${encodeURIComponent(id)}`);
export const getAcqListingState = (id) => getJSON(`/api/acquisition/listing/state?product=${encodeURIComponent(id)}`);
export const saveAcqListing = (id, formData) => postForm(acqListing(id), formData);
export const deleteAcqListing = (id) => delJSON(acqListing(id));
export const draftAcqListing = (id) => postJSON(acqListing(id, "/draft"));
export const findAcqListingFacts = (id) => postJSON(acqListing(id, "/facts"));
export const saveAcqListingText = (id, text) => postJSON(acqListing(id, "/text"), text);
export const putAcqListingLive = (id) => postJSON(acqListing(id, "/live"));

const acqPictures = (p, tail = "") =>
  `/api/acquisition/pictures/${encodeURIComponent(p.platform)}/${encodeURIComponent(p.product_id)}${tail}`;
const acqPicturesGet = (what, p, more = {}) =>
  `/api/acquisition/pictures/${what}?${new URLSearchParams({ platform: p.platform, product_id: p.product_id, ...more })}`;
const acqPhoto = (p, id, tail = "") => acqPictures(p, `/photos/${encodeURIComponent(id)}${tail}`);
const oneFile = (name, file, filename) => { const f = new FormData(); f.append(name, file, filename); return f; };
export const getAcqPictureProducts = (platform) => getJSON(`/api/acquisition/pictures?platform=${encodeURIComponent(platform)}`);
export const getAcqPictures = (platform, id) => getJSON(acqPicturesGet("product", { platform, product_id: id }));
export const deleteAcqPictures = (p) => delJSON(acqPictures(p));
export const addAcqPhoto = (p, file) => postForm(acqPictures(p, "/photos"), oneFile("photo", file, file.name));
export const setAcqPhoto = (p, id, change) => postJSON(acqPhoto(p, id), change);
export const deleteAcqPhoto = (p, id) => delJSON(acqPhoto(p, id));
export const saveAcqOutline = (p, id, blob) => postForm(acqPhoto(p, id, "/outline"), oneFile("mask", blob, "outline.png"));
export const confirmAcqOutline = (p, id, ok) => postJSON(acqPhoto(p, id, "/outline"), { ok });
export const suggestAcqOutline = (p, id) => delJSON(acqPhoto(p, id, "/outline"));
export const saveAcqPictureDetails = (p, details) => postJSON(acqPictures(p, "/details"), details);
// Addresses for <img>. `stamp` changes with the picture, so a browser may keep an old one.
export const acqPhotoURL = (p, id, what, stamp = "") => acqPicturesGet("photo", p, { photo_id: id, what, v: stamp });
export const acqPictureURL = (p, store, at, stamp) => acqPicturesGet("picture", p, { store, at, v: stamp });
export async function getAcqPictureSet(p, store) {
  const res = await fetch(acqPicturesGet("package", p, { store }));
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new ApiError((data && data.error) || `请求失败（${res.status}）`, res.status, data);
  }
  return { blob: await res.blob(), name: `${p.product_id}-${store}.zip` };
}
// 商品视频. Every change returns the page of the product as it is afterwards.
const studioVideos = (p, tail = "") =>
  `/api/studio/videos/${encodeURIComponent(p.platform)}/${encodeURIComponent(p.product_id)}${tail}`;
const studioVideosGet = (what, p, more = {}) =>
  `/api/studio/videos/${what}?${new URLSearchParams({ platform: p.platform, product_id: p.product_id, ...more })}`;
export const getStudioVideoProducts = (platform) => getJSON(`/api/studio/videos?platform=${encodeURIComponent(platform)}`);
export const getStudioVideos = (p) => getJSON(studioVideosGet("product", p));
export const deleteStudioVideos = (p) => delJSON(studioVideos(p));
export const addStudioClip = (p, file) => postForm(studioVideos(p, "/clips"), oneFile("clip", file, file.name));
export const saveStudioClips = (p, clips) => postJSON(studioVideos(p, "/clips"), { clips });
export const deleteStudioClip = (p, id) => delJSON(studioVideos(p, `/clips/${encodeURIComponent(id)}`));
export const makeStudioVideo = (p, store) => postJSON(studioVideos(p, "/make"), { store });
export const studioClipURL = (p, id) => studioVideosGet("clip", p, { clip_id: id });
export const studioVideoURL = (p, store, stamp) => studioVideosGet("file", p, { store, v: stamp });
export const getAcqCreators = () => getJSON("/api/acquisition/creators");
export const importAcqCreators = (formData) => postForm("/api/acquisition/creators", formData);
export const clearAcqCreators = () => delJSON("/api/acquisition/creators");
export const saveAcqSamples = (values) => postJSON("/api/acquisition/creators/samples", values);
// 邀请与样品跟进: {today, waiting, over, quota, products, languages, rules, active}. Every change
// returns the card as it is afterwards.
const acqOutreach = (part = "") => `/api/acquisition/outreach${part}`;
export const getAcqOutreach = () => getJSON(acqOutreach());
export const getAcqOutreachState = () => getJSON(acqOutreach("/state"));
export const addAcqOutreach = (values) => postJSON(acqOutreach(), values);
export const saveAcqFacts = (values) => postJSON(acqOutreach("/facts"), values);
export const saveAcqQuota = (quota) => postJSON(acqOutreach("/quota"), { quota });
export const draftAcqMessage = (id) => postJSON(acqOutreach(`/${id}/draft`));
export const saveAcqMessage = (id, text) => postJSON(acqOutreach(`/${id}/text`), { text });
export const markAcqSent = (id) => postJSON(acqOutreach(`/${id}/sent`));
export const unmarkAcqSent = (id) => delJSON(acqOutreach(`/${id}/sent`));
export const moveAcqCreator = (id, values) => postJSON(acqOutreach(`/${id}`), values);
export const deleteAcqCreator = (id) => delJSON(acqOutreach(`/${id}`));
export const decideAcqActions = (keys, decision) => postJSON("/api/acquisition/actions", { keys, decision });
export const undoAcqAction = (id) => delJSON(`/api/acquisition/actions/${encodeURIComponent(id)}`);
// 发现新品: {currency, min_clicks, candidates: [{…what was typed, check: {answer, reason, prices, stake}}]}.
export const getDiscover = () => getJSON("/api/acquisition/discover");
export const saveCandidate = (id, values) =>
  postJSON(`/api/acquisition/discover${id ? "/" + encodeURIComponent(id) : ""}`, values);
export const answerRules = (id, answers) =>
  postJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/rules`, { answers });
export const searchRecalls = (id, word) =>
  postJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/recalls`, { word });
export const importMarket = (id, formData) =>
  postForm(`/api/acquisition/discover/${encodeURIComponent(id)}/market`, formData);
export const clearMarket = (id) => delJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/market`);
export const startTest = (id, test) =>
  postJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/test`, test);
export const clearTest = (id) => delJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/test`);
export const handOver = (id) => postJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/costs`, {});
export const saveLaunches = (id, numbers) =>
  postJSON(`/api/acquisition/discover/${encodeURIComponent(id)}/launches`, numbers);
const ideas = (id, part = "") => `/api/acquisition/discover/ideas/${encodeURIComponent(id)}${part}`;
export const getIdeas = () => getJSON("/api/acquisition/discover/ideas");
export const saveIdeas = (formData) => postForm("/api/acquisition/discover/ideas", formData);
export const saveIdeasSettings = (body) => postJSON("/api/acquisition/discover/ideas/settings", body);
export const getIdeasState = (id) => getJSON(`/api/acquisition/discover/ideas/state?list=${encodeURIComponent(id)}`);
export const sortIdeas = (id) => postJSON(ideas(id, "/sort"), {});
export const importIdeasTrends = (id, formData) => postForm(ideas(id, "/trends"), formData);
export const changeIdea = (id, body) => postJSON(ideas(id, "/word"), body);
export const deleteIdeas = (id) => delJSON(ideas(id));
export const importCandidateTrends = (id, formData) =>
  postForm(`/api/acquisition/discover/${encodeURIComponent(id)}/trends`, formData);
export const deleteCandidate = (id) => delJSON(`/api/acquisition/discover/${encodeURIComponent(id)}`);

// ---- Fusion chat (sign-in required) ---------------------------------------------
export const getFusionModels = () => getJSON("/api/fusion/models");
export const fusionChat = (payload) => postJSON("/api/fusion/chat", payload);
// Sign-in-required Fusion conversation memory (account-owned, encrypted at rest).
export const getFusionConversations = () => getJSON("/api/fusion/conversations");
export const getFusionConversation = (id) => getJSON(`/api/fusion/conversations/${id}`);
export const createFusionConversation = (body) => postJSON("/api/fusion/conversations", body || {});
export const renameFusionConversation = (id, title) =>
  patchJSON(`/api/fusion/conversations/${id}`, { title });
export const pinFusionConversation = (id, pinned) =>
  patchJSON(`/api/fusion/conversations/${id}`, { is_pinned: pinned });
export const getFusionPersonas = () => getJSON("/api/fusion/personas");
export const setFusionPersona = (id, systemPrompt) =>
  patchJSON(`/api/fusion/conversations/${id}`, { system_prompt: systemPrompt });
export const deleteFusionConversation = (id) => delJSON(`/api/fusion/conversations/${id}`);
// R6 hand-off — seed the report team from a conversation; returns {job_id, run_id}.
export const fusionConversationHandoff = (id) =>
  postJSON(`/api/fusion/conversations/${id}/handoff`, {});
export const attachFusionFile = (conversationId, file) => {
  const fd = new FormData();
  fd.append("file", file);
  return postForm(`/api/fusion/conversations/${conversationId}/attach`, fd);
};

// ---- 企业大脑 (company brain) ---------------------------------------------------
const expPath = "/api/company-brain/experience";
export const getExperience = () => getJSON(expPath);
export const updateExperience = (body) => postJSON(expPath, body);
export const forgetExperience = (body) => request(expPath, { method: "DELETE",
  headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
export const getBrainSummary = () => getJSON("/api/company-brain/summary");
export const getBrainProfile = () => getJSON("/api/company-brain/profile");
export const saveBrainProfile = (payload) => postJSON("/api/company-brain/profile", payload);
export const getBrainGlossary = () => getJSON("/api/company-brain/glossary");
export const addGlossaryTerm = (term, definition) =>
  postJSON("/api/company-brain/glossary", { term, definition });
export const updateGlossaryTerm = (id, term, definition) =>
  postJSON("/api/company-brain/glossary/update", { id, term, definition });
export const deleteGlossaryTerm = (id) => postJSON("/api/company-brain/glossary/delete", { id });
export const getBrainPreferences = () => getJSON("/api/company-brain/preferences");
export const addBrainPreference = (instruction) =>
  postJSON("/api/company-brain/preferences", { instruction });
export const toggleBrainPreference = (id, active) =>
  postJSON("/api/company-brain/preferences/toggle", { id, active });
export const deleteBrainPreference = (id) =>
  postJSON("/api/company-brain/preferences/delete", { id });
export const getBrainBranding = () => getJSON("/api/company-brain/branding");
export const saveBrainBranding = (formData) => postForm("/api/company-brain/branding", formData);
export const estimateBrainImport = (formData) =>
  postForm("/api/company-brain/import/estimate", formData);
export const startBrainImport = (formData) => postForm("/api/company-brain/import", formData);
export const getBrainImport = (jobId) =>
  getJSON(`/api/company-brain/import/${encodeURIComponent(jobId)}`);
export const retryBrainImport = (jobId) =>
  postJSON(`/api/company-brain/import/${encodeURIComponent(jobId)}/retry`, {});

// ---- 定时任务 (scheduled jobs) ---------------------------------------------------
export const getScheduledJobs = () => getJSON("/api/scheduled-jobs");
export const createScheduledJob = (payload) => postJSON("/api/scheduled-jobs", payload);
export const updateScheduledJob = (payload) => postJSON("/api/scheduled-jobs/update", payload);
export const deleteScheduledJob = (id) => postJSON("/api/scheduled-jobs/delete", { id });

// ---- 送达渠道 + 数据收件箱 (Phase 5 / B5) ------------------------------------------
export const deliveryTest = (channel) => postJSON("/api/delivery/test", { channel });
export const getUploadsLatest = () => getJSON("/api/uploads/latest");
export const modifyUploads = (formData) => postForm("/api/uploads", formData);
export const removeUploads = (names) => postJSON("/api/uploads", { remove: names });

// ---- onboarding wizard -----------------------------------------------------------
export const onboardingState = () => getJSON("/api/onboarding/state");
export const onboardingStart = () => postJSON("/api/onboarding/start");
export const onboardingSkip = (step) => postJSON("/api/onboarding/skip", { step });
export const onboardingCompany = (payload) => postJSON("/api/onboarding/company", payload);
export const onboardingUpload = (formData) => postForm("/api/onboarding/upload", formData);
export const onboardingDemoData = () => postJSON("/api/onboarding/demo-data");
export const onboardingKpiConfirm = (kpiMappings) =>
  postJSON("/api/onboarding/kpi-confirm", { kpi_mappings: kpiMappings });
export const onboardingGenerate = () => postJSON("/api/onboarding/generate");
export const onboardingSchedule = (channels) => postJSON("/api/onboarding/schedule", { channels });

// ---- 聊天 -----------------------------------------------------------------------
// `start` of the first is the list of a new seller, or null.
// A chat is {id, turns: [{question, state, answer, …}], answered, today, writing}.
export const getChatHome = () => getJSON("/api/chat");
export const putAwayFirstSteps = () => delJSON("/api/chat/start");
export const getChat = (id) => getJSON(`/api/chat/${encodeURIComponent(id)}`);
export const askChat = (question, chat) => postJSON("/api/chat/ask", { question, chat });
// The chat, or {ask: {key, text, lines, options, dates}}: the files come again with the answer.
export function sendChatFiles(files, answers, chat) {
  const form = datedFiles(files);
  form.append("answers", JSON.stringify(answers));
  if (chat) form.append("chat", chat);
  return postForm("/api/chat/files", form);
}
export const askReady = (topic, chat) => postJSON("/api/chat/ready", { topic, chat });
export const deleteChat = (id) => delJSON(`/api/chat/${encodeURIComponent(id)}`);

// ---- 代理: a goal is {id, goal, state, plan, steps, ask, report, …}; agent.js hears of every one --------
const ofGoal = async (answer) => { const goal = await answer; tell("agent", goal); return goal; };
const goalURL = (id, what = "") => `/api/agent/goals/${encodeURIComponent(id)}${what}`;
export const getAgent = () => getJSON("/api/agent");
export const setAgent = (settings) => postJSON("/api/agent/settings", settings);
// What the seller said: a goal, "停", or the answer to the question on the screen ({ask, mark}).
export const sayToAgent = (text, question = {}) => ofGoal(postJSON("/api/agent/goals", { text, ...question }));
export const getGoal = (id) => ofGoal(getJSON(goalURL(id)));
export const answerGoal = (id, answer) => ofGoal(postJSON(goalURL(id, "/answer"), answer));
export const stopGoal = (id) => ofGoal(postJSON(goalURL(id, "/stop")));
export const pauseGoal = (id, things) => ofGoal(postJSON(goalURL(id, "/pause"), { things }));
export const goOnGoal = (id) => ofGoal(postJSON(goalURL(id, "/go-on")));
export const undoGoalStep = (id, n) => ofGoal(postJSON(goalURL(id, `/steps/${encodeURIComponent(n)}/undo`)));
export const deleteGoal = (id) => delJSON(goalURL(id));

// ---- 模型密钥 (the account's own API keys; they go in and never come back) --------
const modelKey = (provider, part = "") => `/api/model-keys/${encodeURIComponent(provider)}${part}`;
export const getModelKeys = () => getJSON("/api/model-keys");
export const saveModelKey = (provider, fields) => postJSON(modelKey(provider), fields);
export const checkModelKey = (provider) => postJSON(modelKey(provider, "/check"));
export const deleteModelKey = (provider) => delJSON(modelKey(provider));
