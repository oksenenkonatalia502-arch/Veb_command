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
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN missing"}
    try:
        async with http.post(f"{API_BASE}/{method}", json=payload, timeout=15) as resp:
            return await resp.json(content_type=None)
    except Exception as exc:
        return {"ok": False, "description": str(exc)}


async def send_message(http: aiohttp.ClientSession, chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return await tg_call(http, "sendMessage", payload)


async def answer_callback(http: aiohttp.ClientSession, callback_id: str, text: str = "", show_alert: bool = False) -> None:
    await tg_call(http, "answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200], "show_alert": show_alert})


async def apply_chat_moderation(http: aiohttp.ClientSession, action: str, target_tg_id: int, minutes: int = 15) -> str:
    if not MOD_CHAT_ID or not BOT_TOKEN:
        return "no_mod_chat"
    now = int(time.time())
    if action == "mute":
        res = await tg_call(http, "restrictChatMember", {
            "chat_id": MOD_CHAT_ID,
            "user_id": target_tg_id,
            "permissions": {"can_send_messages": False},
            "until_date": now + max(1, minutes) * 60,
        })
        return "muted" if res.get("ok") else f"err:{res.get('description')}"
    if action == "unmute":
        res = await tg_call(http, "restrictChatMember", {
            "chat_id": MOD_CHAT_ID,
            "user_id": target_tg_id,
            "permissions": {
                "can_send_messages": True,
                "can_send_audios": True,
                "can_send_documents": True,
                "can_send_photos": True,
                "can_send_videos": True,
                "can_send_other_messages": True,
                "can_add_web_page_previews": True,
            },
        })
        return "unmuted" if res.get("ok") else f"err:{res.get('description')}"
    if action == "kick":
        res = await tg_call(http, "banChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_tg_id, "until_date": now + 45})
        return "kicked" if res.get("ok") else f"err:{res.get('description')}"
    if action == "ban":
        res = await tg_call(http, "banChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_tg_id})
        return "banned" if res.get("ok") else f"err:{res.get('description')}"
    if action == "unban":
        res = await tg_call(http, "unbanChatMember", {"chat_id": MOD_CHAT_ID, "user_id": target_tg_id, "only_if_banned": True})
        return "unbanned" if res.get("ok") else f"err:{res.get('description')}"
    return "noop"


def main_keyboard() -> dict:
    return {
        "keyboard": [
            [{"text": "⚡ Участвовать"}, {"text": "📊 Кабинет 30д"}],
            [{"text": "🏆 Топы"}, {"text": "🔑 Код /login"}],
        ],
        "resize_keyboard": True,
    }


def webapp_markup() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "Открыть PulseDrop Mini App", "web_app": {"url": WEBAPP_URL}}],
        ]
    }


