import os
import hmac
import json
import logging
import asyncpg
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

from seed_data import INITIAL_MOCKS, INITIAL_VOCAB, INITIAL_LESSONS, INITIAL_NATIVE

logger = logging.getLogger("speak_to_score.db")

pool: asyncpg.Pool | None = None

DEFAULT_ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "Abdullayev24").strip().lstrip("@").lower()
DEFAULT_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "STS2026").strip()


def _parse_admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS", "")
    return {int(p.strip()) for p in raw.split(",") if p.strip().isdigit()}


ENV_ADMIN_IDS = _parse_admin_ids()


def _clean_dsn(raw_url: str) -> tuple[str, dict]:
    if not raw_url:
        raise RuntimeError("DATABASE_URL environment variable is missing.")

    parsed = urlparse(raw_url)
    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))

    use_ssl = False
    sslmode = query_items.pop("sslmode", None)
    query_items.pop("channel_binding", None)

    if sslmode in ("require", "verify-ca", "verify-full") or "neon.tech" in (parsed.hostname or ""):
        use_ssl = True

    cleaned_url = urlunparse(parsed._replace(query=urlencode(query_items)))
    kwargs: dict = {"min_size": 1, "max_size": 10, "statement_cache_size": 0}
    if use_ssl:
        kwargs["ssl"] = "require"
    return cleaned_url, kwargs


def _norm_username(username: str | None) -> str | None:
    if not username:
        return None
    clean = username.strip().lstrip("@")
    return clean if clean else None


