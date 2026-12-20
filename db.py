import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qsl
import asyncpg

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

TAG_MILESTONES = [
    (50, "ACTIVE"),
    (150, "PRO"),
    (300, "LEGEND"),
]


def is_admin(tg_id: int) -> bool:
    return int(tg_id or 0) in ADMIN_IDS


def verify_init_data(init_data: str) -> dict | None:
    if not init_data or not BOT_TOKEN:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        return None
    auth_date = int(pairs.get("auth_date") or "0")
    if auth_date and int(time.time()) - auth_date > 86400:
        return None
    user_raw = pairs.get("user")
    user = json.loads(user_raw) if user_raw else {}
    return {"user": user, "auth_date": auth_date}


async def _init_conn(conn: asyncpg.Connection) -> None:
    await conn.execute("SET TIME ZONE 'UTC'")


async def create_pool() -> asyncpg.Pool:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    ssl_mode = (
        "require"
        if (
            "sslmode=require" in DATABASE_URL
            or "render.com" in DATABASE_URL
            or "neon.tech" in DATABASE_URL
            or "supabase" in DATABASE_URL
        )
        else None
    )
    return await asyncpg.create_pool(
        dsn=DATABASE_URL,
        min_size=1,
        max_size=10,
        statement_cache_size=0,
        init=_init_conn,
        ssl=ssl_mode,
    )


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                tg_id BIGINT PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                xp INTEGER NOT NULL DEFAULT 0,
                active_tag TEXT NOT NULL DEFAULT '',
                tags JSONB NOT NULL DEFAULT '[]'::jsonb,
                warns INTEGER NOT NULL DEFAULT 0,
                banned BOOLEAN NOT NULL DEFAULT FALSE,
                muted_until BIGINT NOT NULL DEFAULT 0,
                consent_metrics BOOLEAN NOT NULL DEFAULT TRUE,
                consent_notify BOOLEAN NOT NULL DEFAULT TRUE,
                consent_show_tag BOOLEAN NOT NULL DEFAULT TRUE,
                created_at BIGINT NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS gifts (
                id TEXT PRIMARY KEY,
                gift_key TEXT NOT NULL,
                owner_tg_id BIGINT NOT NULL,
                locked BOOLEAN NOT NULL DEFAULT FALSE,
                created_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS trades (
                id TEXT PRIMARY KEY,
                gift_id TEXT NOT NULL,
                gift_key TEXT NOT NULL,
                from_tg_id BIGINT NOT NULL,
                to_tg_id BIGINT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                tg_message_sent BOOLEAN NOT NULL DEFAULT FALSE,
                created_at BIGINT NOT NULL DEFAULT 0,
                updated_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS global_messages (
                id BIGSERIAL PRIMARY KEY,
                sender_tg_id BIGINT NOT NULL DEFAULT 0,
                sender_name TEXT NOT NULL DEFAULT 'Guest',
                source TEXT NOT NULL DEFAULT 'web',
                text TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS mod_logs (
                id BIGSERIAL PRIMARY KEY,
                actor_tg_id BIGINT NOT NULL,
                target_tg_id BIGINT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS xp_events (
                id BIGSERIAL PRIMARY KEY,
                tg_id BIGINT NOT NULL,
                delta INTEGER NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                created_at BIGINT NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS login_codes (
                code TEXT PRIMARY KEY,
                tg_id BIGINT NOT NULL,
                expires_at BIGINT NOT NULL,
                used BOOLEAN NOT NULL DEFAULT FALSE,
                created_at BIGINT NOT NULL DEFAULT 0
            );
            """
        )
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_metrics BOOLEAN NOT NULL DEFAULT TRUE;")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_notify BOOLEAN NOT NULL DEFAULT TRUE;")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS consent_show_tag BOOLEAN NOT NULL DEFAULT TRUE;")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_gifts_owner ON gifts (owner_tg_id);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_status ON trades (status, tg_message_sent);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_global_msg_created ON global_messages (created_at DESC);")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_xp_events_user_time ON xp_events (tg_id, created_at DESC);")


def _parse_tags(val) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val]
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except Exception:
            pass
    return []


async def ensure_user(pool: asyncpg.Pool, tg_id: int, username: str = "") -> dict:
    now = int(time.time())
    clean_user = (username or "").lstrip("@").strip()[:32]
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", tg_id)
        if not row:
            row = await conn.fetchrow(
                """
                INSERT INTO users (tg_id, username, created_at, updated_at)
                VALUES ($1, $2, $3, $3)
                ON CONFLICT (tg_id) DO UPDATE SET updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                tg_id, clean_user, now,
            )
        elif clean_user and row["username"] != clean_user:
            row = await conn.fetchrow(
                "UPDATE users SET username = $2, updated_at = $3 WHERE tg_id = $1 RETURNING *",
                tg_id, clean_user, now,
            )
    d = dict(row)
    d["tags"] = _parse_tags(d.get("tags"))
    return d


async def award_participation(pool: asyncpg.Pool, tg_id: int, xp_gain: int = 25, reason: str = "participate") -> dict:
    now = int(time.time())
    await ensure_user(pool, tg_id)
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT xp, tags, active_tag FROM users WHERE tg_id = $1 FOR UPDATE", tg_id)
            new_xp = int(row["xp"] or 0) + int(xp_gain)
            tags = _parse_tags(row["tags"])
            unlocked = []
            for req_xp, tag in TAG_MILESTONES:
                if new_xp >= req_xp and tag not in tags:
                    tags.append(tag)
                    unlocked.append(tag)
            active_tag = row["active_tag"] or (tags[-1] if tags else "")
            await conn.execute(
                "UPDATE users SET xp = $2, tags = $3::jsonb, active_tag = $4, updated_at = $5 WHERE tg_id = $1",
                tg_id, new_xp, json.dumps(tags), active_tag, now,
            )
            await conn.execute(
                "INSERT INTO xp_events (tg_id, delta, reason, created_at) VALUES ($1, $2, $3, $4)",
                tg_id, int(xp_gain), reason[:64], now,
            )
    return {"xp": new_xp, "tags": tags, "active_tag": active_tag, "unlocked": unlocked}


async def equip_tag(pool: asyncpg.Pool, tg_id: int, tag: str) -> tuple[bool, str]:
    clean = (tag or "").strip().upper()[:16]
    user = await ensure_user(pool, tg_id)
    if not clean:
        async with pool.acquire() as conn:
            await conn.execute("UPDATE users SET active_tag = '' WHERE tg_id = $1", tg_id)
        return True, "Тег снят"
    if clean not in user["tags"] and not is_admin(tg_id):
        return False, f"Тег {clean} ещё не открыт"
    async with pool.acquire() as conn:
        await conn.execute("UPDATE users SET active_tag = $2 WHERE tg_id = $1", tg_id, clean)
    return True, f"Активирован тег [{clean}]"


async def grant_tag(pool: asyncpg.Pool, actor_id: int, target_id: int, tag: str, equip: bool = False) -> dict:
    clean = (tag or "").strip().upper()[:16]
    now = int(time.time())
    user = await ensure_user(pool, target_id)
    tags = list(user["tags"])
    if clean and clean not in tags:
        tags.append(clean)
    active = clean if (equip and clean) else user["active_tag"]
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET tags = $2::jsonb, active_tag = $3, updated_at = $4 WHERE tg_id = $1",
            target_id, json.dumps(tags), active, now,
        )
        if actor_id:
            await conn.execute(
                "INSERT INTO mod_logs (actor_tg_id, target_tg_id, action, detail, created_at) VALUES ($1, $2, 'grant_tag', $3, $4)",
                actor_id, target_id, clean, now,
            )
    return {"target_tg_id": target_id, "tags": tags, "active_tag": active}


async def update_consents(
    pool: asyncpg.Pool,
    tg_id: int,
    consent_metrics: bool,
    consent_notify: bool,
    consent_show_tag: bool,
) -> dict:
    now = int(time.time())
    await ensure_user(pool, tg_id)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE users
            SET consent_metrics = $2, consent_notify = $3, consent_show_tag = $4, updated_at = $5
            WHERE tg_id = $1
            RETURNING consent_metrics, consent_notify, consent_show_tag
            """,
            tg_id, bool(consent_metrics), bool(consent_notify), bool(consent_show_tag), now,
        )
    return dict(row)


async def create_login_code(pool: asyncpg.Pool, tg_id: int, ttl_sec: int = 600) -> str:
    now = int(time.time())
    await ensure_user(pool, tg_id)
    code = secrets.token_hex(3).upper()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO login_codes (code, tg_id, expires_at, used, created_at) VALUES ($1, $2, $3, FALSE, $4)",
            code, tg_id, now + ttl_sec, now,
        )
    return code


async def consume_login_code(pool: asyncpg.Pool, code: str) -> int:
    clean = (code or "").strip().upper()
    if not clean:
        return 0
    now = int(time.time())
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT code, tg_id, expires_at, used FROM login_codes WHERE code = $1 FOR UPDATE",
                clean,
            )
            if not row or row["used"] or int(row["expires_at"]) < now:
                return 0
            await conn.execute("UPDATE login_codes SET used = TRUE WHERE code = $1", clean)
            return int(row["tg_id"])


async def get_user_summary(pool: asyncpg.Pool, tg_id: int, days: int = 30) -> dict:
    days = max(1, min(90, int(days or 30)))
    now = int(time.time())
    since = now - days * 86400
    user = await ensure_user(pool, tg_id)
    allow_metrics = bool(user.get("consent_metrics", True))

    async with pool.acquire() as conn:
        gifts_total = await conn.fetchval("SELECT COUNT(*) FROM gifts WHERE owner_tg_id = $1", tg_id) or 0
        gifts_locked = await conn.fetchval("SELECT COUNT(*) FROM gifts WHERE owner_tg_id = $1 AND locked = TRUE", tg_id) or 0
        trades_done = await conn.fetchval(
            "SELECT COUNT(*) FROM trades WHERE (from_tg_id = $1 OR to_tg_id = $1) AND status = 'accepted'",
            tg_id,
        ) or 0

        if allow_metrics:
            msgs_30d = await conn.fetchval(
                "SELECT COUNT(*) FROM global_messages WHERE sender_tg_id = $1 AND created_at >= $2",
                tg_id, since,
            ) or 0
            mod_events = await conn.fetchval(
                "SELECT COUNT(*) FROM mod_logs WHERE target_tg_id = $1 AND created_at >= $2",
                tg_id, since,
            ) or 0
            xp_30d = await conn.fetchval(
                "SELECT COALESCE(SUM(delta), 0) FROM xp_events WHERE tg_id = $1 AND created_at >= $2",
                tg_id, since,
            ) or 0
            rows = await conn.fetch(
                """
                SELECT ((created_at - $2) / 86400)::int AS bucket, COUNT(*)::int AS cnt
                FROM global_messages
                WHERE sender_tg_id = $1 AND created_at >= $2
                GROUP BY bucket
                ORDER BY bucket
                """,
                tg_id, since,
            )
            buckets = {int(r["bucket"]): int(r["cnt"]) for r in rows}
            daily_series = [{"day": i, "count": buckets.get(i, 0)} for i in range(days)]
        else:
            msgs_30d = None
            mod_events = 0
            xp_30d = None
            daily_series = []

    xp = int(user["xp"] or 0)
    next_milestone = None
    prev_target = 0
    for target, tag in TAG_MILESTONES:
        if xp < target:
            span = max(1, target - prev_target)
            pct = max(0, min(100, int(((xp - prev_target) / span) * 100)))
            next_milestone = {"tag": tag, "target_xp": target, "pct": pct}
            break
        prev_target = target
    if not next_milestone:
        next_milestone = {"tag": "MAX", "target_xp": TAG_MILESTONES[-1][0], "pct": 100}

    return {
        "days": days,
        "xp": xp,
        "active_tag": user["active_tag"],
        "tags": user["tags"],
        "warns": int(user["warns"] or 0),
        "banned": bool(user["banned"]),
        "muted_until": int(user["muted_until"] or 0),
        "consents": {
            "metrics": allow_metrics,
            "notify": bool(user.get("consent_notify", True)),
            "show_tag": bool(user.get("consent_show_tag", True)),
        },
        "metrics_30d": {
            "messages": msgs_30d,
            "xp_gained": xp_30d,
            "trades_completed": int(trades_done),
            "gifts_total": int(gifts_total),
            "gifts_locked": int(gifts_locked),
            "mod_events": int(mod_events),
        },
        "next_milestone": next_milestone,
        "daily_series": daily_series,
    }


async def get_leaderboards(pool: asyncpg.Pool, limit: int = 10) -> dict:
    limit = max(1, min(25, int(limit or 10)))
    async with pool.acquire() as conn:
        xp_rows = await conn.fetch(
            "SELECT tg_id, username, xp, active_tag FROM users ORDER BY xp DESC, tg_id ASC LIMIT $1",
            limit,
        )
        msg_rows = await conn.fetch(
            """
            SELECT m.sender_tg_id AS tg_id,
                   COALESCE(NULLIF(u.username, ''), MAX(m.sender_name)) AS label,
                   COUNT(*)::int AS messages_count,
                   COALESCE(u.active_tag, '') AS active_tag
            FROM global_messages m
            LEFT JOIN users u ON u.tg_id = m.sender_tg_id
            WHERE m.sender_tg_id > 0
            GROUP BY m.sender_tg_id, u.username, u.active_tag
            ORDER BY messages_count DESC, m.sender_tg_id ASC
            LIMIT $1
            """,
            limit,
        )
        ban_rows = await conn.fetch(
            """
            SELECT actor_tg_id AS tg_id,
                   COUNT(*)::int AS bans_count
            FROM mod_logs
            WHERE action = 'ban'
            GROUP BY actor_tg_id
            ORDER BY bans_count DESC, actor_tg_id ASC
            LIMIT $1
            """,
            limit,
        )

    xp_top = [dict(r) for r in xp_rows]
    msg_top = [dict(r) for r in msg_rows]
    ban_top = [dict(r) for r in ban_rows]

    if xp_top and int(xp_top[0]["xp"] or 0) > 0:
        await grant_tag(pool, 0, int(xp_top[0]["tg_id"]), "CHAMPION", equip=False)
    if msg_top and int(msg_top[0]["messages_count"] or 0) > 0:
        await grant_tag(pool, 0, int(msg_top[0]["tg_id"]), "БОЛТЛИВЫЙ", equip=False)
    if ban_top and int(ban_top[0]["bans_count"] or 0) > 0:
        await grant_tag(pool, 0, int(ban_top[0]["tg_id"]), "LEGEND", equip=False)

    return {
        "xp": xp_top,
        "messages": msg_top,
        "bans": ban_top,
        "crown_tags": {
            "xp": "CHAMPION",
            "messages": "БОЛТЛИВЫЙ",
            "bans": "LEGEND",
        },
    }


async def get_stats(pool: asyncpg.Pool) -> dict:
    async with pool.acquire() as conn:
        users = await conn.fetchval("SELECT COUNT(*) FROM users") or 0
        gifts = await conn.fetchval("SELECT COUNT(*) FROM gifts") or 0
        trades_total = await conn.fetchval("SELECT COUNT(*) FROM trades") or 0
        trades_pending = await conn.fetchval("SELECT COUNT(*) FROM trades WHERE status = 'pending'") or 0
        messages = await conn.fetchval("SELECT COUNT(*) FROM global_messages") or 0
    return {
        "users": int(users),
        "gifts": int(gifts),
        "trades_total": int(trades_total),
        "trades_pending": int(trades_pending),
        "messages": int(messages),
    }