async def handle_command(pool, http: aiohttp.ClientSession, chat_id: int, user: dict, text: str) -> None:
    uid = int(user.get("id") or 0)
    username = str(user.get("username") or "")
    await db.ensure_user(pool, uid, username=username)

    parts = text.strip().split()
    cmd = parts[0].lower().split("@")[0]

    if cmd in {"/start", "/menu"}:
        await send_message(
            http,
            chat_id,
            "<b>PulseDrop Bot</b>\n"
            "• /participate — XP и теги\n"
            "• /me — кабинет за 30 дней\n"
            "• /top — лидерборды (CHAMPION, БОЛТЛИВЫЙ, LEGEND)\n"
            "• /login — код входа в веб\n"
            "• /inventory — подарки\n"
            "• /send &lt;tg_id&gt; &lt;gift_id&gt; — трейд\n"
            "• /tag &lt;TEG&gt; — надеть тег\n"
            "• /say &lt;текст&gt; — в глобал-чат",
            reply_markup={
                "inline_keyboard": [
                    [{"text": "Открыть Mini App", "web_app": {"url": WEBAPP_URL}}],
                    [{"text": "⚡ Участвовать", "callback_data": "act:participate"}, {"text": "🏆 Топы", "callback_data": "act:top"}],
                ]
            },
        )
        return

    if cmd == "/participate" or text == "⚡ Участвовать":
        info = await db.award_participation(pool, uid, xp_gain=25, reason="bot_participate")
        unlocked = f"\nОткрыты теги: <b>{', '.join(info['unlocked'])}</b>" if info["unlocked"] else ""
        await send_message(http, chat_id, f"+25 XP! Всего: <b>{info['xp']}</b>{unlocked}", reply_markup=main_keyboard())
        return

    if cmd == "/login" or text == "🔑 Код /login":
        code = await db.create_login_code(pool, uid, ttl_sec=600)
        await send_message(http, chat_id, f"Код входа (10 мин): <code>{code}</code>")
        return

    if cmd in {"/top", "/lb", "/leaders"} or text == "🏆 Топы":
        lb = await db.get_leaderboards(pool, limit=5)

        def fmt_xp(rows):
            return "\n".join(f"{i}. <code>{r['tg_id']}</code> @{r['username'] or 'anon'} — <b>{r['xp']} XP</b>" for i, r in enumerate(rows, 1)) or "пока пусто"

        def fmt_msg(rows):
            return "\n".join(f"{i}. <code>{r['tg_id']}</code> {r['label']} — <b>{r['messages_count']}</b>" for i, r in enumerate(rows, 1)) or "пока пусто"

        def fmt_ban(rows):
            return "\n".join(f"{i}. <code>{r['tg_id']}</code> — <b>{r['bans_count']} банов</b>" for i, r in enumerate(rows, 1)) or "пока пусто"

        await send_message(
            http,
            chat_id,
            "<b>🏆 Лидерборды PulseDrop</b>\n\n"
            "<b>⚡ XP (1 место → CHAMPION):</b>\n" + fmt_xp(lb["xp"]) + "\n\n"
            "<b>💬 Сообщения (1 место → БОЛТЛИВЫЙ):</b>\n" + fmt_msg(lb["messages"]) + "\n\n"
            "<b>🔨 Баны (1 место → LEGEND):</b>\n" + fmt_ban(lb["bans"]),
        )
        return

    if cmd == "/me" or text == "📊 Кабинет 30д":
        s = await db.get_user_summary(pool, uid, days=30)
        m = s["metrics_30d"]
        msgs = "OFF" if m["messages"] is None else m["messages"]
        await send_message(
            http,
            chat_id,
            f"<b>Кабинет ID {uid} (30д)</b>\n"
            f"XP: <b>{s['xp']}</b> · Тег: <b>{s['active_tag'] or '—'}</b>\n"
            f"Сообщений: <b>{msgs}</b> · Сделок: <b>{m['trades_completed']}</b>\n"
            f"Подарков: <b>{m['gifts_total']}</b> (lock: {m['gifts_locked']}) · Варны: <b>{s['warns']}</b>",
            reply_markup=webapp_markup(),
        )
        return

    if cmd == "/tag" and len(parts) >= 2:
        _, msg = await db.equip_tag(pool, uid, parts[1])
        await send_message(http, chat_id, msg)
        return

    if cmd == "/inventory":
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT id, gift_key, locked FROM gifts WHERE owner_tg_id = $1 ORDER BY created_at DESC LIMIT 20", uid)
        if not rows:
            await send_message(http, chat_id, "Инвентарь пуст.")
            return
        lines = [f"• <code>{r['id']}</code> — {r['gift_key']} {'[lock]' if r['locked'] else ''}" for r in rows]
        await send_message(http, chat_id, "<b>Твои подарки:</b>\n" + "\n".join(lines))
        return

    if cmd == "/send" and len(parts) >= 3 and parts[1].isdigit():
        to_id = int(parts[1])
        gift_id = parts[2].strip()
        if to_id == uid:
            await send_message(http, chat_id, "Нельзя отправить подарок самому себе.")
            return
        now = int(time.time())
        trade_id = f"tr_{uuid.uuid4().hex[:10]}"
        async with pool.acquire() as conn:
            async with conn.transaction():
                gift = await conn.fetchrow("SELECT * FROM gifts WHERE id = $1 FOR UPDATE", gift_id)
                if not gift or gift["owner_tg_id"] != uid or gift["locked"]:
                    await send_message(http, chat_id, "Подарок недоступен или уже в сделке.")
                    return
                await conn.execute("UPDATE gifts SET locked = TRUE WHERE id = $1", gift_id)
                await conn.execute(
                    """
                    INSERT INTO trades (id, gift_id, gift_key, from_tg_id, to_tg_id, status, tg_message_sent, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, 'pending', FALSE, $6, $6)
                    """,
                    trade_id, gift_id, gift["gift_key"], uid, to_id, now,
                )
        await send_message(http, chat_id, f"Трейд <code>{trade_id}</code> создан.")
        return

    if cmd == "/say" and len(parts) >= 2:
        msg_text = text.split(None, 1)[1].strip()[:400]
        now = int(time.time())
        sender_name = f"@{username}" if username else f"User#{uid}"
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO global_messages (sender_tg_id, sender_name, source, text, created_at) VALUES ($1, $2, 'bot', $3, $4)",
                uid, sender_name, msg_text, now,
            )
        await send_message(http, chat_id, "Отправлено в глобал-чат.")
        return

    if cmd in {"/warn", "/mute", "/unmute", "/kick", "/ban", "/unban", "/grant", "/taggrant"}:
        if not db.is_admin(uid):
            await send_message(http, chat_id, "Нет прав админа.")
            return
        action = cmd.lstrip("/")
        now = int(time.time())
        if action == "grant" and len(parts) >= 2:
            gift_key = parts[1].strip()
            target = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else uid
            gift_id = f"g_{uuid.uuid4().hex[:10]}"
            async with pool.acquire() as conn:
                await conn.execute("INSERT INTO gifts (id, gift_key, owner_tg_id, locked, created_at) VALUES ($1, $2, $3, FALSE, $4)", gift_id, gift_key, target, now)
            await send_message(http, chat_id, f"Выдан <code>{gift_id}</code> ({gift_key}) -> {target}")
            return
        if action == "taggrant" and len(parts) >= 3 and parts[1].isdigit():
            target = int(parts[1])
            res = await db.grant_tag(pool, uid, target, parts[2], equip=True)
            await send_message(http, chat_id, f"Тег выдан: {res}")
            return
        if len(parts) >= 2 and parts[1].isdigit():
            target = int(parts[1])
            minutes = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 15
            sync = await apply_chat_moderation(http, action, target, minutes)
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
                    row = await conn.fetchrow("UPDATE users SET warns = warns + 1 WHERE tg_id = $1 RETURNING warns", target)
                    if row and row["warns"] >= 3:
                        await conn.execute("UPDATE users SET muted_until = $2 WHERE tg_id = $1", target, now + 3600)
                await conn.execute("INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, $3, $4, $5)", uid, target, action, f"bot min={minutes} {sync}", now)
            await send_message(http, chat_id, f"Модерация {action} -> {target} ({sync})")


