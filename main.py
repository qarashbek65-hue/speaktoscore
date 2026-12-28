# SPEAK TO SCORE — Phase 2 main.py
import os
import re
import hmac
import json
import hashlib
import asyncio
import logging
from pathlib import Path
from urllib.parse import parse_qsl
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    Update,
    WebAppInfo,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

import database as db
from admin import admin_router
from seed_data import GRAMMAR_QUESTIONS

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("speak_to_score")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing.")

WEBAPP_URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:24]
WEBHOOK_PATH = f"/webhook/{WEBHOOK_SECRET}"

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
dp.include_router(admin_router)


class RegStates(StatesGroup):
    phone = State()
    full_name = State()
    age = State()
    level = State()
    target_band = State()
    goal = State()


class UserActionStates(StatesGroup):
    waiting_receipt = State()
    waiting_promo = State()


def _fmt_uzs(amount: int) -> str:
    return f"{int(amount):,}".replace(",", " ") + " UZS"


def _main_menu_kb() -> ReplyKeyboardMarkup:
    app_btn = (
        KeyboardButton(text="🚀 Open SPEAK TO SCORE", web_app=WebAppInfo(url=WEBAPP_URL))
        if WEBAPP_URL.startswith("https://")
        else KeyboardButton(text="🚀 Open SPEAK TO SCORE")
    )
    return ReplyKeyboardMarkup(
        keyboard=[
            [app_btn],
            [KeyboardButton(text="💎 Upgrade to Pro"), KeyboardButton(text="🎟 Promo Code")],
            [KeyboardButton(text="👤 My Profile"), KeyboardButton(text="🆘 Support")],
        ],
        resize_keyboard=True,
    )


def _open_app_inline_kb() -> InlineKeyboardMarkup | None:
    if not WEBAPP_URL.startswith("https://"):
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Launch SPEAK TO SCORE Platform", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])


# -------------------- USER REGISTRATION & MENU --------------------

@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    username = message.from_user.username
    await db.is_admin_account(uid, username)

    user = await db.get_user(uid)
    if user:
        if user["is_banned"]:
            await message.answer("🚫 Your account has been suspended. Please contact support.")
            return
        tier = "💎 PRO" if user["is_pro"] else "🆓 FREE"
        await message.answer(
            f"<b>Welcome back to SPEAK TO SCORE, {user['full_name']}!</b>\n\n"
            f"Plan: <b>{tier}</b>\n"
            f"Current Level: <b>{user['current_level']}</b> → Target: <b>IELTS {user['target_band']}</b>\n\n"
            "Tap the button below to open your IELTS Mocks, Grammar Diagnostic, Vocabulary Vault, and Native Hub.",
            reply_markup=_main_menu_kb()
        )
        inline_kb = _open_app_inline_kb()
        if inline_kb:
            await message.answer("Launch your interactive platform:", reply_markup=inline_kb)
        return

    phone_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Share Phone Number", request_contact=True)]],
        resize_keyboard=True, one_time_keyboard=True,
    )
    await state.set_state(RegStates.phone)
    await message.answer(
        "🎙 <b>Welcome to SPEAK TO SCORE</b>\n"
        "<i>STS by Abdullayev — Your Complete IELTS & Native Fluency Platform</i>\n\n"
        "Let's build your personalized IELTS roadmap in 30 seconds.\n\n"
        "<b>Step 1/6:</b> Share your phone number using the button below.",
        reply_markup=phone_kb
    )


@dp.message(RegStates.phone, F.contact)
async def reg_phone_contact(message: Message, state: FSMContext):
    phone = message.contact.phone_number
    if not phone.startswith("+"):
        phone = "+" + phone
    await state.update_data(phone=phone)
    await state.set_state(RegStates.full_name)
    suggested = message.from_user.full_name or ""
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=suggested)]], resize_keyboard=True, one_time_keyboard=True) if suggested else ReplyKeyboardRemove()
    await message.answer("<b>Step 2/6:</b> What is your <b>Full Name</b>?", reply_markup=kb)


@dp.message(RegStates.phone)
async def reg_phone_invalid(message: Message):
    await message.answer("Please tap the <b>📱 Share Phone Number</b> button below to continue.")


@dp.message(RegStates.full_name)
async def reg_full_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if len(name) < 2 or len(name) > 80:
        await message.answer("Please enter a valid name (2–80 characters).")
        return
    await state.update_data(full_name=name)
    await state.set_state(RegStates.age)
    await message.answer("<b>Step 3/6:</b> How old are you? (e.g. <code>20</code>)", reply_markup=ReplyKeyboardRemove())


