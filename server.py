import asyncio
import hashlib
import hmac
import os
import time
import uuid
import aiohttp
from aiohttp import web
import db
import bot as bot_mod

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip() or hashlib.sha256((BOT_TOKEN or "pulsedrop-dev").encode()).hexdigest()

ADMIN_ALLOWED_IPS = {
    x.strip()
    for x in os.getenv("ADMIN_ALLOWED_IPS", "").split(",")
    if x.strip()
}
ADMIN_IP_STRICT = os.getenv("ADMIN_IP_STRICT", "false").lower() in {"1", "true", "yes"}

CATALOG = {
    "gift_crown": {
        "name": "Корона Pulse",
        "sticker_url": "https://fonts.gstatic.com/s/e/notoemoji/latest/1f451/512.webp",
    },
    "gift_rocket": {
        "name": "Ракета Дропа",
        "sticker_url": "https://fonts.gstatic.com/s/e/notoemoji/latest/1f680/512.webp",
    },
    "gift_gem": {
        "name": "Кристалл",
        "sticker_url": "https://fonts.gstatic.com/s/e/notoemoji/latest/1f48e/512.webp",
    },
}

_GIFTS_CACHE = {"expires_at": 0.0, "items": None}
_SUMMARY_CACHE: dict[tuple[int, int], tuple[float, dict]] = {}
_START_TIME = time.time()


