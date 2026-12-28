/* Ration Card Biometric Cross-Check — frontend flow */
const $ = (id) => document.getElementById(id);
const els = {
  numbers: $("numbers"), file: $("fileInput"), count: $("countLabel"),
  start: $("startBtn"), exportBtn: $("exportBtn"), exportXlsxBtn: $("exportXlsxBtn"),
  batchWrap: $("batchProgressWrap"), batchBar: $("batchBar"), batchStatus: $("batchStatus"),
  batchSpinner: $("batchSpinner"), firstCardNote: $("firstCardNote"),
  inputCard: $("inputCard"),
  error: $("errorBox"), captchaCard: $("captchaCard"), captchaImg: $("captchaImg"),
  captchaInput: $("captchaInput"), captchaBtn: $("captchaBtn"), refreshBtn: $("refreshBtn"),
  skipBtn: $("skipBtn"), currentRc: $("currentRc"), progressLabel: $("progressLabel"),
  attemptsLabel: $("attemptsLabel"), progressBar: $("progressBar"), captchaMsg: $("captchaMsg"),
  resultsCard: $("resultsCard"), results: $("results"), stats: $("stats"),
  autoTextRow: $("autoTextRow"), autoCaptcha: $("autoCaptcha"), ocrState: $("ocrState"),
  modeHint: $("modeHint"),
  resultSearch: $("resultSearch"), searchClear: $("searchClearBtn"),
  printBtn: $("printBtn"), resultCount: $("resultCount"),
};
let jobId = null;
let results = [];
let pollTimer = null;
let verdictFilter = "ALL";
let searchText = "";
const VERDICT_ORDER = ["SUCCESS", "PARTIAL", "NOT_DONE", "NO_TRANSACTION", "FAILED", "MANUAL_CHECK", "NOT_FOUND"];
const VERDICT_LABELS = {
  SUCCESS: "Biometric Success", PARTIAL: "Partial", NOT_DONE: "Not Done", NO_TRANSACTION: "No Transaction",
  FAILED: "Auth Failed", MANUAL_CHECK: "Check Manually", NOT_FOUND: "Not Found",
};

function extractNumbers(text) {
  const found = text.match(/\d{8,}/g) || [];
  return [...new Set(found)];
}
function refreshCount() {
  const n = extractNumbers(els.numbers.value).length;
  els.count.textContent = n ? `${n} number(s) ready` : "";
}
els.numbers.addEventListener("input", refreshCount);
els.file.addEventListener("change", () => {
  const f = els.file.files[0];
  els.file.value = ""; // allow re-uploading the same file later
  if (f) uploadWholeFile(f);
});
// Drag & drop a whole file anywhere on the input card.
["dragenter", "dragover"].forEach((ev) => els.inputCard.addEventListener(ev, (e) => {
  e.preventDefault(); els.inputCard.classList.add("drag-over");
}));
["dragleave", "drop"].forEach((ev) => els.inputCard.addEventListener(ev, (e) => {
  e.preventDefault(); els.inputCard.classList.remove("drag-over");
}));
els.inputCard.addEventListener("drop", (e) => {
  const f = e.dataTransfer.files && e.dataTransfer.files[0];
  if (f) uploadWholeFile(f);
});
const MODE_HINTS = {
  manual: "Manual: each card opens the portal captcha here — type it and submit. Best for one or a few cards.",
  random: "Auto: the whole list is checked in the background against the live portal. Failed cards are marked Check Manually and the batch continues.",
  ocr: "Auto OCR: captcha images are read automatically for every card in the background.",
  text: "Auto text: submits the fixed captcha text below for every card (1234 = random 6-digit per card).",
};
function syncModeUI() {
  const mode = document.querySelector('input[name="mode"]:checked').value;
  els.autoTextRow.hidden = !(mode === "text");
  if (els.modeHint) els.modeHint.textContent = MODE_HINTS[mode] || "";
}
document.querySelectorAll('input[name="mode"]').forEach((r) =>
  r.addEventListener("change", syncModeUI)
);
syncModeUI();

