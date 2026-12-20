const STORAGE_ID_KEY = "pulsedrop_web_tg_id";
const STORAGE_TOKEN_KEY = "pulsedrop_session_token";
const STORAGE_FP_KEY = "pulsedrop_device_fp";
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
const initData = tg && tg.initData ? tg.initData : "";
const tgUser = tg && tg.initDataUnsafe ? tg.initDataUnsafe.user : null;
const isTma = Boolean(initData.length > 0);
if (tg) { tg.ready(); tg.expand(); }

const PAGE_TITLES = {
  cabinet: "Кабинет и метрики за 30 дней",
  gifts: "Подарки и теги",
  global: "Глобал-чат",
  cli: "Командная строка PulseDrop",
  admin: "Админ-панель и Gate",
};

function getDeviceFingerprint() {
  let fp = localStorage.getItem(STORAGE_FP_KEY);
  if (!fp) {
    const raw = [
      navigator.userAgent || "",
      navigator.platform || "",
      `${screen.width}x${screen.height}`,
      Intl.DateTimeFormat().resolvedOptions().timeZone || "",
    ].join("|");
    fp = btoa(unescape(encodeURIComponent(raw))).slice(0, 48);
    localStorage.setItem(STORAGE_FP_KEY, fp);
  }
  return fp;
}
const deviceFp = getDeviceFingerprint();

const sidebar = document.getElementById("sidebar");
const backdrop = document.getElementById("drawer-backdrop");
const navAdmin = document.getElementById("nav-admin");
const modeBadge = document.getElementById("mode-badge");
const botBadge = document.getElementById("bot-badge");
const userChip = document.getElementById("user-chip");
const tagChip = document.getElementById("tag-chip");
const pageTitle = document.getElementById("page-title");
const tagsBar = document.getElementById("tags-bar");
const giftsGrid = document.getElementById("gifts-grid");
const sendBtn = document.getElementById("btn-send-trade");
const recipientInput = document.getElementById("recipient-id");
const banner = document.getElementById("trade-banner");
const cliOut = document.getElementById("cli-out");
const cliInput = document.getElementById("cli-input");
const dockInput = document.getElementById("dock-cli-input");
const dockLast = document.getElementById("dock-cli-last");
const cliModeHint = document.getElementById("cli-mode-hint");
const tmaPill = document.getElementById("tma-pill");
const webLoginCard = document.getElementById("web-login-card");
const webIdInput = document.getElementById("web-tg-id");
const codeInput = document.getElementById("bot-login-code");
const adminLog = document.getElementById("admin-log");

let selectedGift = null;
let lastGifts = [];
let profile = null;
let isAdmin = false;
let authMode = isTma ? "tma" : "guest";

function setDrawer(open) {
  sidebar.classList.toggle("open", open);
  backdrop.classList.toggle("hidden", !open);
}
document.getElementById("btn-menu").addEventListener("click", () => setDrawer(true));
backdrop.addEventListener("click", () => setDrawer(false));

function switchTab(tab) {
  if (!PAGE_TITLES[tab]) return false;
  if (tab === "admin" && !isAdmin) return false;
  document.querySelectorAll(".nav-item").forEach((x) => x.classList.toggle("active", x.dataset.tab === tab));
  document.querySelectorAll(".tab-view").forEach((x) => x.classList.toggle("active", x.id === `tab-${tab}`));
  pageTitle.textContent = PAGE_TITLES[tab];
  setDrawer(false);
  if (tab === "admin") loadAdminGate();
  return true;
}