def sign_session(tg_id: int, exp: int) -> str:
    payload = f"{tg_id}.{exp}"
    sig = hmac.new(SESSION_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session(token: str) -> int:
    if not token or token.count(".") != 2:
        return 0
    uid_s, exp_s, sig = token.split(".")
    if not (uid_s.isdigit() and exp_s.isdigit()):
        return 0
    exp = int(exp_s)
    if exp < int(time.time()):
        return 0
    payload = f"{uid_s}.{exp_s}"
    expected = hmac.new(SESSION_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return 0
    return int(uid_s)


def auth_from_request(request: web.Request) -> tuple[int, str, bool, str]:
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    verified = db.verify_init_data(init_data)
    if verified:
        u = verified.get("user") or {}
        uid = int(u.get("id") or 0)
        if uid > 0:
            return uid, str(u.get("username") or ""), True, "tma"
    sess_token = request.headers.get("X-Session-Token", "").strip()
    sess_uid = verify_session(sess_token)
    if sess_uid > 0:
        return sess_uid, "", False, "bot_code"
    return 0, "", False, "guest"


def viewer_id_from_request(request: web.Request, fallback_id: int = 0) -> tuple[int, bool, str]:
    uid, _, verified, mode = auth_from_request(request)
    if uid > 0:
        return uid, verified, mode
    if fallback_id > 0:
        return fallback_id, False, "id_view"
    return 0, False, "guest"


def client_ip(request: web.Request) -> str:
    xff = request.headers.get("X-Forwarded-For", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.remote or ""


def check_admin_gate(request: web.Request) -> tuple[bool, int, dict, int]:
    actor_id, username, verified, mode = auth_from_request(request)
    ip = client_ip(request)
    fp_raw = request.headers.get("X-Device-FP", "").strip()
    fp_hash = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:16] if fp_raw else ""

    if not verified or not db.is_admin(actor_id):
        return False, actor_id, {
            "ok": False,
            "reason": "not_admin_tma",
            "tg_ok": False,
            "ip": ip,
            "ip_ok": False,
            "fp_ok": bool(fp_hash),
            "fp": fp_hash or "missing",
            "mode": mode,
            "username": username,
        }, 403

    ip_ok = True if not ADMIN_ALLOWED_IPS else (ip in ADMIN_ALLOWED_IPS)
    if not ip_ok and ADMIN_IP_STRICT:
        return False, actor_id, {
            "ok": False,
            "reason": "ip_blocked",
            "tg_ok": True,
            "ip": ip,
            "ip_ok": False,
            "fp_ok": bool(fp_hash),
            "fp": fp_hash or "missing",
            "mode": mode,
            "username": username,
        }, 403

    # Логика: 1 (TG ID/HMAC) + 2 (IP) прошли -> 3 (FP) необязателен, пускаем
    return True, actor_id, {
        "ok": True,
        "tg_ok": True,
        "ip": ip,
        "ip_ok": ip_ok,
        "ip_strict": ADMIN_IP_STRICT,
        "fp_ok": bool(fp_hash),
        "fp": fp_hash or "skipped",
        "mode": mode,
        "username": username,
    }, 200


async def fetch_official_gifts(session) -> list[dict]:
    now = time.time()
    if _GIFTS_CACHE["items"] is not None and now < _GIFTS_CACHE["expires_at"]:
        return _GIFTS_CACHE["items"]
    fallback = [{"id": k, **v, "source": "local_fallback"} for k, v in CATALOG.items()]
    if not BOT_TOKEN:
        return fallback
    try:
        async with session.post(f"https://api.telegram.org/bot{BOT_TOKEN}/getAvailableGifts", timeout=15) as resp:
            data = await resp.json(content_type=None)
    except Exception:
        return fallback
    if not data.get("ok"):
        return fallback
    gifts = (data.get("result") or {}).get("gifts") or []
    items = [
        {
            "id": str(g.get("id", "")),
            "star_count": g.get("star_count"),
            "remaining_count": g.get("remaining_count"),
            "emoji": (g.get("sticker") or {}).get("emoji", ""),
            "source": "telegram_bot_api",
        }
        for g in gifts
    ]
    _GIFTS_CACHE["items"] = items
    _GIFTS_CACHE["expires_at"] = now + 3600
    return items


async def handle_auth_code(request: web.Request) -> web.Response:
    data = await request.json()
    code = str(data.get("code") or "").strip()
    tg_id = await db.consume_login_code(request.app["pool"], code)
    if not tg_id:
        return web.json_response({"ok": False, "error": "Код недействителен или истёк"}, status=400)
    exp = int(time.time()) + 86400 * 7
    token = sign_session(tg_id, exp)
    user = await db.ensure_user(request.app["pool"], tg_id)
    return web.json_response({
        "ok": True,
        "token": token,
        "tg_id": tg_id,
        "username": user["username"],
        "auth_mode": "bot_code",
    })


async def handle_health(request: web.Request) -> web.Response:
    bot_running = bool(request.app.get("bot_tasks"))
    return web.json_response({
        "ok": True,
        "uptime_sec": int(time.time() - _START_TIME),
        "bot_running": bot_running,
    })


async def handle_stats(request: web.Request) -> web.Response:
    stats = await db.get_stats(request.app["pool"])
    stats["uptime_sec"] = int(time.time() - _START_TIME)
    stats["bot_online"] = bool(request.app.get("bot_tasks"))
    return web.json_response({"ok": True, "stats": stats})


async def handle_admin_gate(request: web.Request) -> web.Response:
    ok, actor_id, info, status = check_admin_gate(request)
    return web.json_response({"ok": ok, "tg_id": actor_id, "gate": info}, status=200 if status == 403 else status)


async def handle_me_summary(request: web.Request) -> web.Response:
    q_raw = request.query.get("tg_id", "").strip()
    q_id = int(q_raw) if q_raw.isdigit() else 0
    days_raw = request.query.get("days", "30").strip()
    days = int(days_raw) if days_raw.isdigit() else 30
    tg_id, verified, mode = viewer_id_from_request(request, q_id)
    if tg_id <= 0:
        return web.json_response({"ok": False, "error": "Укажи Telegram ID или код из /login"}, status=400)
    key = (tg_id, max(1, min(90, days)))
    now = time.time()
    cached = _SUMMARY_CACHE.get(key)
    if cached and now < cached[0]:
        summary = cached[1]
    else:
        summary = await db.get_user_summary(request.app["pool"], tg_id, days=key[1])
        _SUMMARY_CACHE[key] = (now + 20.0, summary)
    return web.json_response({
        "ok": True,
        "tg_id": tg_id,
        "verified_tma": verified,
        "auth_mode": mode,
        "summary": summary,
    })


async def handle_consents(request: web.Request) -> web.Response:
    data = await request.json()
    tg_id, _, verified, mode = auth_from_request(request)
    if tg_id <= 0:
        return web.json_response({"ok": False, "error": "Нужен вход через Mini App или код из /login"}, status=403)
    res = await db.update_consents(
        request.app["pool"],
        tg_id,
        consent_metrics=bool(data.get("consent_metrics", True)),
        consent_notify=bool(data.get("consent_notify", True)),
        consent_show_tag=bool(data.get("consent_show_tag", True)),
    )
    for k in list(_SUMMARY_CACHE.keys()):
        if k[0] == tg_id:
            _SUMMARY_CACHE.pop(k, None)
    return web.json_response({"ok": True, "auth_mode": mode, "verified_tma": verified, "consents": res})


async def handle_catalog(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "gifts": CATALOG})


async def handle_official_gifts(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "gifts": await fetch_official_gifts(request.app["http"])})