async def init_db():
    global pool
    dsn, kwargs = _clean_dsn(os.getenv("DATABASE_URL", ""))
    pool = await asyncpg.create_pool(dsn, **kwargs)

    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                full_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                age INT NOT NULL,
                current_level TEXT NOT NULL,
                target_band REAL DEFAULT 7.0,
                goal TEXT NOT NULL,
                is_pro BOOLEAN DEFAULT FALSE,
                pro_until TIMESTAMP,
                expiry_reminded BOOLEAN DEFAULT FALSE,
                is_banned BOOLEAN DEFAULT FALSE,
                grammar_score INT,
                grammar_level TEXT,
                free_mocks_used INT DEFAULT 0,
                active_discount_percent INT DEFAULT 0,
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS pro_grants (
                grant_key TEXT PRIMARY KEY,
                is_pro BOOLEAN DEFAULT TRUE,
                pro_until TIMESTAMP,
                granted_by BIGINT,
                updated_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                discount_percent INT DEFAULT 0,
                free_pro_days INT DEFAULT 0,
                max_uses INT DEFAULT 50,
                used_count INT DEFAULT 0,
                is_active BOOLEAN DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS promo_redemptions (
                user_id BIGINT REFERENCES users(user_id) ON DELETE CASCADE,
                code TEXT REFERENCES promo_codes(code) ON DELETE CASCADE,
                redeemed_at TIMESTAMP DEFAULT NOW(),
                PRIMARY KEY (user_id, code)
            );

            CREATE TABLE IF NOT EXISTS payments (
                id SERIAL PRIMARY KEY,
                user_id BIGINT REFERENCES users(user_id) ON DELETE CASCADE,
                amount INT NOT NULL,
                file_id TEXT NOT NULL,
                file_type TEXT DEFAULT 'photo',
                status TEXT DEFAULT 'pending',
                reviewed_by BIGINT,
                created_at TIMESTAMP DEFAULT NOW(),
                reviewed_at TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS mock_results (
                id SERIAL PRIMARY KEY,
                user_id BIGINT REFERENCES users(user_id) ON DELETE CASCADE,
                mock_id TEXT NOT NULL,
                section TEXT NOT NULL,
                score REAL NOT NULL,
                total INT NOT NULL,
                band REAL,
                cheated BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS content_mocks (
                mock_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                source_tag TEXT DEFAULT 'Cambridge IELTS 11-18 Standard',
                section TEXT NOT NULL,
                is_free BOOLEAN DEFAULT FALSE,
                payload JSONB NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS content_vocab (
                word TEXT PRIMARY KEY,
                level TEXT NOT NULL,
                pos TEXT DEFAULT 'n.',
                definition TEXT NOT NULL,
                uzbek TEXT NOT NULL,
                example TEXT NOT NULL,
                topic TEXT DEFAULT 'General IELTS',
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS content_lessons (
                lesson_id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                is_pro BOOLEAN DEFAULT TRUE,
                payload JSONB NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS content_native (
                item_id TEXT PRIMARY KEY,
                phrase TEXT NOT NULL,
                source TEXT NOT NULL,
                item_type TEXT DEFAULT 'Movie',
                is_free BOOLEAN DEFAULT FALSE,
                payload JSONB NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)

        await conn.execute("ALTER TABLE mock_results ADD COLUMN IF NOT EXISTS band REAL;")
        await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS active_discount_percent INT DEFAULT 0;")

        defaults = {
            "pro_price": "25000",
            "discount_active": "false",
            "discount_price": "15000",
            "discount_label": "Limited Time Offer",
            "card_number": "8600 0000 0000 0000",
            "card_holder": "ABDULLAYEV NURBEK",
            "primary_admin_id": str(next(iter(ENV_ADMIN_IDS), "")),
            "support_username": f"@{DEFAULT_ADMIN_USERNAME}",
            "admin_password": DEFAULT_ADMIN_PASSWORD,
        }
        for key, value in defaults.items():
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO NOTHING",
                key, value
            )

        # Backfill existing active Pro users into pro_grants so ID + username are permanently remembered
        await conn.execute("""
            INSERT INTO pro_grants (grant_key, is_pro, pro_until, updated_at)
            SELECT CAST(user_id AS TEXT), TRUE, pro_until, NOW()
            FROM users WHERE is_pro = TRUE
            ON CONFLICT (grant_key) DO NOTHING
        """)
        await conn.execute("""
            INSERT INTO pro_grants (grant_key, is_pro, pro_until, updated_at)
            SELECT '@' || LOWER(username), TRUE, pro_until, NOW()
            FROM users WHERE is_pro = TRUE AND COALESCE(username, '') <> ''
            ON CONFLICT (grant_key) DO NOTHING
        """)

        # Non-destructive seeding for Mocks & Vocab (never touches admin-uploaded JSON packs)
        for m in INITIAL_MOCKS:
            await conn.execute(
                """
                INSERT INTO content_mocks (mock_id, title, source_tag, section, is_free, payload)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                ON CONFLICT (mock_id) DO NOTHING
                """,
                m["mock_id"], m["title"], m["source_tag"], m["section"], m["is_free"], json.dumps(m)
            )

        for v in INITIAL_VOCAB:
            await conn.execute(
                """
                INSERT INTO content_vocab (word, level, pos, definition, uzbek, example, topic)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (word) DO NOTHING
                """,
                v["word"], v["level"], v["pos"], v["definition"], v["uzbek"], v["example"], v["topic"]
            )

        # Upgrade Masterclass Lessons cleanly while keeping any custom lessons
        for l in INITIAL_LESSONS:
            await conn.execute(
                """
                INSERT INTO content_lessons (lesson_id, category, title, is_pro, payload)
                VALUES ($1, $2, $3, $4, $5::jsonb)
                ON CONFLICT (lesson_id) DO UPDATE SET
                    category = EXCLUDED.category,
                    title = EXCLUDED.title,
                    is_pro = EXCLUDED.is_pro,
                    payload = EXCLUDED.payload
                """,
                l["lesson_id"], l["category"], l["title"], l["is_pro"], json.dumps(l)
            )

        for n in INITIAL_NATIVE:
            await conn.execute(
                """
                INSERT INTO content_native (item_id, phrase, source, item_type, is_free, payload)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                ON CONFLICT (item_id) DO NOTHING
                """,
                n["id"], n["phrase"], n["source"], n["type"], n["is_free"], json.dumps(n)
            )

    logger.info("Neon PostgreSQL initialized with persistent Pro registry & 16 Masterclass lessons.")


async def close_db():
    global pool
    if pool:
        await pool.close()
        pool = None


async def get_setting(key: str, default: str = "") -> str:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", key)
        return row["value"] if row else default


async def set_setting(key: str, value: str):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            key, str(value)
        )


async def get_all_settings() -> dict[str, str]:
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT key, value FROM settings")
        return {r["key"]: r["value"] for r in rows}


async def verify_admin_password(candidate: str) -> bool:
    stored = await get_setting("admin_password", DEFAULT_ADMIN_PASSWORD)
    return hmac.compare_digest(candidate.strip(), stored.strip())


async def ensure_primary_admin(user_id: int):
    saved = await get_setting("primary_admin_id", "")
    if not saved or not saved.isdigit():
        await set_setting("primary_admin_id", str(user_id))


async def is_admin_account(user_id: int, username: str | None = None) -> bool:
    if user_id in ENV_ADMIN_IDS:
        await ensure_primary_admin(user_id)
        return True
    if username and username.strip().lstrip("@").lower() == DEFAULT_ADMIN_USERNAME:
        await ensure_primary_admin(user_id)
        return True
    saved_admin = await get_setting("primary_admin_id", "")
    if saved_admin.isdigit() and int(saved_admin) == user_id:
        return True
    return False


async def get_admin_notify_ids() -> list[int]:
    ids = set(ENV_ADMIN_IDS)
    saved = await get_setting("primary_admin_id", "")
    if saved.isdigit():
        ids.add(int(saved))
    return list(ids)


# -------------------- PERSISTENT IDENTITY & PRO REGISTRY --------------------

async def _sync_grants_for_user(conn: asyncpg.Connection, user_id: int, username: str | None) -> tuple[bool, datetime | None] | None:
    """Check pro_grants by Telegram ID or @username and return active grant if found."""
    keys = [str(user_id)]
    clean_u = _norm_username(username)
    if clean_u:
        keys.append(f"@{clean_u.lower()}")

    rows = await conn.fetch(
        "SELECT grant_key, is_pro, pro_until FROM pro_grants WHERE grant_key = ANY($1::text[]) AND is_pro = TRUE",
        keys
    )
    if not rows:
        return None

    now = datetime.utcnow()
    best_until: datetime | None = None
    has_lifetime = False
    found_valid = False

    for r in rows:
        until = r["pro_until"]
        if until is None:
            has_lifetime = True
            found_valid = True
        elif until > now:
            found_valid = True
            if best_until is None or until > best_until:
                best_until = until

    if not found_valid:
        return None

    final_until = None if has_lifetime else best_until
    # Mirror to both user_id and @username keys so identity stays permanently synced
    for k in keys:
        await conn.execute(
            """
            INSERT INTO pro_grants (grant_key, is_pro, pro_until, updated_at)
            VALUES ($1, TRUE, $2, NOW())
            ON CONFLICT (grant_key) DO UPDATE SET is_pro=TRUE, pro_until=EXCLUDED.pro_until, updated_at=NOW()
            """,
            k, final_until
        )
    return True, final_until


async def ensure_telegram_user(user_id: int, username: str | None = None, full_name: str | None = None) -> dict:
    """
    Remember any user by Telegram ID & @username automatically on Mini App open—
    EVEN WITHOUT pressing /start in the bot! Preserves & syncs any Pro grant.
    """
    clean_u = _norm_username(username)
    safe_name = (full_name or "").strip() or (f"@{clean_u}" if clean_u else f"Learner {user_id}")

    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1", user_id)
        if not row:
            # Auto-create profile without requiring /start first
            grant = await _sync_grants_for_user(conn, user_id, clean_u)
            g_pro = bool(grant[0]) if grant else False
            g_until = grant[1] if grant else None
            await conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, phone, age, current_level, target_band, goal, is_pro, pro_until)
                VALUES ($1, $2, $3, 'Telegram Sync', 0, 'B1', 7.0, 'IELTS Prep', $4, $5)
                ON CONFLICT (user_id) DO NOTHING
                """,
                user_id, clean_u, safe_name, g_pro, g_until
            )
            row = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1", user_id)
        else:
            # Refresh username (and placeholder full_name) WITHOUT ever overwriting Pro!
            if clean_u and row["username"] != clean_u:
                await conn.execute("UPDATE users SET username=$2, updated_at=NOW() WHERE user_id=$1", user_id, clean_u)
            if (not row["full_name"] or row["full_name"].startswith("Learner ")) and full_name:
                await conn.execute("UPDATE users SET full_name=$2, updated_at=NOW() WHERE user_id=$1", user_id, safe_name)

            # Check if a Pro grant was added via @username or ID in pro_grants
            grant = await _sync_grants_for_user(conn, user_id, clean_u or row["username"])
            if grant:
                g_pro, g_until = grant
                # Upgrade user if not yet Pro or if grant is Lifetime / longer
                needs_upgrade = (
                    not row["is_pro"]
                    or (g_until is None and row["pro_until"] is not None)
                    or (g_until is not None and row["pro_until"] is not None and g_until > row["pro_until"])
                )
                if needs_upgrade:
                    await conn.execute(
                        "UPDATE users SET is_pro=TRUE, pro_until=$2, expiry_reminded=FALSE, updated_at=NOW() WHERE user_id=$1",
                        user_id, g_until
                    )
            row = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1", user_id)

        user = dict(row)
        # Check natural expiration (Lifetime has pro_until IS NULL -> NEVER expires)
        if user["is_pro"] and user["pro_until"] and user["pro_until"] < datetime.utcnow():
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE WHERE user_id=$1",
                user_id
            )
            await conn.execute("DELETE FROM pro_grants WHERE grant_key=$1", str(user_id))
            if user.get("username"):
                await conn.execute("DELETE FROM pro_grants WHERE grant_key=$1", f"@{user['username'].lower()}")
            user["is_pro"] = False
            user["pro_until"] = None

        return user


async def upsert_user(
    user_id: int, username: str | None, full_name: str, phone: str,
    age: int, current_level: str, target_band: float, goal: str,
):
    clean_username = _norm_username(username)
    async with pool.acquire() as conn:
        grant = await _sync_grants_for_user(conn, user_id, clean_username)
        g_pro = bool(grant[0]) if grant else False
        g_until = grant[1] if grant else None

        await conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, phone, age, current_level, target_band, goal, is_pro, pro_until)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            ON CONFLICT (user_id) DO UPDATE SET
                username = COALESCE(EXCLUDED.username, users.username),
                full_name = EXCLUDED.full_name,
                phone = EXCLUDED.phone,
                age = EXCLUDED.age,
                current_level = EXCLUDED.current_level,
                target_band = EXCLUDED.target_band,
                goal = EXCLUDED.goal,
                is_pro = CASE WHEN users.is_pro = TRUE THEN TRUE ELSE EXCLUDED.is_pro END,
                pro_until = CASE WHEN users.is_pro = TRUE THEN users.pro_until ELSE EXCLUDED.pro_until END,
                updated_at = NOW()
            """,
            user_id, clean_username, full_name, phone, age, current_level, target_band, goal, g_pro, g_until
        )


async def get_user(user_id: int) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1", user_id)
        if not row:
            return None
        user = dict(row)
        if user["is_pro"] and user["pro_until"] and user["pro_until"] < datetime.utcnow():
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE WHERE user_id=$1",
                user_id
            )
            await conn.execute("DELETE FROM pro_grants WHERE grant_key=$1", str(user_id))
            if user.get("username"):
                await conn.execute("DELETE FROM pro_grants WHERE grant_key=$1", f"@{user['username'].lower()}")
            user["is_pro"] = False
            user["pro_until"] = None
        return user


async def find_user(query: str) -> dict | None:
    q = query.strip().lstrip("@")
    if not q:
        return None
    async with pool.acquire() as conn:
        if q.isdigit():
            row = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1", int(q))
            if row:
                return dict(row)
        row = await conn.fetchrow(
            """
            SELECT * FROM users
            WHERE LOWER(COALESCE(username, '')) = LOWER($1)
               OR REPLACE(phone, ' ', '') LIKE $2
               OR LOWER(full_name) LIKE LOWER($3)
            ORDER BY created_at DESC LIMIT 1
            """,
            q, f"%{q.replace(' ', '')}%", f"%{q}%"
        )
        return dict(row) if row else None


async def set_pro_status(
    user_id: int, is_pro: bool, days: int | None = 30,
    username: str | None = None, granted_by: int | None = None
) -> datetime | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT username, is_pro, pro_until FROM users WHERE user_id=$1", user_id)
        uname = _norm_username(username or (row["username"] if row else None))
        keys = [str(user_id)]
        if uname:
            keys.append(f"@{uname.lower()}")

        if not is_pro:
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE, updated_at=NOW() WHERE user_id=$1",
                user_id
            )
            await conn.execute("DELETE FROM pro_grants WHERE grant_key = ANY($1::text[])", keys)
            return None

        if days is None:
            new_until = None
        else:
            now = datetime.utcnow()
            base = row["pro_until"] if (row and row["is_pro"] and row["pro_until"] and row["pro_until"] > now) else now
            new_until = base + timedelta(days=days)

        await conn.execute(
            "UPDATE users SET is_pro=TRUE, pro_until=$2, expiry_reminded=FALSE, active_discount_percent=0, updated_at=NOW() WHERE user_id=$1",
            user_id, new_until
        )
        for k in keys:
            await conn.execute(
                """
                INSERT INTO pro_grants (grant_key, is_pro, pro_until, granted_by, updated_at)
                VALUES ($1, TRUE, $2, $3, NOW())
                ON CONFLICT (grant_key) DO UPDATE SET
                    is_pro=TRUE, pro_until=EXCLUDED.pro_until, granted_by=EXCLUDED.granted_by, updated_at=NOW()
                """,
                k, new_until, granted_by
            )
        return new_until