@dp.message(RegStates.age)
async def reg_age(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (10 <= int(raw) <= 90):
        await message.answer("Please enter a valid age between 10 and 90.")
        return
    await state.update_data(age=int(raw))
    await state.set_state(RegStates.level)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="A1 Beginner", callback_data="reg:lvl:A1"), InlineKeyboardButton(text="A2 Elementary", callback_data="reg:lvl:A2")],
        [InlineKeyboardButton(text="B1 Intermediate", callback_data="reg:lvl:B1"), InlineKeyboardButton(text="B2 Upper-Int", callback_data="reg:lvl:B2")],
        [InlineKeyboardButton(text="C1 Advanced", callback_data="reg:lvl:C1")],
    ])
    await message.answer("<b>Step 4/6:</b> Select your <b>current English level</b>:", reply_markup=kb)


@dp.callback_query(RegStates.level, F.data.startswith("reg:lvl:"))
async def reg_level(callback: CallbackQuery, state: FSMContext):
    await state.update_data(current_level=callback.data.split(":")[2])
    await state.set_state(RegStates.target_band)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="IELTS 6.0", callback_data="reg:band:6.0"), InlineKeyboardButton(text="IELTS 6.5", callback_data="reg:band:6.5"), InlineKeyboardButton(text="IELTS 7.0", callback_data="reg:band:7.0")],
        [InlineKeyboardButton(text="IELTS 7.5", callback_data="reg:band:7.5"), InlineKeyboardButton(text="IELTS 8.0", callback_data="reg:band:8.0"), InlineKeyboardButton(text="IELTS 8.5+", callback_data="reg:band:8.5")],
    ])
    await callback.message.edit_text("<b>Step 5/6:</b> What is your <b>target IELTS band score</b>?", reply_markup=kb)
    await callback.answer()


@dp.callback_query(RegStates.target_band, F.data.startswith("reg:band:"))
async def reg_band(callback: CallbackQuery, state: FSMContext):
    await state.update_data(target_band=float(callback.data.split(":")[2]))
    await state.set_state(RegStates.goal)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎓 University / Scholarship", callback_data="reg:goal:University")],
        [InlineKeyboardButton(text="💼 Career & High-Income Job", callback_data="reg:goal:Career")],
        [InlineKeyboardButton(text="✈️ International Migration", callback_data="reg:goal:Migration")],
        [InlineKeyboardButton(text="🗣️ Speak Like a Native", callback_data="reg:goal:Native Fluency")],
    ])
    await callback.message.edit_text("<b>Step 6/6:</b> What is your main <b>goal</b>?", reply_markup=kb)
    await callback.answer()


@dp.callback_query(RegStates.goal, F.data.startswith("reg:goal:"))
async def reg_goal_finish(callback: CallbackQuery, state: FSMContext):
    goal = callback.data.split(":")[2]
    data = await state.get_data()
    await db.upsert_user(
        user_id=callback.from_user.id, username=callback.from_user.username,
        full_name=data["full_name"], phone=data["phone"], age=data["age"],
        current_level=data["current_level"], target_band=data["target_band"], goal=goal,
    )
    await state.clear()
    await callback.message.edit_text(
        "✅ <b>Profile Created Successfully!</b>\n\n"
        f"👤 Name: <b>{data['full_name']}</b>\n"
        f"📊 Level: <b>{data['current_level']}</b> → Target: <b>IELTS {data['target_band']}</b>\n"
        f"🎯 Goal: <b>{goal}</b>"
    )
    await callback.message.answer("Tap <b>🚀 Open SPEAK TO SCORE</b> below to start your Grammar Diagnostic!", reply_markup=_main_menu_kb())
    inline_kb = _open_app_inline_kb()
    if inline_kb:
        await callback.message.answer("Launch the platform:", reply_markup=inline_kb)
    await callback.answer("Welcome aboard!")


@dp.message(F.text == "🚀 Open SPEAK TO SCORE")
async def msg_open_app_fallback(message: Message):
    inline_kb = _open_app_inline_kb()
    if inline_kb:
        await message.answer("Launch SPEAK TO SCORE:", reply_markup=inline_kb)
    else:
        await message.answer("⚙️ WebApp URL is being configured.")


@dp.message(F.text == "👤 My Profile")
async def msg_profile(message: Message):
    user = await db.get_user(message.from_user.id)
    if not user:
        await message.answer("Please tap /start to create your profile first.")
        return
    plan = (f"💎 PRO (until {user['pro_until'].strftime('%Y-%m-%d')})" if user["pro_until"] else "💎 PRO (Lifetime)") if user["is_pro"] else "🆓 FREE Plan"
    await message.answer(
        "<b>👤 Your SPEAK TO SCORE Profile</b>\n\n"
        f"Name: <b>{user['full_name']}</b>\n"
        f"Phone: <code>{user['phone']}</code> | Age: <b>{user['age']}</b>\n"
        f"Level: <b>{user['current_level']}</b> → Target: <b>IELTS {user['target_band']}</b>\n"
        f"Goal: <b>{user['goal']}</b>\n"
        f"Subscription: <b>{plan}</b>\n"
        f"Grammar Diagnostic: <b>{user['grammar_level'] or 'Pending'}</b>"
    )


