const tg = window.Telegram?.WebApp;
const initData = tg?.initData || "";
const isTma = initData.length > 0;
if (tg) { tg.ready(); tg.expand(); }

const hdr = () => ({ "Content-Type": "application/json", ...(isTma ? { "X-Telegram-Init-Data": initData } : {}) });
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));

let selGift = null, gifts = [], busy = false;
if (isTma) document.getElementById("nick").style.display = "none";

document.querySelectorAll(".tab").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `t-${b.dataset.t}`));
});

function renderGifts() {
  document.getElementById("gifts").innerHTML = gifts.map((g) =>
    `<div class="gift ${selGift?.id === g.id ? "sel" : ""}" data-id="${g.id}"><div>${esc(g.emoji)}</div><div>${esc(g.name)}</div><small>${g.locked ? "lock" : "ok"}</small></div>`
  ).join("") || "Нет подарков (вход через TMA).";
  document.querySelectorAll(".gift").forEach((el) => el.onclick = () => {
    const it = gifts.find((x) => x.id === el.dataset.id);
    if (!it || it.locked || !isTma) return;
    selGift = it;
    document.getElementById("send-btn").disabled = false;
    renderGifts();
  });
}

async function loadAll() {
  if (busy || document.hidden) return;
  busy = true;
  try {
    const [stR, lbR, prR, gR, cR] = await Promise.all([
      fetch("/api/stats"),
      fetch("/api/leaderboards"),
      fetch("/api/profile", { headers: hdr() }),
      fetch("/api/inventory", { headers: hdr() }),
      fetch("/api/chat/global"),
    ]);
    const st = (await stR.json()).stats || {};
    document.getElementById("s-u").textContent = st.users ?? 0;
    document.getElementById("s-g").textContent = st.gifts ?? 0;
    document.getElementById("s-m").textContent = st.messages ?? 0;

    const lb = (await lbR.json()).lb || {};
    document.getElementById("lb-xp").innerHTML = (lb.xp || []).map((r, i) => `<div class="row"><span>#${i+1} ${esc(r.username ? "@"+r.username : r.tg_id)}</span><b>${r.xp} XP</b></div>`).join("") || "пусто";
    document.getElementById("lb-ms").innerHTML = (lb.messages || []).map((r, i) => `<div class="row"><span>#${i+1} ${esc(r.label)}</span><b>${r.cnt}</b></div>`).join("") || "пусто";
    document.getElementById("lb-bn").innerHTML = (lb.bans || []).map((r, i) => `<div class="row"><span>#${i+1} ${esc(r.tg_id)}</span><b>${r.cnt}</b></div>`).join("") || "пусто";

    const pr = await prR.json();
    document.getElementById("me").textContent = pr.profile
      ? `${pr.profile.active_tag ? "["+pr.profile.active_tag+"] " : ""}${pr.profile.xp} XP`
      : "Сайт (гость)";

    gifts = (await gR.json()).items || [];
    renderGifts();

    const msgs = (await cR.json()).messages || [];
    const box = document.getElementById("chat");
    box.innerHTML = msgs.map((m) => `<div class="msg"><small>${m.tag ? "["+esc(m.tag)+"] " : ""}${esc(m.sender_name)}</small><div>${esc(m.text)}</div></div>`).join("");
    box.scrollTop = box.scrollHeight;
  } finally {
    busy = false;
  }
}

document.getElementById("send-btn").onclick = async () => {
  const to = Number(document.getElementById("to-id").value);
  if (!selGift || !to) return;
  const r = await (await fetch("/api/trade/create", { method: "POST", headers: hdr(), body: JSON.stringify({ gift_id: selGift.id, to_tg_id: to }) })).json();
  document.getElementById("status").textContent = r.ok ? `Трейд ${r.trade_id} отправлен` : r.error;
  selGift = null;
  document.getElementById("send-btn").disabled = true;
  await loadAll();
};

document.getElementById("chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const inp = document.getElementById("chat-in");
  const nick = document.getElementById("nick").value.trim();
  const text = inp.value.trim();
  if (!text) return;
  inp.value = "";
  await fetch("/api/chat/global", { method: "POST", headers: hdr(), body: JSON.stringify({ text, nick }) });
  await loadAll();
};

document.addEventListener("visibilitychange", () => { if (!document.hidden) loadAll(); });
loadAll();
setInterval(loadAll, 6000);