async def grant_or_revoke_by_query(query: str, mode: str, granted_by: int | None = None) -> tuple[bool, int | None, str, str | None]:
    """
    Universal Admin Pro Control:
    Works by Telegram ID, @username, phone, or name — even BEFORE the person ever taps /start!
    Returns: (ok, target_user_id_or_None, admin_message, user_notification_or_None)
    """
    raw = (query or "").strip()
    if not raw:
        return False, None, "❌ Enter a Telegram ID, @username, or phone number.", None

    user = await find_user(raw)

    # Case 1: User already exists in `users` table
    if user:
        uid = user["user_id"]
        uname = user.get("username")
        if mode == "off":
            await set_pro_status(uid, False, username=uname, granted_by=granted_by)
            return (
                True, uid,
                f"✅ Revoked Pro from {user['full_name']} (ID: {uid}, @{uname or 'none'}).",
                "ℹ️ Your SPEAK TO SCORE plan has been updated to the Free plan."
            )
        elif mode == "life":
            await set_pro_status(uid, True, days=None, username=uname, granted_by=granted_by)
            return (
                True, uid,
                f"✅ Granted Lifetime Pro to {user['full_name']} (ID: {uid}, @{uname or 'none'}).",
                "🎉 Congratulations! <b>Lifetime Pro Access</b> is now active on your SPEAK TO SCORE account!"
            )
        else:
            days = int(mode)
            until = await set_pro_status(uid, True, days=days, username=uname, granted_by=granted_by)
            return (
                True, uid,
                f"✅ Granted {days} days Pro to {user['full_name']} until {until.strftime('%Y-%m-%d')}.",
                f"🎉 Congratulations! <b>SPEAK TO SCORE Pro ({days} days)</b> is now active until <b>{until.strftime('%Y-%m-%d')}</b>!"
            )

    # Case 2: User hasn't opened the bot yet — pre-grant or revoke directly in `pro_grants` by ID or @username!
    clean = raw.lstrip("@")
    if clean.isdigit():
        grant_key = clean
        display = f"ID {clean}"
    elif len(clean) >= 3 and " " not in clean and all(c.isalnum() or c == "_" for c in clean):
        grant_key = f"@{clean.lower()}"
        display = grant_key
    else:
        return False, None, f"❌ User '{raw}' not found. To pre-grant/revoke before registration, enter a numeric Telegram ID or @username.", None

    async with pool.acquire() as conn:
        if mode == "off":
            res = await conn.execute("DELETE FROM pro_grants WHERE grant_key=$1", grant_key)
            if res.endswith("0"):
                return False, None, f"❌ No user or pre-grant found for {display}.", None
            return True, None, f"✅ Removed pending Pro grant for {display}.", None

        new_until = None if mode == "life" else (datetime.utcnow() + timedelta(days=int(mode)))
        await conn.execute(
            """
            INSERT INTO pro_grants (grant_key, is_pro, pro_until, granted_by, updated_at)
            VALUES ($1, TRUE, $2, $3, NOW())
            ON CONFLICT (grant_key) DO UPDATE SET
                is_pro=TRUE, pro_until=EXCLUDED.pro_until, granted_by=EXCLUDED.granted_by, updated_at=NOW()
            """,
            grant_key, new_until, granted_by
        )
        label = "Lifetime Pro" if new_until is None else f"{mode} days Pro (until {new_until.strftime('%Y-%m-%d')})"
        return True, None, f"✅ Saved {label} for {display}! It will activate automatically the moment they open the Mini App or bot.", None