@dp.message(F.text == "🆘 Support")
async def msg_support(message: Message):
    support_handle = await db.get_setting("support_username", "@Abdullayev24")
    await message.answer(f"<b>🆘 SPEAK TO SCORE Support</b>\n\nContact administrator: <b>{support_handle}</b>")


@dp.message(F.text == "💎 Upgrade to Pro")
async def msg_upgrade_pro(message: Message, state: FSMContext):
    await state.clear()
    user = await db.get_user(message.from_user.id)
    if not user:
        await message.answer("Please tap /start to register first.")
        return
    if user["is_pro"]:
        until = user["pro_until"].strftime("%Y-%m-%d") if user["pro_until"] else "Lifetime"
        await message.answer(f"💎 You already have <b>SPEAK TO SCORE Pro</b> active! (Valid until: <b>{until}</b>)")
        return

    p = await db.get_effective_price(user["user_id"])
    price_line = f"<b>{_fmt_uzs(p['final_price'])} / month</b>"
    if p["final_price"] < p["base_price"]:
        price_line = f"<s>{_fmt_uzs(p['base_price'])}</s> → <b>{_fmt_uzs(p['final_price'])} / month</b> 🔥"
    sale_note = f"\n🔥 <i>{p['discount_label']}</i>" if p["discount_active"] else ""
    promo_note = f"\n🎟 <i>Personal promo discount active: -{p['personal_discount']}%</i>" if p["personal_discount"] > 0 else ""

    text = (
        "<b>💎 SPEAK TO SCORE — PRO MEMBERSHIP</b>"
        f"{sale_note}{promo_note}\n\n"
        "<b>Unlock Everything Unlimited:</b>\n"
        "• ✅ All 10+ Full IELTS Reading & Listening Mocks (Cambridge 11–18 Standard)\n"
        "• ✅ Full 120+ Vocabulary Vault (B1 → IELTS 8.5+ with Uzbek toggle)\n"
        "• ✅ Complete Band 7.0–9.0 Writing & Speaking Strategy Lessons\n"
        "• ✅ Full Native Hub (30+ Movies & Books Expressions)\n"
        "• ✅ Unlimited Grammar Diagnostics & Monthly Pack Updates\n\n"
        f"💰 Price: {price_line}\n\n"
        f"💳 Card: <code>{p['card_number']}</code>\n"
        f"👤 Holder: <b>{p['card_holder']}</b>\n\n"
        "After transferring, tap below and upload your payment receipt."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📤 Send Payment Receipt", callback_data="user:send_receipt")]])
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "user:send_receipt")
async def cb_send_receipt(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserActionStates.waiting_receipt)
    await callback.message.answer("📤 Upload a clear <b>photo or PDF screenshot</b> of your payment receipt now (or send /start to cancel).")
    await callback.answer()


@dp.message(UserActionStates.waiting_receipt, F.photo | F.document)
async def msg_receive_receipt(message: Message, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not user:
        return
    p = await db.get_effective_price(user["user_id"])
    file_id = message.photo[-1].file_id if message.photo else message.document.file_id
    file_type = "photo" if message.photo else "document"

    pid = await db.create_payment(user["user_id"], p["final_price"], file_id, file_type)
    await state.clear()
    await message.answer(f"✅ <b>Receipt #{pid} Received!</b>\nOur administrator is verifying your transfer now.")

    admin_ids = await db.get_admin_notify_ids()
    caption = (
        f"<b>🔔 New Pro Receipt #{pid}</b>\n"
        f"User: <b>{user['full_name']}</b> (@{user['username'] or 'none'})\n"
        f"ID: <code>{user['user_id']}</code> | Phone: <code>{user['phone']}</code>\n"
        f"Amount: <b>{_fmt_uzs(p['final_price'])}</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Approve (30d)", callback_data=f"adm:pay:ok30:{pid}"), InlineKeyboardButton(text="✅ Approve (90d)", callback_data=f"adm:pay:ok90:{pid}")],
        [InlineKeyboardButton(text="❌ Reject", callback_data=f"adm:pay:no:{pid}")],
    ])
    for aid in admin_ids:
        try:
            if file_type == "document":
                await bot.send_document(aid, file_id, caption=caption, reply_markup=kb)
            else:
                await bot.send_photo(aid, file_id, caption=caption, reply_markup=kb)
        except Exception as exc:
            logger.warning("Failed to notify admin %s: %s", aid, exc)