async def handle_profile(request: web.Request) -> web.Response:
    q_raw = request.query.get("tg_id", "").strip()
    q_id = int(q_raw) if q_raw.isdigit() else 0
    tg_id, verified, mode = viewer_id_from_request(request, q_id)
    if tg_id <= 0:
        return web.json_response({"ok": False, "error": "Введи Telegram ID или открой Mini App"}, status=400)
    _, username, is_tma, _ = auth_from_request(request)
    user = await db.ensure_user(request.app["pool"], tg_id, username=username if is_tma else "")
    return web.json_response({
        "ok": True,
        "verified_tma": verified,
        "auth_mode": mode,
        "is_admin": db.is_admin(tg_id) if is_tma else False,
        "profile": {
            "tg_id": user["tg_id"],
            "username": user["username"],
            "xp": user["xp"],
            "active_tag": user["active_tag"],
            "tags": user["tags"],
            "warns": user["warns"],
            "banned": user["banned"],
            "muted_until": user["muted_until"],
            "consent_metrics": bool(user["consent_metrics"]),
            "consent_notify": bool(user["consent_notify"]),
            "consent_show_tag": bool(user["consent_show_tag"]),
        },
    })


async def handle_inventory(request: web.Request) -> web.Response:
    q_raw = request.query.get("tg_id", "").strip()
    q_id = int(q_raw) if q_raw.isdigit() else 0
    tg_id, verified, mode = viewer_id_from_request(request, q_id)
    if tg_id <= 0:
        return web.json_response({"ok": False, "error": "Укажи Telegram ID или открой Mini App"}, status=400)
    async with request.app["pool"].acquire() as conn:
        rows = await conn.fetch("SELECT * FROM gifts WHERE owner_tg_id = $1 ORDER BY created_at DESC", tg_id)
    items = []
    for r in rows:
        meta = CATALOG.get(r["gift_key"], {"name": r["gift_key"], "sticker_url": ""})
        items.append({
            "id": r["id"],
            "gift_key": r["gift_key"],
            "name": meta["name"],
            "sticker_url": meta["sticker_url"],
            "locked": bool(r["locked"]),
        })
    return web.json_response({"ok": True, "verified_tma": verified, "auth_mode": mode, "items": items})


async def handle_tag_equip(request: web.Request) -> web.Response:
    data = await request.json()
    tg_id, _, verified, _ = auth_from_request(request)
    if not verified:
        return web.json_response({"ok": False, "error": "Смена тега доступна только через Telegram Mini App или /tag в боте"}, status=403)
    ok, msg = await db.equip_tag(request.app["pool"], tg_id, str(data.get("tag") or ""))
    return web.json_response({"ok": ok, "message": msg}, status=200 if ok else 400)