async def list_pro_users(limit: int = 50) -> dict:
    """Return all active Pro users from `users` AND any pending pre-grants from `pro_grants`."""
    async with pool.acquire() as conn:
        u_rows = await conn.fetch(
            """
            SELECT user_id, username, full_name, phone, pro_until, updated_at
            FROM users WHERE is_pro = TRUE
            ORDER BY updated_at DESC LIMIT $1
            """,
            limit
        )
        active_users = [
            {
                "user_id": r["user_id"],
                "username": r["username"] or "",
                "full_name": r["full_name"],
                "phone": r["phone"],
                "pro_until": r["pro_until"].strftime("%Y-%m-%d") if r["pro_until"] else "Lifetime",
            }
            for r in u_rows
        ]
        known_keys = set()
        for u in active_users:
            known_keys.add(str(u["user_id"]))
            if u["username"]:
                known_keys.add(f"@{u['username'].lower()}")

        g_rows = await conn.fetch(
            "SELECT grant_key, pro_until FROM pro_grants WHERE is_pro = TRUE ORDER BY updated_at DESC LIMIT $1",
            limit
        )
        pending_grants = [
            {
                "grant_key": r["grant_key"],
                "pro_until": r["pro_until"].strftime("%Y-%m-%d") if r["pro_until"] else "Lifetime",
            }
            for r in g_rows
            if r["grant_key"] not in known_keys
        ]
        return {"active": active_users, "pending_grants": pending_grants}