@dp.message(UserActionStates.waiting_receipt)
async def msg_receipt_invalid(message: Message):
    await message.answer("Please upload a <b>photo or PDF file</b> of your receipt, or tap /start to cancel.")


@dp.message(F.text == "🎟 Promo Code")
async def msg_promo_start(message: Message, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not user:
        await message.answer("Please tap /start to register first.")
        return
    await state.set_state(UserActionStates.waiting_promo)
    await message.answer("🎟 Enter your <b>Promo Code</b> (e.g. <code>STS50</code>):")


@dp.message(UserActionStates.waiting_promo)
async def msg_promo_redeem(message: Message, state: FSMContext):
    ok, feedback, _ = await db.redeem_promo(message.from_user.id, message.text or "")
    await state.clear()
    await message.answer(f"{'🎉' if ok else '❌'} {feedback}")


async def subscription_watcher():
    while True:
        try:
            expiring_ids, expired_ids = await db.check_subscriptions()
            for uid in expiring_ids:
                try:
                    await bot.send_message(uid, "⏳ <b>Pro Reminder:</b> Your SPEAK TO SCORE Pro access expires in under 48 hours. Tap <b>💎 Upgrade to Pro</b> to renew.")
                except Exception:
                    pass
            for uid in expired_ids:
                try:
                    await bot.send_message(uid, "ℹ️ Your SPEAK TO SCORE Pro subscription ended and switched to the Free plan. Renew anytime via <b>💎 Upgrade to Pro</b>.")
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Watcher error: %s", exc)
        await asyncio.sleep(6 * 3600)


# -------------------- SCORING & DIAGNOSTIC LOGIC --------------------

def _score_to_ielts_band(correct: int, total: int) -> float:
    if total <= 0:
        return 4.0
    pct = correct / total
    if pct >= 0.95:
        return 9.0
    if pct >= 0.88:
        return 8.5
    if pct >= 0.80:
        return 8.0
    if pct >= 0.70:
        return 7.5
    if pct >= 0.60:
        return 7.0
    if pct >= 0.50:
        return 6.5
    if pct >= 0.40:
        return 6.0
    if pct >= 0.30:
        return 5.5
    if pct >= 0.20:
        return 5.0
    return 4.5


def _evaluate_grammar_diagnostic(answers: dict, target_band: float) -> dict:
    correct = 0
    topic_stats: dict[str, list[int]] = {}
    review = []

    for q in GRAMMAR_QUESTIONS:
        qid = q["id"]
        user_idx = answers.get(str(qid), answers.get(qid, None))
        is_ok = (user_idx == q["answer"])
        if is_ok:
            correct += 1

        t = q["topic"]
        if t not in topic_stats:
            topic_stats[t] = [0, 0]
        topic_stats[t][1] += 1
        if is_ok:
            topic_stats[t][0] += 1

        review.append({
            "id": qid, "topic": t, "q": q["q"], "is_correct": is_ok,
            "user_answer": q["options"][user_idx] if isinstance(user_idx, int) and 0 <= user_idx < len(q["options"]) else "No answer",
            "correct_answer": q["options"][q["answer"]],
            "explanation": q["explanation"],
        })

    total = len(GRAMMAR_QUESTIONS)
    pct = round((correct / total) * 100)

    if pct >= 90:
        cefr, g_band = "C1+", 8.5
    elif pct >= 75:
        cefr, g_band = "C1", 7.5
    elif pct >= 60:
        cefr, g_band = "B2", 6.5
    elif pct >= 45:
        cefr, g_band = "B1+", 6.0
    elif pct >= 30:
        cefr, g_band = "B1", 5.5
    else:
        cefr, g_band = "A2", 4.5

    band_gap = max(0.0, target_band - g_band)
    weeks_needed = 2 if band_gap == 0 else max(3, int(round(band_gap * 5.5)))

    breakdown = []
    weak_topics = []
    for topic, (c_num, t_num) in topic_stats.items():
        tp = round((c_num / t_num) * 100)
        breakdown.append({"topic": topic, "correct": c_num, "total": t_num, "pct": tp})
        if tp < 70:
            weak_topics.append(topic)
    breakdown.sort(key=lambda x: x["pct"])

    weak_str = ", ".join(weak_topics[:3]) if weak_topics else "advanced stylistic accuracy (Inversion & Participle Clauses)"
    if band_gap == 0:
        summary_advice = (
            f"Strong work! Your Grammar Band ({g_band}) already meets or exceeds your IELTS {target_band} target. "
            f"Spend {weeks_needed} weeks polishing error-free complex structures under timed exam conditions."
        )
    else:
        summary_advice = (
            f"Your current Grammar level is {cefr} (Band {g_band}). To reach IELTS {target_band} "
            f"with 45 minutes of focused daily practice, plan for approximately {weeks_needed} weeks. "
            f"Your top priority areas are: {weak_str}."
        )

    w1 = max(1, weeks_needed // 3)
    w2 = max(w1 + 1, (weeks_needed * 2) // 3)
    roadmap = [
        {"phase": f"Weeks 1–{w1} • Repair Core Weaknesses", "focus": f"Fix recurring mistakes in: {weak_str}. Drill 15 targeted sentences daily and write 5 original IELTS examples per rule."},
        {"phase": f"Weeks {w1 + 1}–{w2} • Complex Sentence Range", "focus": "Master relative clauses, passive voice for Task 1 processes, mixed conditionals, and concessive linkers ('Although / Despite / Whereas')."},
        {"phase": f"Weeks {w2 + 1}–{weeks_needed} • Band {target_band} Exam Precision", "focus": "Apply grammar automatically in timed Writing Task 1/2 paragraphs and Speaking Part 3 answers, then retake this diagnostic to confirm mastery."},
    ]

    return {
        "score": correct, "total": total, "percent": pct,
        "cefr": cefr, "grammar_band": g_band, "target_band": target_band,
        "weeks_needed": weeks_needed, "summary_advice": summary_advice,
        "roadmap": roadmap, "topic_breakdown": breakdown, "review": review,
    }


# -------------------- FASTAPI SERVER & MINI APP API --------------------

def verify_telegram_init_data(init_data: str) -> dict | None:
    if not init_data:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        if "user" in parsed:
            return json.loads(parsed["user"])
        return None
    except Exception:
        return None


def make_session_token(user_id: int, username: str | None = "") -> str:
    clean_u = (username or "").strip().lstrip("@").lower()
    payload = f"{user_id}:{clean_u}"
    sig = hmac.new(BOT_TOKEN.encode(), f"sts_sess:{payload}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}:{sig}"


def verify_session_token(token: str) -> tuple[int, str] | None:
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(":")
    if len(parts) != 3:
        return None
    uid_s, uname, sig = parts
    if not uid_s.isdigit():
        return None
    expected = make_session_token(int(uid_s), uname).split(":")[2]
    if not hmac.compare_digest(sig, expected):
        return None
    return int(uid_s), uname


async def resolve_request_user(body: dict) -> tuple[dict | None, str | None]:
    """
    Bulletproof identity resolver:
    1. Verifies Telegram WebApp initData -> remembers ID & @username automatically EVEN WITHOUT /start!
    2. Falls back to server-signed sessionToken (saved in localStorage) if initData wasn't passed (e.g. direct link/reload).
    Always reads live Pro status & pro_grants from Neon PostgreSQL.
    """
    init_data = body.get("initData", "")
    session_token = body.get("sessionToken", "")

    tg_user = verify_telegram_init_data(init_data)
    if tg_user and tg_user.get("id"):
        uid = int(tg_user["id"])
        uname = tg_user.get("username") or ""
        first = tg_user.get("first_name") or ""
        last = tg_user.get("last_name") or ""
        full_name = f"{first} {last}".strip() or (f"@{uname}" if uname else f"Learner {uid}")
        user = await db.ensure_telegram_user(uid, uname, full_name)
        await db.is_admin_account(uid, uname)
        return user, make_session_token(uid, user.get("username") or uname)

    sess = verify_session_token(session_token)
    if sess:
        uid, uname = sess
        user = await db.ensure_telegram_user(uid, uname, None)
        return user, make_session_token(uid, user.get("username") or uname)

    return None, None


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    await db.init_db()
    watcher_task = asyncio.create_task(subscription_watcher())
    polling_task = None

    if WEBAPP_URL.startswith("https://"):
        webhook_url = f"{WEBAPP_URL}{WEBHOOK_PATH}"
        await bot.set_webhook(webhook_url, drop_pending_updates=True)
        logger.info("Webhook active at %s", webhook_url)
    else:
        await bot.delete_webhook(drop_pending_updates=True)
        polling_task = asyncio.create_task(dp.start_polling(bot))
        logger.info("Running in local polling mode.")

    yield

    watcher_task.cancel()
    if polling_task:
        polling_task.cancel()
    await bot.session.close()
    await db.close_db()


app = FastAPI(title="SPEAK TO SCORE Phase 2.5 API", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "brand": "SPEAK TO SCORE", "phase": "2.5"}


@app.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def serve_webapp():
    html_path = Path(__file__).parent / "index.html"
    if not html_path.exists():
        html_path = Path(__file__).parent / "webapp" / "index.html"
    if not html_path.exists():
        raise HTTPException(status_code=404, detail="index.html not found.")
    return HTMLResponse(
        content=html_path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.post("/api/bootstrap")
async def api_bootstrap(request: Request):
    body = await request.json()
    user, session_token = await resolve_request_user(body)
    counts = await db.get_content_counts()
    support = await db.get_setting("support_username", "@Abdullayev24")

    if user:
        uid = user["user_id"]
        pricing = await db.get_effective_price(uid)
        history = await db.get_user_mock_history(uid)
        needs_bot_profile = (user.get("phone") in (None, "", "Telegram Sync"))
        return JSONResponse({
            "authenticated": True,
            "registered": True,
            "needs_bot_profile": needs_bot_profile,
            "session_token": session_token,
            "user": {
                "user_id": user["user_id"],
                "full_name": user["full_name"],
                "username": user.get("username") or "",
                "phone": user["phone"],
                "age": user["age"],
                "current_level": user["current_level"],
                "target_band": user["target_band"],
                "goal": user["goal"],
                "is_pro": bool(user["is_pro"]),
                "pro_until": user["pro_until"].strftime("%Y-%m-%d") if user["pro_until"] else ("Lifetime" if user["is_pro"] else None),
                "grammar_level": user["grammar_level"],
                "grammar_score": user["grammar_score"],
                "free_mocks_used": user["free_mocks_used"],
            },
            "pricing": pricing,
            "counts": counts,
            "support": support,
            "history": history,
        })

    pricing = await db.get_effective_price()
    return JSONResponse({
        "authenticated": False,
        "registered": False,
        "preview": True,
        "session_token": None,
        "user": {
            "user_id": None,
            "username": "",
            "full_name": "Guest Learner",
            "current_level": "B2",
            "target_band": 7.5,
            "goal": "IELTS Prep",
            "is_pro": False,
            "pro_until": None,
            "grammar_level": None,
        },
        "pricing": pricing,
        "counts": counts,
        "support": support,
        "history": [],
    })


@app.get("/api/grammar/questions")
async def api_grammar_questions():
    safe = [{"id": q["id"], "topic": q["topic"], "level": q["level"], "q": q["q"], "options": q["options"]} for q in GRAMMAR_QUESTIONS]
    return {"questions": safe}


@app.post("/api/grammar/submit")
async def api_grammar_submit(request: Request):
    body = await request.json()
    user, _ = await resolve_request_user(body)
    answers = body.get("answers", {})
    target_band = float(user.get("target_band") or 7.0) if user else 7.0

    result = _evaluate_grammar_diagnostic(answers, target_band)
    if user:
        await db.save_grammar_result(user["user_id"], result["score"], f"{result['cefr']} (Band {result['grammar_band']})")
    return JSONResponse(result)


@app.get("/api/mocks")
async def api_mocks_list():
    return {"mocks": await db.get_all_mocks_meta()}


# IMPORTANT: /api/mocks/submit MUST stay above /api/mocks/{mock_id}
@app.post("/api/mocks/submit")
async def api_mock_submit(request: Request):
    body = await request.json()
    user, _ = await resolve_request_user(body)
    mock_id = body.get("mock_id", "")
    answers = body.get("answers", {})
    cheated = bool(body.get("cheated", False))

    mock = await db.get_mock_payload(mock_id)
    if not mock:
        raise HTTPException(status_code=404, detail="Mock not found")

    questions = mock.get("questions", [])
    total = len(questions)

    if cheated:
        score, band, pct, review = 0, 0.0, 0, []
    else:
        score = 0
        review = []
        for q in questions:
            qid = q["id"]
            u_idx = answers.get(str(qid), answers.get(qid, None))
            ok = (u_idx == q["answer"])
            if ok:
                score += 1
            review.append({
                "id": qid, "q": q["q"], "is_correct": ok,
                "user_answer": q["options"][u_idx] if isinstance(u_idx, int) and 0 <= u_idx < len(q["options"]) else "No answer",
                "correct_answer": q["options"][q["answer"]],
                "exp": q.get("exp", ""),
            })
        band = _score_to_ielts_band(score, total)
        pct = round((score / total) * 100) if total else 0

    if user:
        await db.save_mock_result(user["user_id"], mock_id, mock["section"], score, total, band, cheated)

    return JSONResponse({
        "mock_id": mock_id, "score": score, "total": total, "percent": pct,
        "band": band, "cheated": cheated, "review": review,
    })


@app.post("/api/mocks/{mock_id}")
async def api_mock_detail(mock_id: str, request: Request):
    body = await request.json()
    user, _ = await resolve_request_user(body)
    mock = await db.get_mock_payload(mock_id)
    if not mock:
        raise HTTPException(status_code=404, detail="Mock not found")

    if not mock.get("is_free", False):
        is_pro = bool(user and user.get("is_pro"))
        if not is_pro:
            raise HTTPException(status_code=403, detail="Pro subscription required")

    safe_questions = [{"id": q["id"], "type": q.get("type", "MCQ"), "q": q["q"], "options": q["options"]} for q in mock.get("questions", [])]
    return JSONResponse({
        "mock_id": mock["mock_id"], "title": mock["title"], "section": mock["section"],
        "source_tag": mock.get("source_tag", "Cambridge IELTS 11-18 Standard"),
        "duration_minutes": mock.get("duration_minutes", 60),
        "passage": mock.get("passage", ""),
        "audio_script": mock.get("audio_script", ""),
        "audio_url": mock.get("audio_url", ""),
        "questions": safe_questions,
    })


@app.get("/api/vocab")
async def api_vocab():
    return {"vocab": await db.get_all_vocab()}


@app.get("/api/lessons")
async def api_lessons():
    lessons, native = await db.get_all_lessons_and_native()
    return {"lessons": lessons, "native": native}

# -------------------- SERVER-SIDE BRITISH ENGLISH MP3 TTS --------------------

TTS_CACHE_DIR = Path("/tmp/sts_tts_cache")
TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_tts_locks: dict[str, asyncio.Lock] = {}


def _split_tts_chunks(text: str, max_len: int = 175) -> list[str]:
    """Split text cleanly along sentence/clause/word boundaries for reliable TTS."""
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return []
    if len(clean) <= max_len:
        return [clean]

    chunks: list[str] = []
    cur = ""
    for part in re.split(r"(?<=[.!?;:,])\s+", clean):
        if len(part) <= max_len:
            if not cur:
                cur = part
            elif len(cur) + 1 + len(part) <= max_len:
                cur = f"{cur} {part}"
            else:
                chunks.append(cur)
                cur = part
        else:
            if cur:
                chunks.append(cur)
                cur = ""
            words = part.split(" ")
            buf = ""
            for w in words:
                if not buf:
                    buf = w[:max_len]
                elif len(buf) + 1 + len(w) <= max_len:
                    buf = f"{buf} {w}"
                else:
                    chunks.append(buf)
                    buf = w[:max_len]
            if buf:
                cur = buf
    if cur:
        chunks.append(cur)
    return chunks


def _is_valid_mp3(data: bytes) -> bool:
    if not data or len(data) < 200:
        return False
    if data[:3] == b"ID3":
        return True
    if data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return True
    return False


async def _aiohttp_google_tts(text: str, out_path: Path) -> bool:
    """Zero-dependency British English MP3 generator using aiohttp (bundled with aiogram)."""
    import aiohttp
    from urllib.parse import quote

    chunks = _split_tts_chunks(text, max_len=175)
    if not chunks:
        return False

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "audio/mpeg,audio/*;q=0.9,*/*;q=0.8",
        "Referer": "https://translate.google.co.uk/",
    }

    endpoints = [
        "https://translate.googleapis.com/translate_tts?ie=UTF-8&client=gtx&tl=en-GB&q={q}",
        "https://translate.google.co.uk/translate_tts?ie=UTF-8&client=tw-ob&tl=en-GB&q={q}",
        "https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=en&q={q}",
    ]

    timeout = aiohttp.ClientTimeout(total=20)
    mp3_parts: list[bytes] = []

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for chunk in chunks:
            q_enc = quote(chunk, safe="")
            chunk_bytes = None
            for tpl in endpoints:
                try:
                    async with session.get(tpl.format(q=q_enc)) as resp:
                        if resp.status == 200:
                            raw = await resp.read()
                            if _is_valid_mp3(raw):
                                chunk_bytes = raw
                                break
                except Exception as exc:
                    logger.warning("aiohttp TTS endpoint failed: %s", exc)
            if not chunk_bytes:
                return False
            mp3_parts.append(chunk_bytes)

    combined = b"".join(mp3_parts)
    if not _is_valid_mp3(combined):
        return False
    out_path.write_bytes(combined)
    return True


def _gtts_save_sync(text: str, out_path: str):
    from gtts import gTTS
    tts = gTTS(text=text, lang="en", tld="co.uk", slow=False)
    tts.save(out_path)


async def _generate_tts_mp3(text: str, voice: str = "en-GB-SoniaNeural") -> Path:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Empty TTS text")

    key = hashlib.md5(f"v2|{voice}|{clean}".encode("utf-8")).hexdigest()
    target = TTS_CACHE_DIR / f"{key}.mp3"
    if target.exists() and target.stat().st_size > 200:
        return target

    lock = _tts_locks.setdefault(key, asyncio.Lock())
    async with lock:
        if target.exists() and target.stat().st_size > 200:
            return target

        tmp_path = TTS_CACHE_DIR / f"{key}.tmp.mp3"
        generated = False

        # 1. Primary: Studio-quality British Neural voice (edge-tts, if installed)
        try:
            import edge_tts
            comm = edge_tts.Communicate(clean, voice)
            await asyncio.wait_for(comm.save(str(tmp_path)), timeout=14.0)
            if tmp_path.exists() and _is_valid_mp3(tmp_path.read_bytes()):
                generated = True
        except Exception as exc:
            logger.warning("edge-tts skipped/failed: %s", exc)

        # 2. Secondary: Zero-dependency built-in aiohttp British Google TTS (no extra pip needed!)
        if not generated:
            try:
                generated = await asyncio.wait_for(_aiohttp_google_tts(clean, tmp_path), timeout=20.0)
            except Exception as exc:
                logger.warning("aiohttp British TTS failed: %s", exc)

        # 3. Tertiary: gTTS library fallback (if installed)
        if not generated:
            try:
                await asyncio.wait_for(asyncio.to_thread(_gtts_save_sync, clean, str(tmp_path)), timeout=15.0)
                if tmp_path.exists() and _is_valid_mp3(tmp_path.read_bytes()):
                    generated = True
            except Exception as exc:
                logger.error("gTTS fallback failed: %s", exc)

        if not generated:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail="Audio generation temporarily unavailable")

        os.replace(tmp_path, target)
        return target


@app.api_route("/api/tts/speak", methods=["GET", "HEAD"])
async def api_tts_speak(text: str = ""):
    trimmed = text.strip()[:600]
    if not trimmed:
        raise HTTPException(status_code=400, detail="Missing text parameter")
    mp3_path = await _generate_tts_mp3(trimmed, voice="en-GB-SoniaNeural")
    return FileResponse(
        path=str(mp3_path),
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=86400", "Accept-Ranges": "bytes"},
    )


@app.api_route("/api/tts/mock/{mock_id}", methods=["GET", "HEAD"])
async def api_tts_mock(mock_id: str):
    mock = await db.get_mock_payload(mock_id)
    if not mock or not mock.get("audio_script"):
        raise HTTPException(status_code=404, detail="Listening audio script not found")
    mp3_path = await _generate_tts_mp3(mock["audio_script"], voice="en-GB-RyanNeural")
    return FileResponse(
        path=str(mp3_path),
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=86400", "Accept-Ranges": "bytes"},
    )


async def _check_admin_api_password(body: dict):
    pw = str(body.get("password", ""))
    if not await db.verify_admin_password(pw):
        raise HTTPException(status_code=401, detail="Invalid admin password")


@app.post("/api/admin/overview")
async def api_admin_overview(request: Request):
    body = await request.json()
    await _check_admin_api_password(body)
    return JSONResponse({
        "stats": await db.get_stats(),
        "pricing": await db.get_effective_price(),
        "pro_users": await db.list_pro_users(limit=50),
        "recent_users": await db.list_recent_users(limit=25),
    })


@app.post("/api/admin/set_pro")
async def api_admin_set_pro(request: Request):
    body = await request.json()
    await _check_admin_api_password(body)
    q = str(body.get("query", "")).strip()
    mode = str(body.get("mode", "30"))
    ok, target_uid, msg, notice = await db.grant_or_revoke_by_query(q, mode)
    if ok and target_uid and notice:
        try:
            await bot.send_message(target_uid, notice)
        except Exception:
            pass
    return JSONResponse({"ok": ok, "message": msg})


@app.post("/api/admin/settings")
async def api_admin_settings(request: Request):
    body = await request.json()
    await _check_admin_api_password(body)
    allowed = ("pro_price", "discount_price", "discount_label", "discount_active", "card_number", "card_holder")
    for k in allowed:
        if k in body and body[k] is not None and str(body[k]).strip() != "":
            await db.set_setting(k, str(body[k]).strip())
    return JSONResponse({"ok": True, "pricing": await db.get_effective_price()})


@app.post("/api/admin/promo")
async def api_admin_promo(request: Request):
    body = await request.json()
    await _check_admin_api_password(body)
    code = str(body.get("code", "")).strip().upper()
    disc = int(body.get("discount_percent", 0))
    days = int(body.get("free_pro_days", 0))
    max_uses = int(body.get("max_uses", 50))
    if len(code) < 3 or disc < 0 or disc > 95 or max_uses < 1:
        return JSONResponse({"ok": False, "message": "❌ Invalid code, discount (0–95), or max uses."})
    await db.create_promo(code, disc, days, max_uses)
    return JSONResponse({"ok": True, "message": f"✅ Promo code {code} created!"})