async def handle_callback(pool, http: aiohttp.ClientSession, cq: dict) -> None:
    cq_id = cq.get("id", "")
    data = str(cq.get("data") or "")
    from_user = cq.get("from") or {}
    uid = int(from_user.get("id") or 0)
    chat_id = int(((cq.get("message") or {}).get("chat") or {}).get("id") or uid)

    if data == "act:participate":
        info = await db.award_participation(pool, uid, xp_gain=25, reason="btn_participate")
        await answer_callback(http, cq_id, f"+25 XP (всего {info['xp']})")
        await send_message(http, chat_id, f"XP: <b>{info['xp']}</b> · Теги: {', '.join(info['tags']) or '—'}")
        return
    if data == "act:top":
        await answer_callback(http, cq_id, "Обновляю топы")
        await handle_command(pool, http, chat_id, from_user, "/top")
        return

    if data.startswith(("trade_ok:", "trade_no:")):
        action, trade_id = data.split(":", 1)
        now = int(time.time())
        async with pool.acquire() as conn:
            async with conn.transaction():
                tr = await conn.fetchrow("SELECT * FROM trades WHERE id = $1 FOR UPDATE", trade_id)
                if not tr or tr["status"] != "pending":
                    await answer_callback(http, cq_id, "Сделка уже закрыта", show_alert=True)
                    return
                if uid != tr["to_tg_id"] and not db.is_admin(uid):
                    await answer_callback(http, cq_id, "Только получатель может ответить", show_alert=True)
                    return
                if action == "trade_ok":
                    await conn.execute("UPDATE gifts SET owner_tg_id = $1, locked = FALSE WHERE id = $2", tr["to_tg_id"], tr["gift_id"])
                    await conn.execute("UPDATE trades SET status = 'accepted', updated_at = $1 WHERE id = $2", now, trade_id)
                    await answer_callback(http, cq_id, "Подарок принят!")
                    await send_message(http, tr["from_tg_id"], f"Трейд <code>{trade_id}</code> принят.")
                else:
                    await conn.execute("UPDATE gifts SET locked = FALSE WHERE id = $1", tr["gift_id"])
                    await conn.execute("UPDATE trades SET status = 'declined', updated_at = $1 WHERE id = $2", now, trade_id)
                    await answer_callback(http, cq_id, "Сделка отклонена")
                    await send_message(http, tr["from_tg_id"], f"Трейд <code>{trade_id}</code> отклонён.")