async def handle_admin_grant(request: web.Request) -> web.Response:
    ok_gate, actor_id, gate_info, status = check_admin_gate(request)
    if not ok_gate:
        return web.json_response({"ok": False, "error": "Доступ в админку отклонён", "gate": gate_info}, status=status)
    data = await request.json()
    target_id = int(data.get("target_tg_id") or actor_id)
    gift_key = str(data.get("gift_key") or "").strip()
    if gift_key not in CATALOG:
        return web.json_response({"ok": False, "error": "Неверный подарок"}, status=400)
    gift_id = f"g_{uuid.uuid4().hex[:10]}"
    now = int(time.time())
    async with request.app["pool"].acquire() as conn:
        await conn.execute(
            "INSERT INTO gifts (id, gift_key, owner_tg_id, locked, created_at) VALUES ($1, $2, $3, FALSE, $4)",
            gift_id, gift_key, target_id, now,
        )
        await conn.execute(
            "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, 'grant_gift', $3, $4)",
            actor_id, target_id, f"{gift_key}:{gift_id} ip={gate_info['ip']} fp={gate_info['fp']}", now,
        )
    return web.json_response({"ok": True, "gift_id": gift_id, "gate": gate_info})


async def handle_admin_tag_grant(request: web.Request) -> web.Response:
    ok_gate, actor_id, gate_info, status = check_admin_gate(request)
    if not ok_gate:
        return web.json_response({"ok": False, "error": "Доступ в админку отклонён", "gate": gate_info}, status=status)
    data = await request.json()
    target_id = int(data.get("target_tg_id") or actor_id)
    tag = str(data.get("tag") or "").strip()
    if not tag:
        return web.json_response({"ok": False, "error": "Укажи тег"}, status=400)
    res = await db.grant_tag(request.app["pool"], actor_id, target_id, tag, equip=bool(data.get("equip", True)))
    return web.json_response({"ok": True, **res, "gate": gate_info})


async def handle_mod_action(request: web.Request) -> web.Response:
    ok_gate, actor_id, gate_info, status = check_admin_gate(request)
    if not ok_gate:
        return web.json_response({"ok": False, "error": "Модерация отклонена", "gate": gate_info}, status=status)
    data = await request.json()
    action = str(data.get("action") or "").strip().lower()
    target_id = int(data.get("target_tg_id") or 0)
    minutes = int(data.get("minutes") or 15)
    reason = str(data.get("reason") or "").strip()[:160]
    now = int(time.time())
    pool = request.app["pool"]
    await db.ensure_user(pool, target_id)

    sync_status = "noop"
    if action in {"mute", "unmute", "kick", "ban", "unban"} and BOT_TOKEN:
        sync_status = await bot_mod.apply_chat_moderation(request.app["http"], action, target_id, minutes)

    async with pool.acquire() as conn:
        if action == "mute":
            await conn.execute("UPDATE users SET muted_until = $2 WHERE tg_id = $1", target_id, now + max(1, minutes) * 60)
        elif action == "unmute":
            await conn.execute("UPDATE users SET muted_until = 0 WHERE tg_id = $1", target_id)
        elif action == "ban":
            await conn.execute("UPDATE users SET banned = TRUE WHERE tg_id = $1", target_id)
        elif action == "unban":
            await conn.execute("UPDATE users SET banned = FALSE, muted_until = 0 WHERE tg_id = $1", target_id)
        elif action == "warn":
            row = await conn.fetchrow("UPDATE users SET warns = warns + 1 WHERE tg_id = $1 RETURNING warns", target_id)
            if row["warns"] >= 3:
                await conn.execute("UPDATE users SET muted_until = $2 WHERE tg_id = $1", target_id, now + 3600)
        elif action == "kick":
            pass
        elif action == "purge":
            msg_id = int(data.get("msg_id") or 0)
            if msg_id > 0:
                await conn.execute("DELETE FROM global_messages WHERE id = $1", msg_id)
        else:
            return web.json_response({"ok": False, "error": "Неизвестное действие"}, status=400)
        await conn.execute(
            "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, $3, $4, $5)",
            actor_id, target_id, action, f"min={minutes} {sync_status} ip={gate_info['ip']} fp={gate_info['fp']} {reason}", now,
        )
    return web.json_response({"ok": True, "action": action, "target_tg_id": target_id, "sync": sync_status, "gate": gate_info})


