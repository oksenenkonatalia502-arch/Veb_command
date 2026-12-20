import hashlib
import hmac
import json
import os
import time
from urllib.parse import parse_qsl
import asyncpg

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}


def is_admin(tg_id: int) -> bool:
    return int(tg_id or 0) in ADMIN_IDS


def verify_init_data(init_data: str) -> dict | None:
    if not init_data or not BOT_TOKEN:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), received_hash):
        return None
    user = json.loads(pairs.get("user") or "{}")
    return {"user": user}


async def create_pool() -> asyncpg.Pool:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    ssl_mode = "require" if any(h in DATABASE_URL for h in ("sslmode=require", "render.com", "neon.tech", "supabase")) else None
    return await asyncpg.create_pool(
        dsn=DATABASE_URL,
        min_size=1,
        max_size=5,
        statement_cache_size=0,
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
                warns INTEGER NOT NULL DEFAULT 0,
                banned BOOLEAN NOT NULL DEFAULT FALSE,
                muted_until BIGINT NOT NULL DEFAULT 0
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
                created_at BIGINT NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS global_messages (
                id BIGSERIAL PRIMARY KEY,
                sender_tg_id BIGINT NOT NULL DEFAULT 0,
                sender_name TEXT NOT NULL DEFAULT 'Guest',
                text TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mod_logs (
                id BIGSERIAL PRIMARY KEY,
                actor_tg_id BIGINT NOT NULL,
                target_tg_id BIGINT NOT NULL,
                action TEXT NOT NULL,
                created_at BIGINT NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_gifts_owner ON gifts (owner_tg_id);
            CREATE INDEX IF NOT EXISTS idx_trades_pending ON trades (status, tg_message_sent);
            CREATE INDEX IF NOT EXISTS idx_msg_id ON global_messages (id DESC);
            """
        )


async def ensure_user(pool: asyncpg.Pool, tg_id: int, username: str = "") -> dict:
    clean = (username or "").lstrip("@").strip()[:32]
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", tg_id)
        if not row:
            row = await conn.fetchrow(
                "INSERT INTO users (tg_id, username) VALUES ($1, $2) ON CONFLICT (tg_id) DO UPDATE SET username = COALESCE(NULLIF($2, ''), users.username) RETURNING *",
                tg_id, clean,
            )
        elif clean and row["username"] != clean:
            row = await conn.fetchrow("UPDATE users SET username = $2 WHERE tg_id = $1 RETURNING *", tg_id, clean)
    return dict(row)


async def add_xp(pool: asyncpg.Pool, tg_id: int, delta: int = 25) -> dict:
    await ensure_user(pool, tg_id)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("UPDATE users SET xp = xp + $2 WHERE tg_id = $1 RETURNING xp, active_tag", tg_id, delta)
    return dict(row)


async def _sync_crown_tag(conn: asyncpg.Connection, tg_id: int, tag: str) -> None:
    if not tg_id:
        return
    await conn.execute(
        """
        INSERT INTO users (tg_id, active_tag) VALUES ($1, $2)
        ON CONFLICT (tg_id) DO UPDATE
        SET active_tag = CASE WHEN users.active_tag = '' THEN EXCLUDED.active_tag ELSE users.active_tag END
        """,
        tg_id, tag,
    )


async def get_leaderboards(pool: asyncpg.Pool, limit: int = 10) -> dict:
    async with pool.acquire() as conn:
        xp_rows = await conn.fetch("SELECT tg_id, username, xp FROM users ORDER BY xp DESC, tg_id ASC LIMIT $1", limit)
        msg_rows = await conn.fetch(
            """
            SELECT m.sender_tg_id AS tg_id, COALESCE(NULLIF(u.username, ''), MAX(m.sender_name)) AS label, COUNT(*)::int AS cnt
            FROM global_messages m LEFT JOIN users u ON u.tg_id = m.sender_tg_id
            WHERE m.sender_tg_id > 0 GROUP BY m.sender_tg_id, u.username ORDER BY cnt DESC LIMIT $1
            """,
            limit,
        )
        ban_rows = await conn.fetch(
            "SELECT actor_tg_id AS tg_id, COUNT(*)::int AS cnt FROM mod_logs WHERE action = 'ban' GROUP BY actor_tg_id ORDER BY cnt DESC LIMIT $1",
            limit,
        )
        xp_top, msg_top, ban_top = [dict(r) for r in xp_rows], [dict(r) for r in msg_rows], [dict(r) for r in ban_rows]
        if xp_top and xp_top[0]["xp"] > 0:
            await _sync_crown_tag(conn, xp_top[0]["tg_id"], "CHAMPION")
        if msg_top and msg_top[0]["cnt"] > 0:
            await _sync_crown_tag(conn, msg_top[0]["tg_id"], "БОЛТЛИВЫЙ")
        if ban_top and ban_top[0]["cnt"] > 0:
            await _sync_crown_tag(conn, ban_top[0]["tg_id"], "LEGEND")
    return {"xp": xp_top, "messages": msg_top, "bans": ban_top}


async def get_stats(pool: asyncpg.Pool) -> dict:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                (SELECT COUNT(*) FROM users) AS users,
                (SELECT COUNT(*) FROM gifts) AS gifts,
                (SELECT COUNT(*) FROM trades) AS trades,
                (SELECT COUNT(*) FROM global_messages) AS messages
            """
        )
    return dict(row)