/* Mobile hamburger menu (visible at <=1100px, where the inline nav hides) */
const menuBtn = $("menuBtn"), mobileMenu = $("mobileMenu");
function setMenu(open) {
  if (!menuBtn || !mobileMenu) return;
  mobileMenu.hidden = !open;
  menuBtn.classList.toggle("open", open);
  menuBtn.setAttribute("aria-expanded", String(open));
  menuBtn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
}
if (menuBtn && mobileMenu) {
  menuBtn.addEventListener("click", () => setMenu(mobileMenu.hidden));
  mobileMenu.addEventListener("click", (e) => { if (e.target.closest("a")) setMenu(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") setMenu(false); });
  const mq = window.matchMedia("(max-width: 1100px)");
  if (mq.addEventListener) mq.addEventListener("change", (e) => { if (!e.matches) setMenu(false); });
}
function renderNetBanner(h) {
  const banner = document.getElementById("netBanner");
  if (!banner) return;
  if (window.matchMedia("(max-width: 880px)").matches) { banner.hidden = true; return; }
  if (h.epos_reachable === false) {
    banner.hidden = false;
    banner.className = "netbanner";
    banner.innerHTML =
      "<strong>NIC site did not answer this machine right now</strong> " +
      `(probe: ${escapeHtml(h.epos_probe || "failed")}). ${escapeHtml(h.epos_hint || "")} ` +
      (window.matchMedia("(max-width: 880px)").matches
        ? ""
        : '<button type="button" class="ghost sitehealth-trigger" style="padding:4px 10px">Check service</button>');
    const btn = banner.querySelector(".sitehealth-trigger");
    if (btn) btn.addEventListener("click", runSiteHealth);
  } else if (h.epos_reachable === true) {
    banner.hidden = false;
    banner.className = "netbanner ok";
    banner.innerHTML = "✓ This machine can reach <strong>epos.jk.gov.in</strong> — live checking will work here.";
  }
}
function loadHealth(fresh) {
  return fetch(`/api/health${fresh ? "?fresh=1" : ""}`).then((r) => r.json()).then((h) => {
    els.ocrState.textContent = h.ocr_available ? "installed ✓" : "not installed (see README)";
    renderNetBanner(h);
  }).catch(() => { els.ocrState.textContent = "unknown"; });
}
loadHealth(false);

/* ---- NIC site health (step-by-step diagnostic button) ---- */
let lastHealthReport = "";
async function runSiteHealth() {
  const panel = $("healthPanel"), verdictEl = $("healthVerdict"),
    stepsEl = $("healthSteps"), guidanceEl = $("healthGuidance"),
    btn = $("siteHealthBtn"), copyBtn = $("copyHealthBtn");
  panel.hidden = false;
  panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  btn.disabled = true;
  const oldLabel = btn.textContent;
  btn.textContent = "Checking… (up to ~30s if portal is slow)";
  verdictEl.innerHTML = "Checking portal step by step: DNS → connection → page → form → captcha…";
  stepsEl.innerHTML = "";
  guidanceEl.textContent = "";
  copyBtn.hidden = true;
  try {
    const resp = await fetch("/api/site-health");
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Health check failed (${resp.status})`);
    lastHealthReport = data.report || "";
    const badgeCls = data.verdict === "HEALTHY" ? "SUCCESS"
      : (data.verdict === "DEGRADED" ? "MANUAL_CHECK" : "FAILED");
    verdictEl.innerHTML = `<span class="badge ${badgeCls}" style="margin:0">${escapeHtml(data.verdict_label || data.verdict || "")}</span>`;
    const icons = { ok: '<span class="ok">✓</span>', fail: '<span class="bad">✗</span>',
      warn: '<span class="mid">⚠</span>', skip: '<span class="muted">–</span>' };
    stepsEl.innerHTML = (data.steps || []).map((s) =>
      `<li>${icons[s.status] || ""} <strong>${escapeHtml(s.name)}</strong> — ${escapeHtml(s.detail)} <span class="ms">(${s.ms}ms)</span></li>`
    ).join("");
    guidanceEl.textContent = data.guidance || "";
    copyBtn.hidden = false;
    if (data.verdict === "HEALTHY") renderNetBanner({ epos_reachable: true });
  } catch (e) {
    verdictEl.textContent = "Health check could not finish: " + e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = oldLabel;
  }
}
$("siteHealthBtn").addEventListener("click", runSiteHealth);
$("copyHealthBtn").addEventListener("click", async () => {
  const btn = $("copyHealthBtn");
  try {
    await navigator.clipboard.writeText(lastHealthReport);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = lastHealthReport;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  btn.textContent = "Copied ✓";
  setTimeout(() => { btn.textContent = "Copy report"; }, 2000);
});

function showError(msg) {
  if (!msg) { els.error.hidden = true; return; }
  els.error.textContent = msg; els.error.hidden = false;
}
function setBusy(busy) {
  els.start.disabled = busy;
  els.start.textContent = busy ? "Checking…" : "Start check";
}

async function postJson(url, body) {
  const resp = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `Request failed (${resp.status})`);
  if (data.error) throw new Error(data.error);
  return data;
}

function verdictFromResult(r) { return r.verdict || "MANUAL_CHECK"; }

function statusCell(c) {
  if (c.status === "FULL") return '<span class="ok">✓ Full</span>';
  if (c.status === "SHORT") return `<span class="mid">⚠ Short by ${c.shortfall} kg</span>`;
  if (c.status === "MISSING") return '<span class="bad">✗ Not lifted</span>';
  if (c.status === "NOT_ENTITLED") return '<span class="muted">— No entitlement</span>';
  if (c.status === "AVAILED_NO_ENTITLEMENT") return '<span class="mid">Availed (no entitlement row)</span>';
  return c.status;
}

function txnTables(r) {
  const txns = r.transactions || [];
  const auths = r.authentications || [];
  let h = "";
  if (txns.length) {
    const rows = txns.map((t) => {
      const comms = Object.entries(t.commodities || {})
        .map(([k, v]) => `${k} ${v}`).join(", ") || "-";
      return `<tr><td>${escapeHtml(t.member || "-")}</td><td>${escapeHtml(t.avail_date || "-")}</td><td>${escapeHtml(t.avail_type || "-")}</td><td>${escapeHtml(t.availed_fps || "-")}</td><td>${escapeHtml(comms)}</td></tr>`;
    }).join("");
    h += `<div class="tablewrap"><table class="commodities"><tr><th>Member</th><th>Date</th><th>Type</th><th>FPS</th><th>Availed</th></tr>${rows}</table></div>`;
  }
  if (auths.length) {
    const rows = auths.map((a) =>
      `<tr><td>${escapeHtml(a.member || "-")}</td><td>${escapeHtml(a.date || "-")}</td><td>${escapeHtml(a.auth_type || "-")}</td><td>${escapeHtml(((a.error_code || "") + " " + (a.error_desc || "")).trim() || "-")}</td></tr>`
    ).join("");
    h += `<div class="tablewrap"><table class="commodities"><tr><th>Member</th><th>Date</th><th>Type</th><th>Result</th></tr>${rows}</table></div>`;
  }
  return h;
}
function authLine(r, authCls) {
  const dot = `<span class="${authCls}">●</span> ${escapeHtml(r.auth_detail || "")}`;
  const tables = txnTables(r);
  if (!tables) return `<p class="authline">${dot}</p>`;
  return `<details class="txn-details"><summary class="authline">${dot} <span class="tap-hint">(tap for transaction details)</span></summary>${tables}</details>`;
}
function resultCard(r) {
  const v = verdictFromResult(r);
  const meta = [r.district, r.taluk, r.fps_id ? `FPS ${r.fps_id}` : "", r.scheme]
    .filter(Boolean).join(" · ");
  const authCls = r.auth_status === "SUCCESS" ? "ok" : (r.auth_status === "FAILED" ? "bad" : "mid");
  const memberList = (r.members || []).map((m) =>
    `<li>${escapeHtml(m.name)} <span class="muted">(${escapeHtml(m.member_id || "")}, ${escapeHtml(m.gender || "")}, ${escapeHtml(m.verification_status || "")})</span></li>`
  ).join("");
  const commRows = (r.commodities || []).map((c) => `<tr>
      <td>${escapeHtml(c.name)}${c.expected_by_rule ? "" : ' <span class="muted">(extra)</span>'}</td>
      <td class="num">${c.entitled ?? "-"}</td><td class="num">${c.availed ?? 0}</td>
      <td>${statusCell(c)}</td></tr>`).join("");
  return `<article class="result ${v}">
    <div class="head">
      <div class="head-main">
        <span class="rc">${escapeHtml(r.rc_number || "")}</span>
        <span class="meta">${escapeHtml(meta)} · ${r.member_count || 0} member(s)</span>
      </div>
      <span class="badge ${v}">${escapeHtml(VERDICT_LABELS[v] || r.verdict_label || v)}</span>
    </div>
    <div class="body">
      <p class="summary"><strong>${escapeHtml(r.summary || "")}</strong></p>
      ${authLine(r, authCls)}
      ${columnLine(r)}
      <div class="verdict-change"><label>Change status (saved on this device)
        <select class="verdict-select" data-rc="${escapeHtml(r.rc_number || "")}">
          <option value="">Auto (portal result)</option>
          ${VERDICT_ORDER.map((v) => `<option value="${v}"${r.manual_override && r.verdict === v ? " selected" : ""}>${VERDICT_LABELS[v]}</option>`).join("")}
        </select></label></div>
      ${commRows ? `<div class="tablewrap"><table class="commodities"><tr><th>Commodity</th><th class="num">Entitled (kg)</th><th class="num">Availed (kg)</th><th>Status</th></tr>${commRows}</table></div>` : ""}
      <details><summary>Member &amp; rule details (${escapeHtml(r.household_rule || "")})</summary>
        ${memberList ? `<ol class="members">${memberList}</ol>` : '<p class="hint">No member rows returned.</p>'}
      </details>
    </div></article>`;
}

function columnLine(r) {
  if (!r.column_status) return "";
  const expected = (r.expected_commodities || []).join(", ");
  const n = r.member_count || 0;
  if (r.column_status === "OK") {
    return `<p class="authline"><span class="ok">✓ Columns OK</span> — ${n} member(s): ${escapeHtml(expected)} (${(r.present_columns || []).length}/${(r.expected_commodities || []).length})</p>`;
  }
  if (r.column_status === "MISSING") {
    // Only call it NOT DONE when that is the verdict (a No Transaction
    // card can also be missing columns - it is not a column failure).
    if (r.verdict !== "NOT_DONE") return "";
    return `<p class="authline"><span class="bad">✗ NOT DONE — column check failed</span> — ${n} member(s) need: ${escapeHtml(expected)}. Missing: ${escapeHtml((r.missing_columns || []).join(", "))}</p>`;
  }
  return `<p class="authline"><span class="mid">⚠ Column mismatch</span> — ${n} member(s) should have exactly: ${escapeHtml(expected)}. Extra: ${escapeHtml((r.extra_columns || []).join(", "))}</p>`;
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (ch) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

const OVERRIDE_KEY = "fps-epos-register:verdict-overrides:v1";
function currentMonthKey() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}
function loadOverrides() {
  try { return JSON.parse(localStorage.getItem(OVERRIDE_KEY) || "{}"); }
  catch (e) { return {}; }
}
function saveOverrides(m) {
  try { localStorage.setItem(OVERRIDE_KEY, JSON.stringify(m)); } catch (e) {}
}
function withOverride(r) {
  const o = loadOverrides()[r.rc_number];
  if (o && o.m === currentMonthKey() && o.v && o.v !== r.verdict) {
    return { ...r, verdict: o.v, verdict_label: VERDICT_LABELS[o.v] || o.v,
             summary: (r.summary || "") + " (Status changed manually by shop.)",
             manual_override: true };
  }
  return r;
}
function overrideQuery() {
  const map = {};
  const all = loadOverrides();
  Object.entries(all).forEach(([rc, o]) => {
    if (o && o.m === currentMonthKey() && o.v) map[rc] = o.v;
  });
  return Object.keys(map).length
    ? `&overrides=${encodeURIComponent(JSON.stringify(map))}` : "";
}
function visibleResults(rowsList) {
  return (rowsList || results).filter((r) => {
    if (verdictFilter !== "ALL" && verdictFromResult(r) !== verdictFilter) return false;
    if (!searchText) return true;
    const q = searchText;
    if ((r.rc_number || "").toLowerCase().includes(q)) return true;
    if ((r.scheme || "").toLowerCase().includes(q)) return true;
    return (r.members || []).some((m) => (m.name || "").toLowerCase().includes(q));
  });
}
function resetFilters() {
  verdictFilter = "ALL"; searchText = "";
  if (els.resultSearch) els.resultSearch.value = "";
  if (els.searchClear) els.searchClear.hidden = true;
}
function renderResults() {
  els.resultsCard.hidden = results.length === 0 && !pollTimer;
  els.exportBtn.disabled = !jobId;
  if (els.exportXlsxBtn) els.exportXlsxBtn.disabled = !jobId;
  document.querySelectorAll(".dl-filter").forEach((b) => { b.disabled = !jobId; });
  if (!results.length) return;
  const rows = results.map(withOverride);
  const counts = {};
  rows.forEach((r) => { const v = verdictFromResult(r); counts[v] = (counts[v] || 0) + 1; });
  els.stats.innerHTML =
    `<button type="button" class="chip ${verdictFilter === "ALL" ? "active" : ""}" data-filter="ALL">All cards <b>${results.length}</b></button>` +
    VERDICT_ORDER.filter((v) => counts[v]).map((v) =>
      `<button type="button" class="chip ${v} ${verdictFilter === v ? "active" : ""}" data-filter="${v}">${VERDICT_LABELS[v]} <b>${counts[v]}</b></button>`).join("");
  const visible = visibleResults(rows);
  els.results.innerHTML = visible.length
    ? visible.map(resultCard).join("")
    : '<p class="empty">No cards match this filter.</p>';
  if (els.resultCount) {
    els.resultCount.textContent = (verdictFilter !== "ALL" || searchText)
      ? `Showing ${visible.length} of ${results.length} card(s)` : "";
  }
}

els.stats.addEventListener("click", (e) => {
  const b = e.target.closest("[data-filter]");
  if (!b) return;
  verdictFilter = b.dataset.filter || "ALL";
  renderResults();
});
if (els.resultSearch) {
  els.resultSearch.addEventListener("input", () => {
    searchText = els.resultSearch.value.trim().toLowerCase();
    if (els.searchClear) els.searchClear.hidden = !els.resultSearch.value;
    renderResults();
  });
}
if (els.searchClear) {
  els.searchClear.addEventListener("click", () => {
    els.resultSearch.value = "";
    searchText = "";
    els.searchClear.hidden = true;
    els.resultSearch.focus();
    renderResults();
  });
}
if (els.printBtn) els.printBtn.addEventListener("click", () => window.print());
els.results.addEventListener("change", (e) => {
  const sel = e.target.closest(".verdict-select");
  if (!sel) return;
  const rc = sel.dataset.rc;
  const overrides = loadOverrides();
  if (!sel.value) delete overrides[rc];
  else overrides[rc] = { v: sel.value, m: currentMonthKey() };
  saveOverrides(overrides);
  renderResults();
});

function showCaptchaStep(data) {
  els.captchaCard.hidden = false;
  els.currentRc.textContent = data.current_rc || "";
  els.captchaImg.src = data.captcha_image || "";
  els.captchaInput.value = "";
  els.progressLabel.textContent = `Number ${data.index + 1} of ${data.total}`;
  els.attemptsLabel.textContent = data.attempts ? `(${data.attempts} wrong try)` : "";
  els.captchaMsg.textContent = data.message || "";
  els.progressBar.style.width = `${(data.index / Math.max(data.total, 1)) * 100}%`;
  els.captchaInput.focus();
  els.captchaCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function finishRun(finalResults) {
  if (Array.isArray(finalResults)) results = finalResults;
  if (els.batchSpinner) els.batchSpinner.hidden = true;
  if (els.firstCardNote) els.firstCardNote.hidden = true;
  els.batchWrap.hidden = true;
  els.captchaCard.hidden = true;
  els.progressBar.style.width = "100%";
  renderResults();
  els.resultsCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ---- Whole-file batch runs (background polling) ---- */
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}
function updateBatch(doneCount, total, status, currentRc) {
  els.batchWrap.hidden = false;
  if (els.batchSpinner) els.batchSpinner.hidden = false;
  els.resultsCard.hidden = false;
  els.batchBar.style.width = `${total ? (doneCount / total) * 100 : 0}%`;
  if (els.firstCardNote) els.firstCardNote.hidden = doneCount !== 0;
  let extra = "";
  if (currentRc) extra = ` Now checking ${currentRc}…`;
  els.batchStatus.textContent =
    `Checking ${doneCount} of ${total} card(s)… (${status}).${extra} ` +
    "Results appear as they complete. You can leave this tab open; export the finished list from the controls panel.";
}
function startPolling() {
  stopPolling();
  els.captchaCard.hidden = true;
  const tick = async () => {
    try {
      const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `Status check failed (${resp.status})`);
      if (Array.isArray(data.results)) results = data.results;
      updateBatch(data.done_count || 0, data.total || 0, data.status || "", data.current_rc || "");
      renderResults();
      if (data.status === "done") {
        stopPolling(); setBusy(false);
        els.batchStatus.textContent = `Done — checked ${data.done_count} of ${data.total} card(s). Export the finished list from the controls panel.`;
        finishRun(results);
        els.batchWrap.hidden = false;
      } else if (data.status === "error") {
        stopPolling(); setBusy(false);
        if (els.batchSpinner) els.batchSpinner.hidden = true;
        showError(data.error || "Batch check failed.");
        els.batchStatus.textContent = `Stopped with error after ${data.done_count} of ${data.total} card(s). Download the partial result file if shown.`;
      }
    } catch (e) {
      stopPolling(); setBusy(false); showError(e.message);
    }
  };
  tick();
  pollTimer = setInterval(tick, 2000);
}

/* Upload a whole file: server extracts RC numbers, then (in Auto
   Text / Auto OCR mode) checks the whole list in the background. */
async function uploadWholeFile(file) {
  showError(""); stopPolling(); resetFilters();
  results = []; jobId = null; renderResults();
  els.captchaCard.hidden = true; els.batchWrap.hidden = true;
  const mode = document.querySelector('input[name="mode"]:checked').value;
  setBusy(true);
  els.count.textContent = `Reading ${file.name}… extracting ration card numbers…`;
  try {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("mode", mode);
    fd.append("captcha_text", els.autoCaptcha.value.trim() || "1234");
    const resp = await fetch("/api/upload", { method: "POST", body: fd });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Upload failed (${resp.status})`);
    els.numbers.value = (data.numbers || []).join("\n");
    refreshCount();
    const namesNote = data.with_names ? `, ${data.with_names} with family-head names` : "";
    els.count.textContent =
      `✓ Extracted ${data.count} RC number(s) from ${data.file_name} (${data.method}${namesNote})`;
    if (data.extracted_only) {
      els.count.textContent += " — now press Start Cross-Check (Manual asks captcha per card; Auto modes check the whole file in one go).";
      setBusy(false);
      return;
    }
    jobId = data.job_id;
    results = [];
    updateBatch(0, data.total || data.count, "running");
    startPolling(); // busy stays on until polling finishes
  } catch (e) {
    showError(e.message);
    els.count.textContent = "";
    setBusy(false);
  }
}

async function startRun() {
  showError("");
  const mode = document.querySelector('input[name="mode"]:checked').value;
  const numbers = extractNumbers(els.numbers.value);
  if (!numbers.length) {
    showError("Paste or upload at least one ration card number first.");
    return;
  }
  stopPolling(); resetFilters();
  results = []; renderResults(); els.resultsCard.hidden = true;
  els.captchaCard.hidden = true; els.batchWrap.hidden = true;
  setBusy(true);
  els.count.textContent = mode === "manual"
    ? "Opening the NIC portal in the background browser… first card can take up to a minute — please wait (no window will pop up)."
    : "Starting background check… first card can take up to a minute while the portal opens.";
  try {
    const data = await postJson("/api/start", {
      numbers, mode, captcha_text: els.autoCaptcha.value.trim() || "1234",
    });
    jobId = data.job_id || null;
    if (data.done) { finishRun(data.results || []); return; }
    if (data.pending) { // background whole-list run: poll progress
      results = [];
      updateBatch(0, data.total || numbers.length, "running");
      startPolling();
      return;
    }
    if (data.results) { results = data.results; }
    showCaptchaStep(data);
    renderResults();
  } catch (e) {
    showError(e.message);
  } finally { if (!pollTimer) setBusy(false); }
}
els.start.addEventListener("click", () => startRun());

async function submitCaptcha() {
  const text = els.captchaInput.value.trim();
  if (!text) { els.captchaMsg.textContent = "Type the captcha shown in the image first."; return; }
  setBusy(true); showError("");
  els.captchaMsg.textContent = "Submitting… (a few seconds is normal; the next card opens automatically)";
  try {
    const data = await postJson("/api/captcha", { job_id: jobId, captcha_text: text });
    if (data.results) results = data.results;
    if (data.status === "captcha_failed") { showCaptchaStep(data); renderResults(); return; }
    if (data.done) { finishRun(data.results || results); return; }
    showCaptchaStep(data); renderResults();
  } catch (e) { showError(e.message); } finally { setBusy(false); }
}
els.captchaBtn.addEventListener("click", submitCaptcha);
els.captchaInput.addEventListener("keydown", (e) => { if (e.key === "Enter") submitCaptcha(); });

els.refreshBtn.addEventListener("click", async () => {
  try {
    const data = await postJson("/api/refresh", { job_id: jobId });
    els.captchaImg.src = data.captcha_image; els.captchaInput.value = "";
    els.captchaInput.focus();
  } catch (e) { showError(e.message); }
});
els.skipBtn.addEventListener("click", async () => {
  setBusy(true);
  try {
    const data = await postJson("/api/skip", { job_id: jobId });
    if (data.results) results = data.results;
    if (data.done) finishRun(data.results || results); else { showCaptchaStep(data); renderResults(); }
  } catch (e) { showError(e.message); } finally { setBusy(false); }
});

async function downloadResult(fmt, filename, filter) {
  if (!jobId) return;
  const resp = await fetch(`/api/export.${fmt}?job_id=${encodeURIComponent(jobId)}&filter=${encodeURIComponent(filter || "all")}${overrideQuery()}`);
  if (!resp.ok) { showError("Export failed - run a check first."); return; }
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}
els.exportBtn.addEventListener("click", () => downloadResult("csv", "ration_crosscheck.csv", "all"));
els.exportXlsxBtn.addEventListener("click", () => downloadResult("xlsx", "ration_crosscheck.xlsx", "all"));
const FILTER_FILE_NAMES = {
  success: "done_cards", pending: "pending_cards", not_done: "not_done_cards",
  no_transaction: "no_transaction_cards", manual_check: "check_manually_cards",
  failed: "auth_failed_cards", not_found: "not_found_cards",
};
document.querySelectorAll(".dl-filter").forEach((btn) => {
  btn.addEventListener("click", () => {
    const fmt = btn.dataset.fmt || "csv";
    const filt = btn.dataset.filter || "all";
    const filename = fmt === "html"
      ? (filt === "all" ? "ration_report.html" : `ration_${FILTER_FILE_NAMES[filt] || "cards"}.html`)
      : `ration_${FILTER_FILE_NAMES[filt] || "crosscheck"}.csv`;
    downloadResult(fmt, filename, filt);
  });
});
refreshCount();
