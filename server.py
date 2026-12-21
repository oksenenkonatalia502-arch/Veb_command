import asyncio, os, time, uuid, aiohttp
from aiohttp import web
import db, bot as bot_mod

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()


def uid_from_req(req: web.Request) -> int:
    v = db.verify_init_data(req.headers.get("X-Telegram-Init-Data", "").strip())
    if v:
        uid = int((v.get("user") or {}).get("id") or 0)
        if uid > 0:
            return uid
    raw = req.headers.get("X-Dev-Id", "").strip()
    return int(raw) if raw.isdigit() else 0


async def trade_create(req: web.Request) -> web.Response:
    uid = uid_from_req(req)
    d = await req.json()
    to_id = int(d.get("to_tg_id") or 0)
    from_gift = str(d.get("from_gift") or "").strip()[:64]
    if not uid or not to_id or uid == to_id or not from_gift:
        return web.json_response({"ok": False, "error": "Нужен свой ID, ID пары и подарок"}, status=400)
    tid = f"t_{uuid.uuid4().hex[:8]}"
    async with req.app["pool"].acquire() as conn:
        await conn.execute(
            "INSERT INTO trades (id, from_tg_id, to_tg_id, from_gift, created_at) VALUES ($1,$2,$3,$4,$5)",
            tid, uid, to_id, from_gift, int(time.time()),
        )
    return web.json_response({"ok": True, "id": tid})


async def trade_update(req: web.Request) -> web.Response:
    uid = uid_from_req(req)
    tid = req.match_info["id"]
    d = await req.json()
    gift = str(d.get("gift") or "").strip()[:64]
    agree = bool(d.get("agree", True))

    async with req.app["pool"].acquire() as conn:
        async with conn.transaction():
            t = await conn.fetchrow("SELECT * FROM trades WHERE id = $1 FOR UPDATE", tid)
            if not t:
                return web.json_response({"ok": False, "error": "Не найдено"}, status=404)
            if uid == t["from_tg_id"]:
                fg = gift or t["from_gift"]
                f_ok = agree
                await conn.execute("UPDATE trades SET from_gift=$2, from_ok=$3 WHERE id=$1", tid, fg, f_ok)
                t_ok = t["to_ok"]
            elif uid == t["to_tg_id"]:
                tg = gift or t["to_gift"]
                t_ok = agree
                await conn.execute("UPDATE trades SET to_gift=$2, to_ok=$3 WHERE id=$1", tid, tg, t_ok)
                f_ok = t["from_ok"]
            else:
                return web.json_response({"ok": False, "error": "Нет доступа"}, status=403)

            row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", tid)
            status = "agreed" if (row["from_ok"] and row["to_ok"]) else "open"
            await conn.execute("UPDATE trades SET status=$2 WHERE id=$1", tid, status)
            row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", tid)
    return web.json_response({"ok": True, "trade": dict(row)})


async def trade_get(req: web.Request) -> web.Response:
    tid = req.match_info["id"]
    async with req.app["pool"].acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", tid)
    if not row:
        return web.json_response({"ok": False, "error": "Не найдено"}, status=404)
    return web.json_response({"ok": True, "trade": dict(row)})


async def on_startup(app: web.Application):
    app["pool"] = await db.create_pool()
    await db.init_schema(app["pool"])
    app["http"] = aiohttp.ClientSession()
    app["task"] = asyncio.create_task(bot_mod.dispatch_trades_loop(app["pool"], app["http"])) if BOT_TOKEN else None


async def on_cleanup(app: web.Application):
    if app.get("task"):
        app["task"].cancel()
        await asyncio.gather(app["task"], return_exceptions=True)
    await app["http"].close()
    await app["pool"].close()


def create_app():
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", lambda r: web.FileResponse("index.html"))
    app.router.add_get("/healthz", lambda r: web.json_response({"ok": True}))
    app.router.add_post("/api/trade/create", trade_create)
    app.router.add_post("/api/trade/{id}/update", trade_update)
    app.router.add_get("/api/trade/{id}", trade_get)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
