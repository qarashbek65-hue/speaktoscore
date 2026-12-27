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

        for l in INITIAL_LESSONS:
            await conn.execute(
                """
                INSERT INTO content_lessons (lesson_id, category, title, is_pro, payload)
                VALUES ($1, $2, $3, $4, $5::jsonb)
                ON CONFLICT (lesson_id) DO NOTHING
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

    logger.info("Neon PostgreSQL initialized & Phase 2 content verified.")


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


async def upsert_user(
    user_id: int, username: str | None, full_name: str, phone: str,
    age: int, current_level: str, target_band: float, goal: str,
):
    clean_username = username.lstrip("@") if username else None
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, phone, age, current_level, target_band, goal)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            ON CONFLICT (user_id) DO UPDATE SET
                username=EXCLUDED.username, full_name=EXCLUDED.full_name, phone=EXCLUDED.phone,
                age=EXCLUDED.age, current_level=EXCLUDED.current_level, target_band=EXCLUDED.target_band,
                goal=EXCLUDED.goal, updated_at=NOW()
            """,
            user_id, clean_username, full_name, phone, age, current_level, target_band, goal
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
            ORDER BY created_at DESC LIMIT 1
            """,
            q, f"%{q.replace(' ', '')}%"
        )
        return dict(row) if row else None


async def set_pro_status(user_id: int, is_pro: bool, days: int | None = 30) -> datetime | None:
    async with pool.acquire() as conn:
        if not is_pro:
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE WHERE user_id=$1",
                user_id
            )
            return None
        if days is None:
            await conn.execute(
                "UPDATE users SET is_pro=TRUE, pro_until=NULL, expiry_reminded=FALSE, active_discount_percent=0 WHERE user_id=$1",
                user_id
            )
            return None
        row = await conn.fetchrow("SELECT is_pro, pro_until FROM users WHERE user_id=$1", user_id)
        now = datetime.utcnow()
        base = row["pro_until"] if (row and row["is_pro"] and row["pro_until"] and row["pro_until"] > now) else now
        new_until = base + timedelta(days=days)
        await conn.execute(
            "UPDATE users SET is_pro=TRUE, pro_until=$2, expiry_reminded=FALSE, active_discount_percent=0 WHERE user_id=$1",
            user_id, new_until
        )
        return new_until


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
            "SELECT user_id FROM users WHERE is_pro=TRUE AND pro_until IS NOT NULL AND pro_until <= $1", now
        )
        expired_ids = [r["user_id"] for r in expired_rows]
        if expired_ids:
            await conn.execute(
                "UPDATE users SET is_pro=FALSE, pro_until=NULL, expiry_reminded=FALSE WHERE user_id = ANY($1::bigint[])",
                expired_ids
            )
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