async def handle_trade_create(request: web.Request) -> web.Response:
    data = await request.json()
    from_id, _, verified, _ = auth_from_request(request)
    if not verified:
        return web.json_response({"ok": False, "error": "Отправка трейда доступна только через Telegram Mini App"}, status=403)
    gift_id = str(data.get("gift_id") or "").strip()
    to_id = int(data.get("to_tg_id") or 0)
    if not gift_id or from_id <= 0 or to_id <= 0 or from_id == to_id:
        return web.json_response({"ok": False, "error": "Проверь данные сделки"}, status=400)
    now = int(time.time())
    trade_id = f"tr_{uuid.uuid4().hex[:10]}"
    async with request.app["pool"].acquire() as conn:
        async with conn.transaction():
            gift = await conn.fetchrow("SELECT * FROM gifts WHERE id = $1 FOR UPDATE", gift_id)
            if not gift:
                return web.json_response({"ok": False, "error": "Подарок не найден"}, status=404)
            if gift["owner_tg_id"] != from_id:
                return web.json_response({"ok": False, "error": "Нет прав на подарок"}, status=403)
            if gift["locked"]:
                return web.json_response({"ok": False, "error": "Подарок уже в сделке"}, status=409)
            await conn.execute("UPDATE gifts SET locked = TRUE WHERE id = $1", gift_id)
            await conn.execute(
                """
                INSERT INTO trades (id, gift_id, gift_key, from_tg_id, to_tg_id, status, tg_message_sent, created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, 'pending', FALSE, $6, $6)
                """,
                trade_id, gift_id, gift["gift_key"], from_id, to_id, now,
            )
    return web.json_response({"ok": True, "trade_id": trade_id, "status": "pending"})


async def handle_trade_status(request: web.Request) -> web.Response:
    trade_id = request.match_info["trade_id"]
    async with request.app["pool"].acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    if not row:
        return web.json_response({"ok": False, "error": "Сделка не найдена"}, status=404)
    meta = CATALOG.get(row["gift_key"], {"name": row["gift_key"]})
    return web.json_response({"ok": True, "trade": {"id": row["id"], "gift_name": meta["name"], "status": row["status"]}})