async def list_recent_users(limit: int = 30) -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT user_id, username, full_name, phone, is_pro, pro_until, is_banned, created_at
            FROM users ORDER BY updated_at DESC, created_at DESC LIMIT $1
            """,
            limit
        )
        return [
            {
                "user_id": r["user_id"],
                "username": r["username"] or "",
                "full_name": r["full_name"],
                "phone": r["phone"],
                "is_pro": bool(r["is_pro"]),
                "pro_until": r["pro_until"].strftime("%Y-%m-%d") if r["pro_until"] else ("Lifetime" if r["is_pro"] else "Free"),
                "is_banned": bool(r["is_banned"]),
            }
            for r in rows
        ]


async def set_ban_status(user_id: int, is_banned: bool):
    async with pool.acquire() as conn:
        await conn.execute("UPDATE users SET is_banned=$2 WHERE user_id=$1", user_id, is_banned)


async def save_grammar_result(user_id: int, score: int, level_label: str):
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET grammar_score=$2, grammar_level=$3, updated_at=NOW() WHERE user_id=$1",
            user_id, score, level_label
        )


async def save_mock_result(user_id: int, mock_id: str, section: str, score: float, total: int, band: float, cheated: bool):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mock_results (user_id, mock_id, section, score, total, band, cheated) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            user_id, mock_id, section, score, total, band, cheated
        )
        await conn.execute("UPDATE users SET free_mocks_used = free_mocks_used + 1 WHERE user_id=$1", user_id)


async def get_user_mock_history(user_id: int, limit: int = 10) -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT mock_id, section, score, total, band, cheated, created_at FROM mock_results WHERE user_id=$1 ORDER BY created_at DESC LIMIT $2",
            user_id, limit
        )
        return [
            {
                "mock_id": r["mock_id"], "section": r["section"],
                "score": int(r["score"]), "total": int(r["total"]),
                "band": float(r["band"] or 0.0), "cheated": bool(r["cheated"]),
                "created_at": r["created_at"].strftime("%Y-%m-%d %H:%M"),
            }
            for r in rows
        ]


async def get_effective_price(user_id: int | None = None) -> dict:
    s = await get_all_settings()
    base_price = int(s.get("pro_price", "25000"))
    discount_active = s.get("discount_active", "false").lower() == "true"
    discount_price = int(s.get("discount_price", "15000"))
    discount_label = s.get("discount_label", "Special Offer")
    current_price = discount_price if discount_active else base_price
    personal_discount = 0

    if user_id:
        user = await get_user(user_id)
        if user and user.get("active_discount_percent", 0) > 0:
            personal_discount = user["active_discount_percent"]
            current_price = max(1000, int(current_price * (100 - personal_discount) / 100))

    return {
        "base_price": base_price, "final_price": current_price,
        "discount_active": discount_active, "discount_price": discount_price,
        "discount_label": discount_label, "personal_discount": personal_discount,
        "card_number": s.get("card_number", "8600 0000 0000 0000"),
        "card_holder": s.get("card_holder", "ABDULLAYEV NURBEK"),
    }


async def check_subscriptions() -> tuple[list[int], list[int]]:
    now = datetime.utcnow()
    soon = now + timedelta(hours=48)
    async with pool.acquire() as conn:
        expiring_rows = await conn.fetch(
            "SELECT user_id FROM users WHERE is_pro=TRUE AND pro_until IS NOT NULL AND pro_until > $1 AND pro_until <= $2 AND expiry_reminded=FALSE",
            now, soon
        )
        expiring_ids = [r["user_id"] for r in expiring_rows]
        if expiring_ids:
            await conn.execute("UPDATE users SET expiry_reminded=TRUE WHERE user_id = ANY($1::bigint[])", expiring_ids)
        expired_rows = await conn.fetch(
            "SELECT user_id, username FROM users WHERE is_pro=TRUE AND pro_until IS NOT NULL AND pro_until <= $1", now
        )
        expired_ids = [r["user_id"] for r in expired_rows]
        if expired_ids:
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE WHERE user_id = ANY($1::bigint[])",
                expired_ids
            )
            expired_keys = [str(r["user_id"]) for r in expired_rows] + [
                f"@{r['username'].lower()}" for r in expired_rows if r["username"]
            ]
            if expired_keys:
                await conn.execute("DELETE FROM pro_grants WHERE grant_key = ANY($1::text[])", expired_keys)
    return expiring_ids, expired_ids


async def create_payment(user_id: int, amount: int, file_id: str, file_type: str = "photo") -> int:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO payments (user_id, amount, file_id, file_type, status) VALUES ($1, $2, $3, $4, 'pending') RETURNING id",
            user_id, amount, file_id, file_type
        )
        return row["id"]


async def update_payment_status(payment_id: int, status: str, reviewer_id: int) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE payments SET status=$2, reviewed_by=$3, reviewed_at=NOW() WHERE id=$1 AND status='pending' RETURNING *",
            payment_id, status, reviewer_id
        )
        return dict(row) if row else None


async def get_pending_payments(limit: int = 10) -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT p.*, u.full_name, u.username, u.phone FROM payments p JOIN users u ON u.user_id = p.user_id WHERE p.status='pending' ORDER BY p.created_at ASC LIMIT $1",
            limit
        )
        return [dict(r) for r in rows]


async def create_promo(code: str, discount_percent: int, free_pro_days: int, max_uses: int):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO promo_codes (code, discount_percent, free_pro_days, max_uses, is_active)
            VALUES ($1, $2, $3, $4, TRUE)
            ON CONFLICT (code) DO UPDATE SET
                discount_percent=EXCLUDED.discount_percent, free_pro_days=EXCLUDED.free_pro_days,
                max_uses=EXCLUDED.max_uses, is_active=TRUE
            """,
            code.strip().upper(), discount_percent, free_pro_days, max_uses
        )