function getSessionToken() { return localStorage.getItem(STORAGE_TOKEN_KEY) || ""; }
function getViewerId() {
  if (isTma && tgUser?.id) return String(tgUser.id);
  return localStorage.getItem(STORAGE_ID_KEY) || "";
}
function headers(json = true) {
  const h = { "X-Device-FP": deviceFp };
  if (json) h["Content-Type"] = "application/json";
  if (initData) h["X-Telegram-Init-Data"] = initData;
  const tok = getSessionToken();
  if (tok) h["X-Session-Token"] = tok;
  return h;
}
function logCli(line) {
  cliOut.textContent += `${line}\n`;
  cliOut.scrollTop = cliOut.scrollHeight;
  dockLast.textContent = line;
}
function logAdmin(line) {
  adminLog.textContent += `${line}\n`;
  adminLog.scrollTop = adminLog.scrollHeight;
}
function fmtUptime(sec) {
  const s = Number(sec || 0);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

document.getElementById("btn-theme").addEventListener("click", () => {
  document.body.classList.toggle("theme-terminal");
});
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

async function connectById(val) {
  const clean = String(val || "").trim();
  if (!/^\d+$/.test(clean)) return false;
  localStorage.setItem(STORAGE_ID_KEY, clean);
  webIdInput.value = clean;
  await Promise.all([loadProfile(), loadGifts(), loadSummary()]);
  banner.textContent = `Подключён ID ${clean} (режим просмотра).`;
  return true;
}

async function connectByCode(code) {
  const clean = String(code || "").trim();
  if (!clean) return false;
  const res = await fetch("/api/auth/code", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Device-FP": deviceFp },
    body: JSON.stringify({ code: clean }),
  });
  const data = await res.json().catch(() => ({}));
  if (!data.ok) {
    banner.textContent = data.error || "Ошибка кода";
    logCli(`[ERR] ${data.error || "Код не принят"}`);
    return false;
  }
  localStorage.setItem(STORAGE_TOKEN_KEY, data.token);
  localStorage.setItem(STORAGE_ID_KEY, String(data.tg_id));
  await Promise.all([loadProfile(), loadGifts(), loadSummary()]);
  banner.textContent = `Сессия подключена по коду (ID ${data.tg_id}).`;
  logCli(`[OK] Подключена сессия ID ${data.tg_id}`);
  return true;
}

function logoutSession() {
  localStorage.removeItem(STORAGE_TOKEN_KEY);
  localStorage.removeItem(STORAGE_ID_KEY);
  profile = null;
  isAdmin = false;
  navAdmin.classList.add("hidden");
  authMode = isTma ? "tma" : "guest";
  renderProfile();
  document.getElementById("cab-sub").textContent = "Сессия отключена.";
  logCli("[OK] Сессия очищена.");
}

async function loadStats() {
  const res = await fetch("/api/stats");
  const data = await res.json().catch(() => ({}));
  if (!data.ok) return;
  const st = data.stats;
  document.getElementById("st-users").textContent = st.users;
  document.getElementById("st-gifts").textContent = st.gifts;
  document.getElementById("st-trades").textContent = `${st.trades_total} (${st.trades_pending})`;
  document.getElementById("st-msgs").textContent = st.messages;
  document.getElementById("st-uptime").textContent = fmtUptime(st.uptime_sec);
  botBadge.textContent = st.bot_online ? "BOT: ONLINE" : "BOT: OFF";
}

document.getElementById("id-login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await connectById(webIdInput.value);
});
document.getElementById("code-login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ok = await connectByCode(codeInput.value);
  if (ok) codeInput.value = "";
});
document.getElementById("btn-logout").addEventListener("click", logoutSession);