async def handle_global_chat_get(request: web.Request) -> web.Response:
    async with request.app["pool"].acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT m.id, m.sender_tg_id, m.sender_name, m.source, m.text, m.created_at,
                   CASE WHEN COALESCE(u.consent_show_tag, TRUE) THEN COALESCE(u.active_tag, '') ELSE '' END AS active_tag
            FROM global_messages m
            LEFT JOIN users u ON u.tg_id = m.sender_tg_id
            ORDER BY m.id DESC LIMIT 60
            """
        )
    msgs = [dict(r) for r in reversed(rows)]
    return web.json_response({"ok": True, "messages": msgs})


async def handle_global_chat_post(request: web.Request) -> web.Response:
    data = await request.json()
    text = str(data.get("text") or "").strip()[:400]
    if not text:
        return web.json_response({"ok": False, "error": "Пустое сообщение"}, status=400)
    sender_id, verified_user, verified, mode = auth_from_request(request)
    if mode == "guest":
        fallback_raw = str(data.get("sender_tg_id") or "").strip()
        sender_id = int(fallback_raw) if fallback_raw.isdigit() else 0
    now = int(time.time())
    pool = request.app["pool"]
    xp_info = None
    if sender_id > 0:
        u = await db.ensure_user(pool, sender_id, username=verified_user if verified else "")
        if u["banned"]:
            return web.json_response({"ok": False, "error": "Аккаунт заблокирован"}, status=403)
        if u["muted_until"] > now:
            return web.json_response({"ok": False, "error": "Вы временно в муте"}, status=403)
        if verified:
            xp_info = await db.award_participation(pool, sender_id, xp_gain=15, reason="global_chat")
    sender_name = str(
        data.get("sender_name")
        or (f"@{verified_user}" if verified_user else (f"User#{sender_id}" if sender_id else "Guest"))
    ).strip()[:40]
    source = str(data.get("source") or ("tma" if verified else ("bot" if mode == "bot_code" else "web"))).strip()[:16]
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO global_messages (sender_tg_id, sender_name, source, text, created_at) VALUES ($1, $2, $3, $4, $5)",
            sender_id, sender_name, source, text, now,
        )
    return web.json_response({"ok": True, "xp": xp_info})


async def handle_ask(request: web.Request) -> web.Response:
    if not GEMINI_API_KEY:
        return web.json_response({"ok": False, "error": "GEMINI_API_KEY не задан"}, status=500)
    data = await request.json()
    question = str(data.get("question") or "").strip()[:500]
    if not question:
        return web.json_response({"ok": False, "error": "Пустой вопрос"}, status=400)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": "Ты поддержка PulseDrop. Отвечай коротко и по делу на русском."}]},
        "contents": [{"parts": [{"text": question}]}],
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    async with request.app["http"].post(url, json=payload, headers=headers, timeout=20) as resp:
        raw = await resp.json(content_type=None)
        if resp.status != 200:
            return web.json_response({"ok": False, "error": raw.get("error", {}).get("message", "Gemini error")}, status=502)
    parts = (raw.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
    answer = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip() or "Пустой ответ."
    return web.json_response({"ok": True, "answer": answer})


async def handle_index(request: web.Request) -> web.FileResponse:
    return web.FileResponse("index.html")


async def on_startup(app: web.Application) -> None:
    app["pool"] = await db.create_pool()
    await db.init_schema(app["pool"])
    app["http"] = aiohttp.ClientSession()
    app["bot_tasks"] = []
    if BOT_TOKEN:
        app["bot_tasks"] = [
            asyncio.create_task(bot_mod.dispatch_trades_loop(app["pool"], app["http"])),
            asyncio.create_task(bot_mod.polling_loop(app["pool"], app["http"])),
        ]
        print("Bot background tasks started inside Web Service.")
    else:
        print("BOT_TOKEN not set; running web server only.")


async def on_cleanup(app: web.Application) -> None:
    for task in app.get("bot_tasks") or []:
        task.cancel()
    if app.get("bot_tasks"):
        await asyncio.gather(*app["bot_tasks"], return_exceptions=True)
    await app["http"].close()
    await app["pool"].close()


def create_app() -> web.Application:
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", handle_index)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/api/stats", handle_stats)
    app.router.add_get("/api/admin/gate", handle_admin_gate)
    app.router.add_post("/api/auth/code", handle_auth_code)
    app.router.add_get("/api/me/summary", handle_me_summary)
    app.router.add_post("/api/consents", handle_consents)
    app.router.add_get("/api/catalog", handle_catalog)
    app.router.add_get("/api/gifts/official", handle_official_gifts)
    app.router.add_get("/api/profile", handle_profile)
    app.router.add_get("/api/inventory", handle_inventory)
    app.router.add_post("/api/tag/equip", handle_tag_equip)
    app.router.add_post("/api/admin/grant", handle_admin_grant)
    app.router.add_post("/api/admin/tag", handle_admin_tag_grant)
    app.router.add_post("/api/mod/action", handle_mod_action)
    app.router.add_post("/api/trade/create", handle_trade_create)
    app.router.add_get("/api/trade/{trade_id}", handle_trade_status)
    app.router.add_get("/api/chat/global", handle_global_chat_get)
    app.router.add_post("/api/chat/global", handle_global_chat_post)
    app.router.add_post("/api/ask", handle_ask)
    app.router.add_static("/", path=".", show_index=False)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