async def list_promos() -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM promo_codes ORDER BY created_at DESC LIMIT 20")
        return [dict(r) for r in rows]


async def toggle_promo(code: str) -> bool | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE promo_codes SET is_active = NOT is_active WHERE code=$1 RETURNING is_active",
            code.upper()
        )
        return row["is_active"] if row else None


async def redeem_promo(user_id: int, code: str) -> tuple[bool, str, dict | None]:
    clean = code.strip().upper()
    async with pool.acquire() as conn:
        promo = await conn.fetchrow("SELECT * FROM promo_codes WHERE code=$1 AND is_active=TRUE", clean)
        if not promo:
            return False, "Invalid or inactive promo code.", None
        if promo["used_count"] >= promo["max_uses"]:
            return False, "This promo code has reached its usage limit.", None
        already = await conn.fetchrow("SELECT 1 FROM promo_redemptions WHERE user_id=$1 AND code=$2", user_id, clean)
        if already:
            return False, "You have already redeemed this promo code.", None

        await conn.execute("INSERT INTO promo_redemptions (user_id, code) VALUES ($1, $2)", user_id, clean)
        await conn.execute("UPDATE promo_codes SET used_count = used_count + 1 WHERE code=$1", clean)

        if promo["free_pro_days"] > 0:
            await set_pro_status(user_id, True, days=promo["free_pro_days"])
            return True, f"Activated {promo['free_pro_days']} days of Pro access!", dict(promo)
        if promo["discount_percent"] > 0:
            await conn.execute(
                "UPDATE users SET active_discount_percent = GREATEST(active_discount_percent, $2) WHERE user_id=$1",
                user_id, promo["discount_percent"]
            )
            return True, f"Applied {promo['discount_percent']}% discount to your next Pro upgrade!", dict(promo)
        return False, "Promo code has no configured reward.", None


