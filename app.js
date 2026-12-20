const STORAGE_ID_KEY = "pulsedrop_web_tg_id";
const STORAGE_TOKEN_KEY = "pulsedrop_session_token";
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
const initData = tg && tg.initData ? tg.initData : "";
const tgUser = tg && tg.initDataUnsafe ? tg.initDataUnsafe.user : null;
const isTma = Boolean(initData.length > 0);
if (tg) { tg.ready(); tg.expand(); }

const modeBadge = document.getElementById("mode-badge");
const botBadge = document.getElementById("bot-badge");
const userChip = document.getElementById("user-chip");
const tagChip = document.getElementById("tag-chip");
const tagsBar = document.getElementById("tags-bar");
const giftsGrid = document.getElementById("gifts-grid");
const sendBtn = document.getElementById("btn-send-trade");
const recipientInput = document.getElementById("recipient-id");
const banner = document.getElementById("trade-banner");
const cliOut = document.getElementById("cli-out");
const cliInput = document.getElementById("cli-input");
const tmaPill = document.getElementById("tma-pill");
const webLoginCard = document.getElementById("web-login-card");
const webIdInput = document.getElementById("web-tg-id");
const codeInput = document.getElementById("bot-login-code");

let selectedGift = null;
let lastGifts = [];
let profile = null;
let authMode = isTma ? "tma" : "guest";

function getSessionToken() {
  return localStorage.getItem(STORAGE_TOKEN_KEY) || "";
}

function getViewerId() {
  if (isTma && tgUser?.id) return String(tgUser.id);
  return localStorage.getItem(STORAGE_ID_KEY) || "";
}

function headers(json = true) {
  const h = {};
  if (json) h["Content-Type"] = "application/json";
  if (initData) h["X-Telegram-Init-Data"] = initData;
  const tok = getSessionToken();
  if (tok) h["X-Session-Token"] = tok;
  return h;
}

function logCli(line) {
  cliOut.textContent += `${line}\n`;
  cliOut.scrollTop = cliOut.scrollHeight;
}

function fmtUptime(sec) {
  const s = Number(sec || 0);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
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

document.getElementById("btn-theme").addEventListener("click", () => {
  document.body.classList.toggle("theme-cli");
});

document.querySelectorAll(".tab").forEach((b) => {
  b.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((x) => x.classList.remove("active"));
    b.classList.add("active");
    document.getElementById(`tab-${b.dataset.tab}`).classList.add("active");
  });
});

document.getElementById("id-login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const val = webIdInput.value.trim();
  if (!val) return;
  localStorage.setItem(STORAGE_ID_KEY, val);
  await Promise.all([loadProfile(), loadGifts(), loadSummary()]);
  banner.textContent = `Открыт профиль Telegram ID ${val} (просмотр).`;
});

document.getElementById("code-login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const code = codeInput.value.trim();
  if (!code) return;
  const res = await fetch("/api/auth/code", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  const data = await res.json().catch(() => ({}));
  if (!data.ok) {
    banner.textContent = data.error || "Ошибка кода";
    return;
  }
  localStorage.setItem(STORAGE_TOKEN_KEY, data.token);
  localStorage.setItem(STORAGE_ID_KEY, String(data.tg_id));
  codeInput.value = "";
  banner.textContent = `Вход выполнен по коду бота (ID ${data.tg_id}).`;
  await Promise.all([loadProfile(), loadGifts(), loadSummary()]);
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  localStorage.removeItem(STORAGE_TOKEN_KEY);
  localStorage.removeItem(STORAGE_ID_KEY);
  profile = null;
  authMode = isTma ? "tma" : "guest";
  renderProfile();
  document.getElementById("cab-sub").textContent = "Сессия отозвана.";
});

function renderProfile() {
  const labelMap = { tma: "MINI APP", bot_code: "BOT CODE", id_view: "ID VIEW", guest: "WEB" };
  modeBadge.textContent = labelMap[authMode] || "WEB";
  tmaPill.textContent = isTma ? "TMA HMAC OK" : "Только в TMA";
  cliInput.disabled = !isTma;
  webLoginCard.classList.toggle("hidden", isTma);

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
    ? tags.map((t) => `<button type="button" class="tag-pill ${profile.active_tag === t ? "active" : ""}" data-tag="${t}">${t}</button>`).join("")
    : `<span class="muted-xs">Тегов пока нет — нажми «Участвовать (+XP)» в Mini App или напиши /participate в боте.</span>`;

  tagsBar.querySelectorAll(".tag-pill").forEach((btn) => {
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
    renderProfile();
  }
}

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
    bars.innerHTML = `<span class="muted-xs">Метрики отключены в настройках согласия.</span>`;
  } else {
    const maxVal = Math.max(1, ...series.map((x) => x.count));
    bars.innerHTML = series.map((x) => {
      const h = Math.max(4, Math.round((x.count / maxVal) * 100));
      return `<div class="bar" style="height:${h}%" title="${x.count} сообщ."></div>`;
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
    <button type="button" class="gift-tile ${selectedGift?.id === g.id ? "selected" : ""}" data-id="${g.id}">
      <img src="${g.sticker_url || ""}" alt="${g.name}" />
      <strong>${g.name}</strong>
      <span class="muted-xs">${g.preview ? "Каталог" : (g.locked ? "В сделке" : "Свободен")}</span>
    </button>
  `).join("") || `<span class="muted-xs">Инвентарь пуст.</span>`;
  giftsGrid.querySelectorAll(".gift-tile").forEach((btn) => {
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
document.getElementById("btn-participate").addEventListener("click", async () => {
  await runCommand("participate");
});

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
    <div class="msg">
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
  if (!isTma) { logCli("[ERR] Команды доступны только в Telegram Mini App."); return; }
  logCli(`pulsedrop> ${cmd}`);
  const parts = cmd.trim().split(/\s+/);
  const head = (parts[0] || "").toLowerCase();
  if (head === "clear") { cliOut.textContent = ""; return; }
  if (head === "help") {
    logCli("participate | me | gifts | tag <TEG> | grant <gift_key> | taggrant <id> <TEG> | mute <id> <min> | unmute <id> | kick <id> | ban <id> | unban <id> | warn <id> | say <text>");
    return;
  }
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
    const text = cmd.slice(4).trim();
    await fetch("/api/chat/global", { method: "POST", headers: headers(), body: JSON.stringify({ text, source: "tma-cli" }) });
    await Promise.all([loadGlobal(), loadStats(), loadSummary()]);
    logCli("[OK]");
    return;
  }
  logCli("[ERR] Неизвестная команда");
}

document.getElementById("cli-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const cmd = cliInput.value.trim();
  if (!cmd) return;
  cliInput.value = "";
  runCommand(cmd);
});

document.querySelectorAll(".quick").forEach((b) => b.addEventListener("click", () => runCommand(b.dataset.cmd)));

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}

webIdInput.value = localStorage.getItem(STORAGE_ID_KEY) || "";
logCli("PulseDrop v6.1 CLI ready. Type: help");
renderProfile();
loadStats();
loadProfile();
loadSummary();
loadGifts();
loadGlobal();
setInterval(() => { loadGlobal(); loadStats(); }, 5000);