function renderProfile() {
  const labels = { tma: "MINI APP", bot_code: "BOT CODE", id_view: "ID VIEW", guest: "WEB" };
  modeBadge.textContent = labels[authMode] || "WEB";
  tmaPill.textContent = isTma ? "TMA HMAC OK" : "TMA для действий";
  tmaPill.classList.toggle("warn", !isTma);
  cliModeHint.textContent = isTma
    ? (isAdmin ? "Mini App + ADMIN gate" : "Mini App: доступны команды")
    : "Web/Code: connect, code, tab, theme, status, logout";
  webLoginCard.classList.toggle("hidden", isTma);
  navAdmin.classList.toggle("hidden", !isAdmin);

  const uid = profile?.tg_id || getViewerId() || "";
  userChip.textContent = tgUser?.username ? `@${tgUser.username}` : (uid ? `ID:${uid}` : "Гость");
  const xp = profile?.xp ?? 0;
  const active = profile?.active_tag ? `[${profile.active_tag}]` : "";
  tagChip.textContent = `${active} XP: ${xp}`.trim();

  if (profile) {
    document.getElementById("c-metrics").checked = Boolean(profile.consent_metrics);
    document.getElementById("c-notify").checked = Boolean(profile.consent_notify);
    document.getElementById("c-tag").checked = Boolean(profile.consent_show_tag);
  }

  const tags = profile?.tags || [];
  tagsBar.innerHTML = tags.length
    ? tags.map((t) => `<button type="button" class="tag-chip ${profile.active_tag === t ? "active" : ""}" data-tag="${t}">${t}</button>`).join("")
    : `<span class="muted">Тегов пока нет — нажми «Участвовать (+XP)» в TMA или /participate в боте.</span>`;

  tagsBar.querySelectorAll(".tag-chip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await fetch("/api/tag/equip", { method: "POST", headers: headers(), body: JSON.stringify({ tag: btn.dataset.tag }) });
      const data = await res.json().catch(() => ({}));
      if (!data.ok) banner.textContent = data.error || "Нужен Telegram Mini App";
      await Promise.all([loadProfile(), loadGlobal()]);
    });
  });
}

async function loadProfile() {
  const vid = getViewerId();
  const tok = getSessionToken();
  if (!isTma && !vid && !tok) { renderProfile(); return; }
  const q = !isTma && !tok && vid ? `?tg_id=${encodeURIComponent(vid)}` : "";
  const res = await fetch(`/api/profile${q}`, { headers: headers(false) });
  const data = await res.json().catch(() => ({}));
  if (data.ok) {
    profile = data.profile;
    authMode = data.auth_mode || authMode;
    isAdmin = Boolean(data.is_admin);
    renderProfile();
    if (isAdmin) loadAdminGate();
  }
}

async function loadAdminGate() {
  if (!isTma) return;
  const res = await fetch("/api/admin/gate", { headers: headers(false) });
  const data = await res.json().catch(() => ({}));
  const g = data.gate || {};
  document.getElementById("gate-tg").textContent = g.tg_ok ? `OK (${data.tg_id})` : "NO";
  document.getElementById("gate-ip").textContent = `${g.ip_ok ? "OK" : "WARN"} · ${g.ip || "?"}`;
  document.getElementById("gate-fp").textContent = g.fp_ok ? `OK (${g.fp})` : "SKIPPED";
  document.getElementById("gate-verdict").textContent = data.ok ? "ALLOWED" : (g.reason || "DENIED");
}

document.getElementById("btn-gate-check").addEventListener("click", loadAdminGate);

document.querySelectorAll(".mod-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const target = Number(document.getElementById("mod-target-id").value.trim());
    const minutes = Number(document.getElementById("mod-minutes").value.trim() || 15);
    if (!target) return;
    const res = await fetch("/api/mod/action", {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ action: btn.dataset.action, target_tg_id: target, minutes }),
    });
    const data = await res.json().catch(() => ({}));
    logAdmin(JSON.stringify(data));
  });
});

document.getElementById("btn-admin-grant").addEventListener("click", async () => {
  const target = Number(document.getElementById("grant-target-id").value.trim() || 0);
  const giftKey = document.getElementById("grant-gift-key").value;
  const res = await fetch("/api/admin/grant", {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ target_tg_id: target || undefined, gift_key: giftKey }),
  });
  const data = await res.json().catch(() => ({}));
  logAdmin(JSON.stringify(data));
  await Promise.all([loadGifts(), loadStats(), loadSummary()]);
});