async def import_mocks_batch(items: list[dict]) -> int:
    added = 0
    async with pool.acquire() as conn:
        for item in items:
            mock_id = str(item.get("mock_id", "")).strip()
            title = str(item.get("title", "")).strip()
            section = str(item.get("section", "reading")).strip().lower()
            source_tag = str(item.get("source_tag", "Cambridge IELTS 11-18 Standard")).strip()
            is_free = bool(item.get("is_free", False))
            if not mock_id or not title:
                continue
            await conn.execute(
                """
                INSERT INTO content_mocks (mock_id, title, source_tag, section, is_free, payload)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                ON CONFLICT (mock_id) DO NOTHING
                """,
                mock_id, title, source_tag, section, is_free, json.dumps(item)
            )
            added += 1
    return added


async def import_vocab_batch(items: list[dict]) -> int:
    added = 0
    async with pool.acquire() as conn:
        for item in items:
            word = str(item.get("word", "")).strip()
            level = str(item.get("level", "B2")).strip().upper()
            pos = str(item.get("pos", "n.")).strip()
            definition = str(item.get("definition", "")).strip()
            uzbek = str(item.get("uzbek", "")).strip()
            example = str(item.get("example", "")).strip()
            topic = str(item.get("topic", "General IELTS")).strip()
            if not word or not definition:
                continue
            await conn.execute(
                """
                INSERT INTO content_vocab (word, level, pos, definition, uzbek, example, topic)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (word) DO NOTHING
                """,
                word, level, pos, definition, uzbek, example, topic
            )
            added += 1
    return added


