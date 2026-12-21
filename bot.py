import asyncio
import os
import time
import uuid
import aiohttp
import db

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://veb-command.onrender.com").strip()
MOD_CHAT_ID = int(os.getenv("MOD_CHAT_ID", "0") or "0")


async def tg_call(http: aiohttp.ClientSession, method: str, payload: dict) -> dict:
    try:
        async with http.post(f"{API_BASE}/{method}", json=payload, timeout=15) as r:
            return await r.json(content_type=None)
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def send_msg(http, chat_id: int, text: str, markup: dict | None = None):
    p = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if markup:
        p["reply_markup"] = markup
    return await tg_call(http, "sendMessage", p)


async def handle_command(pool, http, chat_id: int, user: dict, text: str):
    uid = int(user.get("id") or 0)
    uname = str(user.get("username") or "")
    await db.ensure_user(pool, uid, uname)
    parts = text.strip().split()
    cmd = parts[0].lower().split("@")[0]

    if cmd in {"/start", "/menu"}:
        kb = {"inline_keyboard": [[{"text": "Открыть Mini App", "web_app": {"url": WEBAPP_URL}}]]}
        await send_msg(http, chat_id, "<b>PulseDrop Lite</b>\n/participate — +25 XP\n/top — лидерборды\n/inventory — подарки\n/say текст — в чат\n/send id gift_id — трейд", kb)
    elif cmd == "/participate":
        r = await db.add_xp(pool, uid, 25)
        await send_msg(http, chat_id, f"+25 XP! Всего: <b>{r['xp']}</b>")
    elif cmd in {"/top", "/lb"}:
        lb = await db.get_leaderboards(pool, 5)
        xp = "\n".join(f"{i}. @{r['username'] or r['tg_id']} — <b>{r['xp']} XP</b>" for i, r in enumerate(lb["xp"], 1)) or "пусто"
        ms = "\n".join(f"{i}. {r['label']} — <b>{r['cnt']}</b>" for i, r in enumerate(lb["messages"], 1)) or "пусто"
        bn = "\n".join(f"{i}. <code>{r['tg_id']}</code> — <b>{r['cnt']}</b>" for i, r in enumerate(lb["bans"], 1)) or "пусто"
        await send_msg(http, chat_id, f"<b>🏆 Топы</b>\n\n<b>⚡ XP (CHAMPION):</b>\n{xp}\n\n<b>💬 Сообщения (БОЛТЛИВЫЙ):</b>\n{ms}\n\n<b>🔨 Баны (LEGEND):</b>\n{bn}")
    elif cmd == "/inventory":
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT id, gift_key, locked FROM gifts WHERE owner_tg_id = $1 ORDER BY created_at DESC LIMIT 20", uid)
        txt = "\n".join(f"• <code>{r['id']}</code> — {r['gift_key']} {'[lock]' if r['locked'] else ''}" for r in rows) or "Инвентарь пуст."
        await send_msg(http, chat_id, txt)
    elif cmd == "/say" and len(parts) >= 2:
        msg = text.split(None, 1)[1][:400]
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO global_messages (sender_tg_id, sender_name, text, created_at) VALUES ($1, $2, $3, $4)", uid, f"@{uname}" if uname else f"User#{uid}", msg, int(time.time()))
        await send_msg(http, chat_id, "Отправлено в чат.")
    elif cmd == "/send" and len(parts) >= 3 and parts[1].isdigit():
        to_id, gift_id = int(parts[1]), parts[2]
        tr_id = f"tr_{uuid.uuid4().hex[:8]}"
        async with pool.acquire() as conn:
            async with conn.transaction():
                g = await conn.fetchrow("SELECT * FROM gifts WHERE id = $1 FOR UPDATE", gift_id)
                if not g or g["owner_tg_id"] != uid or g["locked"]:
                    return await send_msg(http, chat_id, "Подарок недоступен.")
                await conn.execute("UPDATE gifts SET locked = TRUE WHERE id = $1", gift_id)
                await conn.execute("INSERT INTO trades (id, gift_id, gift_key, from_tg_id, to_tg_id, status, tg_message_sent, created_at) VALUES ($1, $2, $3, $4, $5, 'pending', FALSE, $6)", tr_id, gift_id, g["gift_key"], uid, to_id, int(time.time()))
        await send_msg(http, chat_id, f"Трейд <code>{tr_id}</code> отправлен.")
    elif cmd in {"/ban", "/mute", "/warn", "/grant"}:
        if not db.is_admin(uid):
            return await send_msg(http, chat_id, "Нет прав.")
        now = int(time.time())
        if cmd == "/grant" and len(parts) >= 2:
            target = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else uid
            gid = f"g_{uuid.uuid4().hex[:8]}"
            async with pool.acquire() as conn:
                await conn.execute("INSERT INTO gifts (id, gift_key, owner_tg_id, locked, created_at) VALUES ($1, $2, $3, FALSE, $4)", gid, parts[1], target, now)
            return await send_msg(http, chat_id, f"Выдан <code>{gid}</code> -> {target}")
        if len(parts) >= 2 and parts[1].isdigit():
            target = int(parts[1])
            act = cmd.lstrip("/")
            async with pool.acquire() as conn:
                if act == "ban":
                    await conn.execute("UPDATE users SET banned = TRUE WHERE tg_id = $1", target)
                    if MOD_CHAT_ID:
                        await tg_call(http, "banChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target})
                elif act == "mute":
                    mins = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 15
                    await conn.execute("UPDATE users SET muted_until = $2 WHERE tg_id = $1", target, now + mins * 60)
                elif act == "warn":
                    await conn.execute("UPDATE users SET warns = warns + 1 WHERE tg_id = $1", target)
                await conn.execute("INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, created_at) VALUES ($1, $2, $3, $4)", uid, target, act, now)
            await send_msg(http, chat_id, f"OK: {act} -> {target}")


async def handle_callback(pool, http, cq: dict):
    cq_id, data, uid = cq.get("id", ""), str(cq.get("data") or ""), int((cq.get("from") or {}).get("id") or 0)
    if not data.startswith(("ok:", "no:")):
        return
    act, tr_id = data.split(":", 1)
    async with pool.acquire() as conn:
        async with conn.transaction():
            tr = await conn.fetchrow("SELECT * FROM trades WHERE id = $1 FOR UPDATE", tr_id)
            if not tr or tr["status"] != "pending" or (uid != tr["to_tg_id"] and not db.is_admin(uid)):
                return await tg_call(http, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Недоступно", "show_alert": True})
            if act == "ok":
                await conn.execute("UPDATE gifts SET owner_tg_id = $1, locked = FALSE WHERE id = $2", tr["to_tg_id"], tr["gift_id"])
                await conn.execute("UPDATE trades SET status = 'accepted' WHERE id = $1", tr_id)
            else:
                await conn.execute("UPDATE gifts SET locked = FALSE WHERE id = $1", tr["gift_id"])
                await conn.execute("UPDATE trades SET status = 'declined' WHERE id = $1", tr_id)
    await tg_call(http, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Готово!"})


async def dispatch_trades_loop(pool, http):
    while True:
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM trades WHERE status = 'pending' AND tg_message_sent = FALSE LIMIT 20")
            for tr in rows:
                kb = {"inline_keyboard": [[{"text": "✅ Принять", "callback_data": f"ok:{tr['id']}"}, {"text": "❌ Отклонить", "callback_data": f"no:{tr['id']}"}]]}
                r = await send_msg(http, tr["to_tg_id"], f"Тебе предлагают подарок <b>{tr['gift_key']}</b> от <code>{tr['from_tg_id']}</code>", kb)
                if r.get("ok"):
                    async with pool.acquire() as conn:
                        await conn.execute("UPDATE trades SET tg_message_sent = TRUE WHERE id = $1", tr["id"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("dispatch error:", e)
        await asyncio.sleep(4)


async def polling_loop(pool, http):
    offset = 0
    while True:
        try:
            res = await tg_call(http, "getUpdates", {"offset": offset, "timeout": 25})
            for upd in res.get("result") or []:
                offset = int(upd["update_id"]) + 1
                if "callback_query" in upd:
                    await handle_callback(pool, http, upd["callback_query"])
                elif "message" in upd and upd["message"].get("text"):
                    m = upd["message"]
                    await handle_command(pool, http, int(m["chat"]["id"]), m.get("from") or {}, m["text"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("poll error:", e)
            await asyncio.sleep(3)