document.getElementById("btn-admin-tag").addEventListener("click", async () => {
  const target = Number(document.getElementById("grant-target-id").value.trim() || 0);
  const tag = document.getElementById("grant-tag-val").value.trim();
  if (!tag) return;
  const res = await fetch("/api/admin/tag", {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ target_tg_id: target || undefined, tag }),
  });
  const data = await res.json().catch(() => ({}));
  logAdmin(JSON.stringify(data));
});

async function loadSummary() {
  const vid = getViewerId();
  const tok = getSessionToken();
  if (!isTma && !vid && !tok) return;
  const params = new URLSearchParams({ days: "30" });
  if (!isTma && !tok && vid) params.set("tg_id", vid);
  const res = await fetch(`/api/me/summary?${params.toString()}`, { headers: headers(false) });
  const data = await res.json().catch(() => ({}));
  if (!data.ok) return;
  const s = data.summary;
  const m = s.metrics_30d;
  document.getElementById("cab-sub").textContent = `ID ${data.tg_id} · режим: ${data.auth_mode} · окно: ${s.days} дней`;
  document.getElementById("m-msgs").textContent = m.messages === null ? "OFF" : m.messages;
  document.getElementById("m-trades").textContent = m.trades_completed;
  document.getElementById("m-gifts").textContent = `${m.gifts_total} (${m.gifts_locked})`;
  document.getElementById("m-warns").textContent = `${s.warns} / ${m.mod_events}`;

  const nm = s.next_milestone || { tag: "MAX", target_xp: 300, pct: 100 };
  document.getElementById("xp-next-label").textContent = `Следующий тег: ${nm.tag} (${s.xp}/${nm.target_xp} XP)`;
  document.getElementById("xp-pct").textContent = `${nm.pct}%`;
  document.getElementById("xp-fill").style.width = `${nm.pct}%`;

  const bars = document.getElementById("activity-bars");
  const series = s.daily_series || [];
  if (!series.length) {
    bars.innerHTML = `<span class="muted">Метрики отключены в настройках согласия.</span>`;
  } else {
    const maxVal = Math.max(1, ...series.map((x) => x.count));
    bars.innerHTML = series.map((x) => {
      const h = Math.max(4, Math.round((x.count / maxVal) * 100));
      return `<div class="bar-col" style="height:${h}%" title="${x.count} сообщ."></div>`;
    }).join("");
  }
}

document.getElementById("btn-cab-refresh").addEventListener("click", async () => {
  await Promise.all([loadSummary(), loadProfile(), loadStats()]);
});
document.getElementById("btn-save-consents").addEventListener("click", async () => {
  const res = await fetch("/api/consents", {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({
      consent_metrics: document.getElementById("c-metrics").checked,
      consent_notify: document.getElementById("c-notify").checked,
      consent_show_tag: document.getElementById("c-tag").checked,
    }),
  });
  const data = await res.json().catch(() => ({}));
  document.getElementById("consent-status").textContent = data.ok ? "Сохранено." : (data.error || "Нужен вход по коду /login или TMA");
  await Promise.all([loadSummary(), loadProfile(), loadGlobal()]);
});

async function loadGifts() {
  const vid = getViewerId();
  const tok = getSessionToken();
  if (!isTma && !vid && !tok) {
    const res = await fetch("/api/catalog");
    const data = await res.json().catch(() => ({}));
    lastGifts = Object.entries(data.gifts || {}).map(([id, g]) => ({ id, name: g.name, sticker_url: g.sticker_url, locked: false, preview: true }));
    renderGifts();
    return;
  }
  const q = !isTma && !tok && vid ? `?tg_id=${encodeURIComponent(vid)}` : "";
  const res = await fetch(`/api/inventory${q}`, { headers: headers(false) });
  const data = await res.json().catch(() => ({}));
  if (data.ok) { lastGifts = data.items || []; renderGifts(); }
}