async def dispatch_trades_loop(pool, http: aiohttp.ClientSession) -> None:
    while True:
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM trades WHERE status = 'pending' AND tg_message_sent = FALSE ORDER BY created_at ASC LIMIT 20")
            for tr in rows:
                user = await db.ensure_user(pool, tr["to_tg_id"])
                if not user.get("consent_notify", True):
                    async with pool.acquire() as conn:
                        await conn.execute("UPDATE trades SET tg_message_sent = TRUE WHERE id = $1", tr["id"])
                    continue
                kb = {"inline_keyboard": [[
                    {"text": "✅ Принять", "callback_data": f"trade_ok:{tr['id']}"},
                    {"text": "❌ Отклонить", "callback_data": f"trade_no:{tr['id']}"},
                ]]}
                res = await send_message(http, tr["to_tg_id"], f"Подарок <b>{tr['gift_key']}</b> от <code>{tr['from_tg_id']}</code>.", kb)
                if res.get("ok"):
                    async with pool.acquire() as conn:
                        await conn.execute("UPDATE trades SET tg_message_sent = TRUE WHERE id = $1", tr["id"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("dispatch_trades_loop error:", exc)
        await asyncio.sleep(4)


async def polling_loop(pool, http: aiohttp.ClientSession) -> None:
    offset = 0
    while True:
        try:
            res = await tg_call(http, "getUpdates", {"offset": offset, "timeout": 25})
            if not res.get("ok"):
                await asyncio.sleep(3)
                continue
            for upd in res.get("result") or []:
                offset = int(upd["update_id"]) + 1
                if "callback_query" in upd:
                    await handle_callback(pool, http, upd["callback_query"])
                elif "message" in upd:
                    msg = upd["message"]
                    text = str(msg.get("text") or "").strip()
                    chat_id = int((msg.get("chat") or {}).get("id") or 0)
                    user = msg.get("from") or {}
                    if text and chat_id:
                        await handle_command(pool, http, chat_id, user, text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("polling_loop error:", exc)
            await asyncio.sleep(3)
