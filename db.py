import hmac
import hashlib
import json
import os
import secrets
import time
import urllib.parse
from typing import Any
import asyncpg

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
MOD_CHAT_ID = int(os.getenv("MOD_CHAT_ID", "0") or "0")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    tg_id BIGINT PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    xp INTEGER NOT NULL DEFAULT 0,
    active_tag TEXT NOT NULL DEFAULT '',
    tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    muted_until BIGINT NOT NULL DEFAULT 0,
    banned BOOLEAN NOT NULL DEFAULT FALSE,
    warns INTEGER NOT NULL DEFAULT 0,
    consent_metrics BOOLEAN NOT NULL DEFAULT TRUE,
    consent_notify BOOLEAN NOT NULL DEFAULT TRUE,
    consent_show_tag BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS login_tokens (
    code TEXT PRIMARY KEY,
    tg_id BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    used BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS gifts (
    id TEXT PRIMARY KEY,
    gift_key TEXT NOT NULL,
    owner_tg_id BIGINT NOT NULL,
    locked BOOLEAN NOT NULL DEFAULT FALSE,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,
    gift_id TEXT NOT NULL,
    gift_key TEXT NOT NULL,
    from_tg_id BIGINT NOT NULL,
    to_tg_id BIGINT NOT NULL,
    status TEXT NOT NULL,
    tg_message_sent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS global_messages (
    id BIGSERIAL PRIMARY KEY,
    sender_tg_id BIGINT NOT NULL DEFAULT 0,
    sender_name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'web',
    text TEXT NOT NULL,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS mod_logs (
    id BIGSERIAL PRIMARY KEY,
    actor_tg_id BIGINT NOT NULL,
    target_tg_id BIGINT NOT NULL DEFAULT 0,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at BIGINT NOT NULL
);
"""

MIGRATIONS_SQL = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_metrics BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_notify BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_show_tag BOOLEAN NOT NULL DEFAULT TRUE",
]


def verify_init_data(init_data: str, max_age_sec: int = 86400) -> dict[str, Any] | None:
    if not init_data or not BOT_TOKEN:
        return None
    parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", "")
    if not received_hash:
        return None
    auth_date = int(parsed.get("auth_date", "0") or "0")
    if auth_date <= 0 or (int(time.time()) - auth_date) > max_age_sec:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, received_hash):
        return None
    user_raw = parsed.get("user", "")
    user_obj = json.loads(user_raw) if user_raw else {}
    return {"raw": parsed, "user": user_obj, "auth_date": auth_date}


def is_admin(tg_id: int) -> bool:
    return tg_id in ADMIN_IDS


async def create_pool() -> asyncpg.Pool:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    return await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=8)


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
        for sql in MIGRATIONS_SQL:
            await conn.execute(sql)


async def ensure_user(pool: asyncpg.Pool, tg_id: int, username: str = "", first_name: str = "") -> dict[str, Any]:
    now = int(time.time())
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", tg_id)
        if not row:
            await conn.execute(
                """
                INSERT INTO users (tg_id, username, first_name, xp, active_tag, tags_json, updated_at)
                VALUES ($1, $2, $3, 0, '', '[]'::jsonb, $4)
                """,
                tg_id, username, first_name, now,
            )
            row = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", tg_id)
        elif username or first_name:
            await conn.execute(
                """
                UPDATE users
                SET username = COALESCE(NULLIF($2, ''), username),
                    first_name = COALESCE(NULLIF($3, ''), first_name),
                    updated_at = $4
                WHERE tg_id = $1
                """,
                tg_id, username, first_name, now,
            )
            row = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", tg_id)
        data = dict(row)
        tags = data.get("tags_json")
        if isinstance(tags, str):
            tags = json.loads(tags)
        data["tags"] = list(tags or [])
        return data


async def create_login_code(pool: asyncpg.Pool, tg_id: int, ttl_sec: int = 600) -> str:
    await ensure_user(pool, tg_id)
    now = int(time.time())
    code = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8].upper()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO login_tokens (code, tg_id, expires_at, used) VALUES ($1, $2, $3, FALSE)",
            code, tg_id, now + ttl_sec,
        )
    return code


async def consume_login_code(pool: asyncpg.Pool, code: str) -> int | None:
    clean = code.strip().upper()
    if not clean:
        return None
    now = int(time.time())
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM login_tokens WHERE code = $1 FOR UPDATE",
                clean,
            )
            if not row or row["used"] or row["expires_at"] < now:
                return None
            await conn.execute("UPDATE login_tokens SET used = TRUE WHERE code = $1", clean)
            return int(row["tg_id"])


async def update_consents(
    pool: asyncpg.Pool,
    tg_id: int,
    consent_metrics: bool,
    consent_notify: bool,
    consent_show_tag: bool,
) -> dict[str, bool]:
    await ensure_user(pool, tg_id)
    now = int(time.time())
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE users
            SET consent_metrics = $2,
                consent_notify = $3,
                consent_show_tag = $4,
                updated_at = $5
            WHERE tg_id = $1
            """,
            tg_id, bool(consent_metrics), bool(consent_notify), bool(consent_show_tag), now,
        )
    return {
        "consent_metrics": bool(consent_metrics),
        "consent_notify": bool(consent_notify),
        "consent_show_tag": bool(consent_show_tag),
    }


async def award_participation(pool: asyncpg.Pool, tg_id: int, xp_gain: int = 25, reason: str = "activity") -> dict[str, Any]:
    await ensure_user(pool, tg_id)
    now = int(time.time())
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE users SET xp = xp + $2, updated_at = $3 WHERE tg_id = $1 RETURNING *",
            tg_id, xp_gain, now,
        )
        tags = row["tags_json"]
        if isinstance(tags, str):
            tags = json.loads(tags)
        tags_list = list(tags or [])
        unlocked: list[str] = []
        milestones = [
            (50, "ACTIVE"),
            (150, "DROPPER"),
            (300, "LEGEND"),
        ]
        for threshold, tag in milestones:
            if row["xp"] >= threshold and tag not in tags_list:
                tags_list.append(tag)
                unlocked.append(tag)
        active_tag = row["active_tag"]
        if unlocked and not active_tag:
            active_tag = unlocked[-1]
        await conn.execute(
            "UPDATE users SET tags_json = $2::jsonb, active_tag = $3 WHERE tg_id = $1",
            tg_id, json.dumps(tags_list), active_tag,
        )
        if row["consent_metrics"]:
            await conn.execute(
                "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, 'xp', $3, $4)",
                tg_id, tg_id, f"+{xp_gain} ({reason}) unlocked={unlocked}", now,
            )
    return {"xp": row["xp"], "tags": tags_list, "active_tag": active_tag, "unlocked": unlocked}


async def grant_tag(pool: asyncpg.Pool, actor_tg_id: int, target_tg_id: int, tag: str, equip: bool = True) -> dict[str, Any]:
    clean_tag = tag.strip().upper()[:24]
    await ensure_user(pool, target_tg_id)
    now = int(time.time())
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT tags_json, active_tag FROM users WHERE tg_id = $1", target_tg_id)
        tags = row["tags_json"]
        if isinstance(tags, str):
            tags = json.loads(tags)
        tags_list = list(tags or [])
        if clean_tag and clean_tag not in tags_list:
            tags_list.append(clean_tag)
        active_tag = clean_tag if (equip and clean_tag) else (row["active_tag"] or "")
        await conn.execute(
            "UPDATE users SET tags_json = $2::jsonb, active_tag = $3, updated_at = $4 WHERE tg_id = $1",
            target_tg_id, json.dumps(tags_list), active_tag, now,
        )
        await conn.execute(
            "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, 'tag_grant', $3, $4)",
            actor_tg_id, target_tg_id, clean_tag, now,
        )
    return {"tags": tags_list, "active_tag": active_tag}


async def equip_tag(pool: asyncpg.Pool, tg_id: int, tag: str) -> tuple[bool, str]:
    clean_tag = tag.strip().upper()[:24]
    user = await ensure_user(pool, tg_id)
    if clean_tag and clean_tag not in user["tags"]:
        return False, f"Тег {clean_tag} ещё не открыт"
    async with pool.acquire() as conn:
        await conn.execute("UPDATE users SET active_tag = $2 WHERE tg_id = $1", tg_id, clean_tag)
    return True, f"Активный тег: {clean_tag or 'нет'}"


async def get_stats(pool: asyncpg.Pool) -> dict[str, int]:
    async with pool.acquire() as conn:
        users = await conn.fetchval("SELECT COUNT(*) FROM users") or 0
        gifts = await conn.fetchval("SELECT COUNT(*) FROM gifts") or 0
        trades_total = await conn.fetchval("SELECT COUNT(*) FROM trades") or 0
        trades_pending = await conn.fetchval("SELECT COUNT(*) FROM trades WHERE status = 'pending'") or 0
        messages = await conn.fetchval("SELECT COUNT(*) FROM global_messages") or 0
        mod_actions = await conn.fetchval("SELECT COUNT(*) FROM mod_logs") or 0
    return {
        "users": int(users),
        "gifts": int(gifts),
        "trades_total": int(trades_total),
        "trades_pending": int(trades_pending),
        "messages": int(messages),
        "mod_actions": int(mod_actions),
    }


async def get_user_summary(pool: asyncpg.Pool, tg_id: int, days: int = 30) -> dict[str, Any]:
    user = await ensure_user(pool, tg_id)
    clamped_days = max(1, min(90, int(days)))
    now = int(time.time())
    since = now - clamped_days * 86400
    day_start = (now // 86400) * 86400 - (clamped_days - 1) * 86400

    async with pool.acquire() as conn:
        msgs_30d = await conn.fetchval(
            "SELECT COUNT(*) FROM global_messages WHERE sender_tg_id = $1 AND created_at >= $2",
            tg_id, since,
        ) or 0
        trades_sent_30d = await conn.fetchval(
            "SELECT COUNT(*) FROM trades WHERE from_tg_id = $1 AND created_at >= $2",
            tg_id, since,
        ) or 0
        trades_recv_30d = await conn.fetchval(
            "SELECT COUNT(*) FROM trades WHERE to_tg_id = $1 AND created_at >= $2",
            tg_id, since,
        ) or 0
        trades_done_30d = await conn.fetchval(
            "SELECT COUNT(*) FROM trades WHERE (from_tg_id = $1 OR to_tg_id = $1) AND status = 'completed' AND updated_at >= $2",
            tg_id, since,
        ) or 0
        gifts_total = await conn.fetchval("SELECT COUNT(*) FROM gifts WHERE owner_tg_id = $1", tg_id) or 0
        gifts_locked = await conn.fetchval("SELECT COUNT(*) FROM gifts WHERE owner_tg_id = $1 AND locked = TRUE", tg_id) or 0
        logs_rows = await conn.fetch(
            "SELECT id, action, detail, created_at FROM mod_logs WHERE target_tg_id = $1 AND created_at >= $2 ORDER BY id DESC LIMIT 12",
            tg_id, since,
        )
        daily_rows = await conn.fetch(
            """
            SELECT ((created_at / 86400) * 86400) AS bucket, COUNT(*) AS cnt
            FROM global_messages
            WHERE sender_tg_id = $1 AND created_at >= $2
            GROUP BY bucket
            """,
            tg_id, day_start,
        )

    bucket_map = {int(r["bucket"]): int(r["cnt"]) for r in daily_rows}
    series = []
    for i in range(clamped_days):
        b = day_start + i * 86400
        series.append({"ts": b, "count": bucket_map.get(b, 0)})

    xp = int(user["xp"])
    milestones = [(50, "ACTIVE"), (150, "DROPPER"), (300, "LEGEND")]
    next_milestone = None
    for threshold, name in milestones:
        if xp < threshold:
            next_milestone = {"tag": name, "target_xp": threshold, "pct": min(100, int(xp * 100 / threshold))}
            break
    if not next_milestone:
        next_milestone = {"tag": "MAX", "target_xp": 300, "pct": 100}

    return {
        "days": clamped_days,
        "consent_metrics": bool(user["consent_metrics"]),
        "consent_notify": bool(user["consent_notify"]),
        "consent_show_tag": bool(user["consent_show_tag"]),
        "xp": xp,
        "tags": user["tags"],
        "active_tag": user["active_tag"],
        "warns": int(user["warns"]),
        "banned": bool(user["banned"]),
        "muted_until": int(user["muted_until"]),
        "next_milestone": next_milestone,
        "metrics_30d": {
            "messages": int(msgs_30d) if user["consent_metrics"] else None,
            "trades_sent": int(trades_sent_30d),
            "trades_received": int(trades_recv_30d),
            "trades_completed": int(trades_done_30d),
            "gifts_total": int(gifts_total),
            "gifts_locked": int(gifts_locked),
            "mod_events": len(logs_rows),
        },
        "daily_series": series if user["consent_metrics"] else [],
        "recent_logs": [dict(r) for r in logs_rows] if user["consent_metrics"] else [],
    }