function renderGifts() {
  giftsGrid.innerHTML = lastGifts.map((g) => `
    <button type="button" class="gift-card ${selectedGift?.id === g.id ? "selected" : ""}" data-id="${g.id}">
      <img src="${g.sticker_url || ""}" alt="${g.name}" />
      <strong>${g.name}</strong>
      <span class="muted">${g.preview ? "Каталог" : (g.locked ? "В сделке" : "Свободен")}</span>
    </button>
  `).join("") || `<span class="muted">Инвентарь пуст.</span>`;
  giftsGrid.querySelectorAll(".gift-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = lastGifts.find((x) => x.id === btn.dataset.id);
      if (!item || item.locked || item.preview || !isTma) return;
      selectedGift = item;
      sendBtn.disabled = false;
      renderGifts();
    });
  });
}

document.getElementById("btn-refresh").addEventListener("click", async () => {
  await Promise.all([loadStats(), loadGifts(), loadProfile(), loadSummary()]);
});
document.getElementById("btn-participate").addEventListener("click", () => runCommand("participate"));

sendBtn.addEventListener("click", async () => {
  const toId = Number(recipientInput.value.trim());
  if (!selectedGift || !toId) return;
  const res = await fetch("/api/trade/create", {
    method: "POST", headers: headers(), body: JSON.stringify({ gift_id: selectedGift.id, to_tg_id: toId }),
  });
  const data = await res.json().catch(() => ({}));
  banner.textContent = data.ok ? `Трейд ${data.trade_id} отправлен в бота.` : (data.error || "Ошибка");
  await Promise.all([loadGifts(), loadStats(), loadSummary()]);
});

async function loadGlobal() {
  const res = await fetch("/api/chat/global");
  const data = await res.json().catch(() => ({}));
  if (!data.ok) return;
  const log = document.getElementById("global-log");
  log.innerHTML = (data.messages || []).map((m) => `
    <div class="msg-bubble">
      <div class="msg-meta">${m.active_tag ? `[${m.active_tag}] ` : ""}${escapeHtml(m.sender_name)} · ${escapeHtml(m.source)}</div>
      <div>${escapeHtml(m.text)}</div>
    </div>
  `).join("");
  log.scrollTop = log.scrollHeight;
}

document.getElementById("global-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("global-input");
  const text = inp.value.trim();
  if (!text) return;
  inp.value = "";
  const vid = getViewerId();
  const res = await fetch("/api/chat/global", {
    method: "POST", headers: headers(),
    body: JSON.stringify({ text, source: isTma ? "tma" : "web", sender_tg_id: vid ? Number(vid) : 0 }),
  });
  const data = await res.json().catch(() => ({}));
  if (!data.ok) banner.textContent = data.error || "Ошибка чата";
  await Promise.all([loadGlobal(), loadProfile(), loadStats(), loadSummary()]);
});