async def get_all_mocks_meta() -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT mock_id, title, source_tag, section, is_free, payload FROM content_mocks ORDER BY created_at ASC, mock_id ASC")
        out = []
        for r in rows:
            p = json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"]
            out.append({
                "mock_id": r["mock_id"], "title": r["title"], "source_tag": r["source_tag"],
                "section": r["section"], "is_free": r["is_free"],
                "duration_minutes": p.get("duration_minutes", 60 if r["section"] == "reading" else 30),
                "question_count": len(p.get("questions", [])),
            })
        return out


async def get_mock_payload(mock_id: str) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT payload FROM content_mocks WHERE mock_id=$1", mock_id)
        if not row:
            return None
        return json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]


async def get_all_vocab() -> list[dict]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT word, level, pos, definition, uzbek, example, topic FROM content_vocab ORDER BY CASE level WHEN 'B1' THEN 1 WHEN 'B2' THEN 2 WHEN 'C1' THEN 3 ELSE 4 END, word ASC"
        )
        return [dict(r) for r in rows]


async def get_all_lessons_and_native() -> tuple[list[dict], list[dict]]:
    async with pool.acquire() as conn:
        l_rows = await conn.fetch("SELECT payload FROM content_lessons ORDER BY is_pro ASC, lesson_id ASC")
        n_rows = await conn.fetch("SELECT payload FROM content_native ORDER BY is_free DESC, item_id ASC")
        lessons = [json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"] for r in l_rows]
        native = [json.loads(r["payload"]) if isinstance(r["payload"], str) else r["payload"] for r in n_rows]
        return lessons, native


async def get_content_counts() -> dict:
    async with pool.acquire() as conn:
        mocks = await conn.fetchval("SELECT COUNT(*) FROM content_mocks")
        vocab = await conn.fetchval("SELECT COUNT(*) FROM content_vocab")
        lessons = await conn.fetchval("SELECT COUNT(*) FROM content_lessons")
        native = await conn.fetchval("SELECT COUNT(*) FROM content_native")
        return {"mocks": mocks, "vocab": vocab, "lessons": lessons, "native": native}


async def get_stats() -> dict:
    async with pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM users")
        pro = await conn.fetchval("SELECT COUNT(*) FROM users WHERE is_pro=TRUE")
        today = await conn.fetchval("SELECT COUNT(*) FROM users WHERE created_at >= CURRENT_DATE")
        revenue_month = await conn.fetchval(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='approved' AND created_at >= date_trunc('month', CURRENT_DATE)"
        )
        revenue_total = await conn.fetchval("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='approved'")
        pending = await conn.fetchval("SELECT COUNT(*) FROM payments WHERE status='pending'")
        cheated = await conn.fetchval("SELECT COUNT(*) FROM mock_results WHERE cheated=TRUE")
        mocks_taken = await conn.fetchval("SELECT COUNT(*) FROM mock_results")
        content = await get_content_counts()
        return {
            "total": total, "pro": pro, "free": total - pro, "today": today,
            "revenue_month": revenue_month, "revenue_total": revenue_total,
            "pending": pending, "cheated": cheated, "mocks_taken": mocks_taken,
            "mocks_db": content["mocks"], "vocab_db": content["vocab"], "lessons_db": content["lessons"],
        }


async def get_broadcast_users(segment: str = "all") -> list[int]:
    async with pool.acquire() as conn:
        if segment == "pro":
            rows = await conn.fetch("SELECT user_id FROM users WHERE is_pro=TRUE AND is_banned=FALSE")
        elif segment == "free":
            rows = await conn.fetch("SELECT user_id FROM users WHERE is_pro=FALSE AND is_banned=FALSE")
        else:
            rows = await conn.fetch("SELECT user_id FROM users WHERE is_banned=FALSE")
        return [r["user_id"] for r in rows]
