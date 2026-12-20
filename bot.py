import asyncio
import os
import time
import aiohttp
import db

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
MOD_CHAT_ID = int(os.getenv("MOD_CHAT_ID", "0") or "0")
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"

CATALOG_NAMES = {
    "gift_crown": "Корона Pulse",
    "gift_rocket": "Ракета Дропа",
    "gift_gem": "Кристалл",
}


async def tg_post(session: aiohttp.ClientSession, method: str, payload: dict) -> dict:
    async with session.post(f"{API_BASE}/{method}", json=payload, timeout=15) as resp:
        return await resp.json(content_type=None)


async def apply_chat_moderation(session: aiohttp.ClientSession, action: str, target_id: int, minutes: int = 15) -> str:
    if not MOD_CHAT_ID or target_id <= 0:
        return "dry-run"
    now = int(time.time())
    if action == "mute":
        res = await tg_post(session, "restrictChatMember", {
            "chat_id": MOD_CHAT_ID,
            "user_id": target_id,
            "permissions": {"can_send_messages": False},
            "until_date": now + max(1, minutes) * 60,
        })
        return "tg-ok" if res.get("ok") else f"tg-err:{res.get('description')}"
    if action == "unmute":
        res = await tg_post(session, "restrictChatMember", {
            "chat_id": MOD_CHAT_ID,
            "user_id": target_id,
            "permissions": {
                "can_send_messages": True,
                "can_send_audios": True,
                "can_send_documents": True,
                "can_send_photos": True,
                "can_send_videos": True,
                "can_send_other_messages": True,
            },
        })
        return "tg-ok" if res.get("ok") else f"tg-err:{res.get('description')}"
    if action == "ban":
        res = await tg_post(session, "banChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_id})
        return "tg-ok" if res.get("ok") else f"tg-err:{res.get('description')}"
    if action == "unban":
        res = await tg_post(session, "unbanChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_id, "only_if_banned": True})
        return "tg-ok" if res.get("ok") else f"tg-err:{res.get('description')}"
    if action == "kick":
        res = await tg_post(session, "banChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_id})
        await tg_post(session, "unbanChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_id, "only_if_banned": True})
        return "tg-ok" if res.get("ok") else f"tg-err:{res.get('description')}"
    return "noop"


async def dispatch_trades_loop(pool, session: aiohttp.ClientSession) -> None:
    while True:
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM trades WHERE status = 'pending' AND tg_message_sent = FALSE ORDER BY created_at ASC"
                )
            for tr in rows:
                recipient = await db.ensure_user(pool, tr["to_tg_id"])
                if not recipient["consent_notify"]:
                    async with pool.acquire() as conn:
                        await conn.execute(
                            "UPDATE trades SET tg_message_sent = TRUE, updated_at = $2 WHERE id = $1",
                            tr["id"], int(time.time()),
                        )
                    continue
                gift_name = CATALOG_NAMES.get(tr["gift_key"], tr["gift_key"])
                keyboard = {
                    "inline_keyboard": [[
                        {"text": "✅ ОК", "callback_data": f"tr_ok:{tr['id']}"},
                        {"text": "❌ Отмена", "callback_data": f"tr_no:{tr['id']}"},
                    ]]
                }
                res = await tg_post(session, "sendMessage", {
                    "chat_id": tr["to_tg_id"],
                    "text": f"🎁 Подарок <b>{gift_name}</b> от <code>{tr['from_tg_id']}</code>.\nНажми ОК для перевода.",
                    "parse_mode": "HTML",
                    "reply_markup": keyboard,
                })
                if res.get("ok"):
                    async with pool.acquire() as conn:
                        await conn.execute(
                            "UPDATE trades SET tg_message_sent = TRUE, updated_at = $2 WHERE id = $1",
                            tr["id"], int(time.time()),
                        )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("dispatch error:", e)
        await asyncio.sleep(1.5)


async def handle_command(pool, session: aiohttp.ClientSession, msg: dict) -> None:
    text = (msg.get("text") or "").strip()
    chat_id = msg["chat"]["id"]
    from_user = msg.get("from") or {}
    actor_id = int(from_user.get("id") or 0)
    await db.ensure_user(pool, actor_id, username=str(from_user.get("username") or ""), first_name=str(from_user.get("first_name") or ""))

    if text.startswith("/start"):
        kb = []
        if WEBAPP_URL.startswith("https://"):
            kb.append([{"text": "🚀 Открыть PulseDrop Mini App", "web_app": {"url": WEBAPP_URL}}])
        await tg_post(session, "sendMessage", {
            "chat_id": chat_id,
            "text": (
                "PulseDrop v6.1 готов!\n"
                f"Твой Telegram ID: <code>{actor_id}</code>\n"
                "Для входа в кабинет на сайте используй <b>/login</b> (код на 10 минут).\n\n"
                "Команды: /login, /participate, /me, /tag &lt;TEG&gt;\n"
                "Админ: /mute, /unmute, /kick, /ban, /unban, /warn, /taggrant"
            ),
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": kb} if kb else None,
        })
        return

    if text.startswith("/login"):
        code = await db.create_login_code(pool, actor_id, ttl_sec=600)
        await tg_post(session, "sendMessage", {
            "chat_id": chat_id,
            "text": f"🔐 Одноразовый код входа в кабинет: <code>{code}</code>\nДействует 10 минут.",
            "parse_mode": "HTML",
        })
        return

    if text.startswith("/participate"):
        res = await db.award_participation(pool, actor_id, xp_gain=35, reason="bot_participate")
        extra = f"\nОткрыты теги: {', '.join(res['unlocked'])}" if res["unlocked"] else ""
        await tg_post(session, "sendMessage", {
            "chat_id": chat_id,
            "text": f"Участие засчитано! XP: <b>{res['xp']}</b>, теги: <code>{', '.join(res['tags']) or 'нет'}</code>{extra}",
            "parse_mode": "HTML",
        })
        return

    if text.startswith("/me"):
        u = await db.ensure_user(pool, actor_id)
        await tg_post(session, "sendMessage", {
            "chat_id": chat_id,
            "text": f"ID: <code>{actor_id}</code>\nXP: <b>{u['xp']}</b>\nТег: <code>{u['active_tag'] or 'нет'}</code>\nВарны: <b>{u['warns']}</b>",
            "parse_mode": "HTML",
        })
        return

    if text.startswith("/tag "):
        tag = text.split(maxsplit=1)[1]
        _, info = await db.equip_tag(pool, actor_id, tag)
        await tg_post(session, "sendMessage", {"chat_id": chat_id, "text": info})
        return

    parts = text.split()
    cmd = parts[0].lower()
    if cmd in {"/mute", "/unmute", "/kick", "/ban", "/unban", "/warn", "/taggrant"}:
        if not db.is_admin(actor_id):
            await tg_post(session, "sendMessage", {"chat_id": chat_id, "text": "Нет прав админа."})
            return
        if cmd == "/taggrant" and len(parts) >= 3:
            target = int(parts[1])
            tag = parts[2]
            res = await db.grant_tag(pool, actor_id, target, tag, equip=True)
            await tg_post(session, "sendMessage", {"chat_id": chat_id, "text": f"Тег {tag} выдан {target}. Активный: {res['active_tag']}"})
            return
        if len(parts) >= 2:
            target = int(parts[1])
            minutes = int(parts[2]) if (cmd == "/mute" and len(parts) >= 3 and parts[2].isdigit()) else 15
            action = cmd.lstrip("/")
            sync_status = await apply_chat_moderation(session, action, target, minutes)
            now = int(time.time())
            async with pool.acquire() as conn:
                if action == "mute":
                    await conn.execute("UPDATE users SET muted_until = $2 WHERE tg_id = $1", target, now + minutes * 60)
                elif action == "unmute":
                    await conn.execute("UPDATE users SET muted_until = 0 WHERE tg_id = $1", target)
                elif action == "ban":
                    await conn.execute("UPDATE users SET banned = TRUE WHERE tg_id = $1", target)
                elif action == "unban":
                    await conn.execute("UPDATE users SET banned = FALSE, muted_until = 0 WHERE tg_id = $1", target)
                elif action == "warn":
                    await conn.execute("UPDATE users SET warns = warns + 1 WHERE tg_id = $1", target)
                await conn.execute(
                    "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, $3, $4, $5)",
                    actor_id, target, action, f"bot:{sync_status}", now,
                )
            await tg_post(session, "sendMessage", {"chat_id": chat_id, "text": f"Готово: {action} -> {target} ({sync_status})"})


async def polling_loop(pool, session: aiohttp.ClientSession) -> None:
    offset = 0
    while True:
        try:
            async with session.get(f"{API_BASE}/getUpdates", params={"offset": offset, "timeout": 25}, timeout=35) as resp:
                data = await resp.json(content_type=None)
            for upd in data.get("result") or []:
                offset = upd["update_id"] + 1
                if upd.get("message"):
                    await handle_command(pool, session, upd["message"])
                    continue
                cq = upd.get("callback_query")
                if not cq:
                    continue
                payload = cq.get("data", "")
                if payload.startswith("tr_ok:") or payload.startswith("tr_no:"):
                    accept = payload.startswith("tr_ok:")
                    trade_id = payload.split(":", 1)[1]
                    actor_id = int(cq["from"]["id"])
                    now = int(time.time())
                    async with pool.acquire() as conn:
                        async with conn.transaction():
                            tr = await conn.fetchrow("SELECT * FROM trades WHERE id = $1 FOR UPDATE", trade_id)
                            if not tr or tr["status"] != "pending" or tr["to_tg_id"] != actor_id:
                                await tg_post(session, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Недоступно", "show_alert": True})
                                continue
                            if accept:
                                await conn.execute("UPDATE gifts SET owner_tg_id = $2, locked = FALSE WHERE id = $1", tr["gift_id"], tr["to_tg_id"])
                                await conn.execute("UPDATE trades SET status = 'completed', updated_at = $2 WHERE id = $1", trade_id, now)
                                msg_txt = "Подарок переведён!"
                            else:
                                await conn.execute("UPDATE gifts SET locked = FALSE WHERE id = $1", tr["gift_id"])
                                await conn.execute("UPDATE trades SET status = 'cancelled', updated_at = $2 WHERE id = $1", trade_id, now)
                                msg_txt = "Трейд отменён."
                    await db.award_participation(pool, actor_id, xp_gain=20, reason="trade_resolve")
                    await tg_post(session, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": msg_txt})
                    sender = await db.ensure_user(pool, tr["from_tg_id"])
                    if sender["consent_notify"]:
                        gift_name = CATALOG_NAMES.get(tr["gift_key"], tr["gift_key"])
                        final_txt = f"✅ Подарок <b>{gift_name}</b> переведён." if accept else f"❌ Трейд <b>{gift_name}</b> отменён."
                        await tg_post(session, "sendMessage", {"chat_id": tr["from_tg_id"], "text": final_txt, "parse_mode": "HTML"})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("polling error:", e)
            await asyncio.sleep(2)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required")
    pool = await db.create_pool()
    await db.init_schema(pool)
    try:
        async with aiohttp.ClientSession() as session:
            await asyncio.gather(dispatch_trades_loop(pool, session), polling_loop(pool, session))
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