async function runCommand(cmd) {
  const raw = String(cmd || "").trim();
  if (!raw) return;
  logCli(`pulsedrop> ${raw}`);
  const parts = raw.split(/\s+/);
  const head = (parts[0] || "").toLowerCase();

  if (head === "clear") { cliOut.textContent = ""; dockLast.textContent = "Консоль очищена."; return; }
  if (head === "help") {
    logCli("Локальные: connect <id> | code <CODE> | tab <cabinet|gifts|global|cli|admin> | theme | status | logout | clear");
    logCli("TMA: participate | me | gifts | tag <TEG> | grant <gift_key> | taggrant <id> <TEG> | mute <id> <min> | ban <id> | kick <id> | warn <id> | say <text>");
    return;
  }
  if (head === "theme") { document.body.classList.toggle("theme-terminal"); return; }
  if (head === "tab" && parts[1]) {
    const ok = switchTab(parts[1].toLowerCase());
    logCli(ok ? `[OK] Раздел: ${parts[1]}` : "[ERR] Раздел недоступен");
    return;
  }
  if (head === "status") {
    await loadStats();
    logCli(`[STATUS] mode=${authMode} tma=${isTma} admin=${isAdmin} id=${getViewerId() || "none"}`);
    return;
  }
  if (head === "connect" && parts[1]) { await connectById(parts[1]); return; }
  if (head === "code" && parts[1]) { await connectByCode(parts[1]); return; }
  if (head === "logout") { logoutSession(); return; }
  if (!isTma) { logCli("[ERR] Серверные команды доступны только в Telegram Mini App."); return; }

  if (head === "participate") {
    const res = await fetch("/api/chat/global", { method: "POST", headers: headers(), body: JSON.stringify({ text: "⚡ участие", source: "tma-cli" }) });
    const data = await res.json();
    logCli(data.ok ? `XP=${data.xp?.xp} tags=${JSON.stringify(data.xp?.tags)}` : data.error);
    await Promise.all([loadProfile(), loadGlobal(), loadStats(), loadSummary()]);
    return;
  }
  if (head === "me") { await loadProfile(); logCli(JSON.stringify(profile)); return; }
  if (head === "gifts") { await loadGifts(); logCli(JSON.stringify(lastGifts)); return; }
  if (head === "tag" && parts[1]) {
    const res = await fetch("/api/tag/equip", { method: "POST", headers: headers(), body: JSON.stringify({ tag: parts[1] }) });
    const data = await res.json();
    logCli(data.message || data.error);
    await loadProfile();
    return;
  }
  if (head === "grant" && parts[1]) {
    const res = await fetch("/api/admin/grant", { method: "POST", headers: headers(), body: JSON.stringify({ gift_key: parts[1] }) });
    const data = await res.json();
    logCli(data.ok ? `OK gift_id=${data.gift_id}` : `ERR ${data.error}`);
    await Promise.all([loadGifts(), loadStats(), loadSummary()]);
    return;
  }
  if (head === "taggrant" && parts[1] && parts[2]) {
    const res = await fetch("/api/admin/tag", { method: "POST", headers: headers(), body: JSON.stringify({ target_tg_id: Number(parts[1]), tag: parts[2] }) });
    const data = await res.json();
    logCli(JSON.stringify(data));
    return;
  }
  if (["mute", "unmute", "kick", "ban", "unban", "warn"].includes(head) && parts[1]) {
    const res = await fetch("/api/mod/action", {
      method: "POST", headers: headers(),
      body: JSON.stringify({ action: head, target_tg_id: Number(parts[1]), minutes: Number(parts[2] || 15) }),
    });
    const data = await res.json();
    logCli(JSON.stringify(data));
    return;
  }
  if (head === "say" && parts.length > 1) {
    const text = raw.slice(4).trim();
    await fetch("/api/chat/global", { method: "POST", headers: headers(), body: JSON.stringify({ text, source: "tma-cli" }) });
    await Promise.all([loadGlobal(), loadStats(), loadSummary()]);
    logCli("[OK]");
    return;
  }
  logCli("[ERR] Неизвестная команда. Напиши help");
}

document.getElementById("cli-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const cmd = cliInput.value.trim();
  if (!cmd) return;
  cliInput.value = "";
  runCommand(cmd);
});
document.getElementById("dock-cli-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const cmd = dockInput.value.trim();
  if (!cmd) return;
  dockInput.value = "";
  runCommand(cmd);
});
document.querySelectorAll(".quick").forEach((b) => b.addEventListener("click", () => runCommand(b.dataset.cmd)));

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

webIdInput.value = localStorage.getItem(STORAGE_ID_KEY) || "";
logCli("PulseDrop v6.4 CLI ready. Type: help");
renderProfile();
loadStats();
loadProfile();
loadSummary();
loadGifts();
loadGlobal();
setInterval(() => { loadGlobal(); loadStats(); }, 5000);
