import asyncio
import os
import time
import uuid
import aiohttp
from aiohttp import web
import db
import bot as bot_mod

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CATALOG = {
    "gift_crown": {"name": "Корона", "emoji": "👑"},
    "gift_rocket": {"name": "Ракета", "emoji": "🚀"},
    "gift_gem": {"name": "Кристалл", "emoji": "💎"},
}

_CACHE: dict[str, tuple[float, dict]] = {}


def cached_get(key: str, ttl: float):
    item = _CACHE.get(key)
    if item and time.monotonic() < item[0]:
        return item[1]
    return None


def cached_set(key: str, val: dict, ttl: float):
    _CACHE[key] = (time.monotonic() + ttl, val)


def auth(request: web.Request) -> tuple[int, str, bool]:
    v = db.verify_init_data(request.headers.get("X-Telegram-Init-Data", "").strip())
    if not v:
        return 0, "", False
    u = v.get("user") or {}
    uid = int(u.get("id") or 0)
    return uid, str(u.get("username") or ""), uid > 0


async def handle_stats(req):
    hit = cached_get("stats", 4.0)
    if hit is not None:
        return web.json_response({"ok": True, "stats": hit})
    st = await db.get_stats(req.app["pool"])
    cached_set("stats", st, 4.0)
    return web.json_response({"ok": True, "stats": st})


async def handle_lb(req):
    hit = cached_get("lb", 5.0)
    if hit is not None:
        return web.json_response({"ok": True, "lb": hit})
    lb = await db.get_leaderboards(req.app["pool"], 10)
    cached_set("lb", lb, 5.0)
    return web.json_response({"ok": True, "lb": lb})


async def handle_profile(req):
    uid, uname, ok = auth(req)
    if not ok:
        return web.json_response({"ok": True, "guest": True, "profile": None})
    return web.json_response({"ok": True, "guest": False, "profile": await db.ensure_user(req.app["pool"], uid, uname)})


async def handle_inventory(req):
    uid, _, ok = auth(req)
    if not ok:
        return web.json_response({"ok": True, "items": []})
    async with req.app["pool"].acquire() as conn:
        rows = await conn.fetch("SELECT id, gift_key, locked FROM gifts WHERE owner_tg_id = $1 ORDER BY created_at DESC LIMIT 50", uid)
    items = [{**dict(r), **CATALOG.get(r["gift_key"], {"name": r["gift_key"], "emoji": "🎁"})} for r in rows]
    return web.json_response({"ok": True, "items": items})


async def handle_trade(req):
    uid, _, ok = auth(req)
    if not ok:
        return web.json_response({"ok": False, "error": "Трейды доступны в Telegram Mini App"}, status=403)
    d = await req.json()
    gift_id, to_id = str(d.get("gift_id") or ""), int(d.get("to_tg_id") or 0)
    if not gift_id or to_id <= 0 or to_id == uid:
        return web.json_response({"ok": False, "error": "Проверь данные"}, status=400)
    tr_id = f"tr_{uuid.uuid4().hex[:8]}"
    async with req.app["pool"].acquire() as conn:
        async with conn.transaction():
            g = await conn.fetchrow("SELECT * FROM gifts WHERE id = $1 FOR UPDATE", gift_id)
            if not g or g["owner_tg_id"] != uid or g["locked"]:
                return web.json_response({"ok": False, "error": "Подарок недоступен"}, status=409)
            await conn.execute("UPDATE gifts SET locked = TRUE WHERE id = $1", gift_id)
            await conn.execute(
                "INSERT INTO trades (id, gift_id, gift_key, from_tg_id, to_tg_id, status, tg_message_sent, created_at) VALUES ($1, $2, $3, $4, $5, 'pending', FALSE, $6)",
                tr_id, gift_id, g["gift_key"], uid, to_id, int(time.time()),
            )
    _CACHE.pop("stats", None)
    return web.json_response({"ok": True, "trade_id": tr_id})


async def handle_chat_get(req):
    hit = cached_get("chat", 2.0)
    if hit is not None:
        return web.json_response({"ok": True, "messages": hit})
    async with req.app["pool"].acquire() as conn:
        rows = await conn.fetch(
            "SELECT m.id, m.sender_name, m.text, COALESCE(u.active_tag, '') AS tag FROM global_messages m LEFT JOIN users u ON u.tg_id = m.sender_tg_id ORDER BY m.id DESC LIMIT 50"
        )
    msgs = [dict(r) for r in reversed(rows)]
    cached_set("chat", msgs, 2.0)
    return web.json_response({"ok": True, "messages": msgs})


async def handle_chat_post(req):
    uid, uname, ok = auth(req)
    d = await req.json()
    text = str(d.get("text") or "").strip()[:400]
    if not text:
        return web.json_response({"ok": False, "error": "Пусто"}, status=400)
    nick = str(d.get("nick") or "").strip()[:24]
    if ok:
        u = await db.ensure_user(req.app["pool"], uid, uname)
        if u["banned"] or u["muted_until"] > int(time.time()):
            return web.json_response({"ok": False, "error": "Бан или мут"}, status=403)
        await db.add_xp(req.app["pool"], uid, 10)
        name = f"@{uname}" if uname else f"User#{uid}"
    else:
        name = nick or "WebGuest"
    async with req.app["pool"].acquire() as conn:
        await conn.execute(
            "INSERT INTO global_messages (sender_tg_id, sender_name, text, created_at) VALUES ($1, $2, $3, $4)",
            uid, name, text, int(time.time()),
        )
    _CACHE.pop("chat", None)
    _CACHE.pop("stats", None)
    _CACHE.pop("lb", None)
    return web.json_response({"ok": True})


async def on_startup(app):
    app["pool"] = await db.create_pool()
    await db.init_schema(app["pool"])
    app["http"] = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=20))
    app["bot_tasks"] = (
        [
            asyncio.create_task(bot_mod.dispatch_trades_loop(app["pool"], app["http"])),
            asyncio.create_task(bot_mod.polling_loop(app["pool"], app["http"])),
        ]
        if BOT_TOKEN
        else []
    )


async def on_cleanup(app):
    for t in app.get("bot_tasks") or []:
        t.cancel()
    if app.get("bot_tasks"):
        await asyncio.gather(*app["bot_tasks"], return_exceptions=True)
    await app["http"].close()
    await app["pool"].close()


def create_app():
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", lambda r: web.FileResponse("index.html"))
    app.router.add_get("/healthz", lambda r: web.json_response({"ok": True}))
    app.router.add_get("/api/stats", handle_stats)
    app.router.add_get("/api/leaderboards", handle_lb)
    app.router.add_get("/api/profile", handle_profile)
    app.router.add_get("/api/inventory", handle_inventory)
    app.router.add_post("/api/trade/create", handle_trade)
    app.router.add_get("/api/chat/global", handle_chat_get)
    app.router.add_post("/api/chat/global", handle_chat_post)
    app.router.add_static("/", path=".", show_index=False)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
