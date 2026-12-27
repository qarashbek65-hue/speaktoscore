import os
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
from fastapi.responses import HTMLResponse, JSONResponse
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


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    username = message.from_user.username

    await db.is_admin(uid, username)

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
            "Tap the button below to launch your interactive IELTS & English workspace.",
            reply_markup=_main_menu_kb()
        )
        inline_kb = _open_app_inline_kb()
        if inline_kb:
            await message.answer("Ready for today's session?", reply_markup=inline_kb)
        return

    phone_kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Share Phone Number", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await state.set_state(RegStates.phone)
    await message.answer(
        "🎙 <b>Welcome to SPEAK TO SCORE</b>\n"
        "<i>STS by Abdullayev — Your Complete IELTS & Native Fluency Platform</i>\n\n"
        "Let's personalize your learning roadmap in 30 seconds.\n\n"
        "<b>Step 1/6:</b> Please share your phone number using the button below.",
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
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=suggested)]] if suggested else [],
        resize_keyboard=True,
        one_time_keyboard=True,
    ) if suggested else ReplyKeyboardRemove()

    await message.answer(
        "<b>Step 2/6:</b> What is your <b>Full Name</b>?",
        reply_markup=kb
    )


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
    await message.answer(
        "<b>Step 3/6:</b> How old are you? (Enter a number, e.g. <code>20</code>)",
        reply_markup=ReplyKeyboardRemove()
    )


@dp.message(RegStates.age)
async def reg_age(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (10 <= int(raw) <= 90):
        await message.answer("Please enter a valid age between 10 and 90.")
        return
    await state.update_data(age=int(raw))
    await state.set_state(RegStates.level)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="A1 Beginner", callback_data="reg:lvl:A1"),
            InlineKeyboardButton(text="A2 Elementary", callback_data="reg:lvl:A2"),
        ],
        [
            InlineKeyboardButton(text="B1 Intermediate", callback_data="reg:lvl:B1"),
            InlineKeyboardButton(text="B2 Upper-Int", callback_data="reg:lvl:B2"),
        ],
        [
            InlineKeyboardButton(text="C1 Advanced", callback_data="reg:lvl:C1"),
        ]
    ])
    await message.answer("<b>Step 4/6:</b> Select your <b>current English level</b>:", reply_markup=kb)


@dp.callback_query(RegStates.level, F.data.startswith("reg:lvl:"))
async def reg_level(callback: CallbackQuery, state: FSMContext):
    lvl = callback.data.split(":")[2]
    await state.update_data(current_level=lvl)
    await state.set_state(RegStates.target_band)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="IELTS 6.0", callback_data="reg:band:6.0"),
            InlineKeyboardButton(text="IELTS 6.5", callback_data="reg:band:6.5"),
            InlineKeyboardButton(text="IELTS 7.0", callback_data="reg:band:7.0"),
        ],
        [
            InlineKeyboardButton(text="IELTS 7.5", callback_data="reg:band:7.5"),
            InlineKeyboardButton(text="IELTS 8.0", callback_data="reg:band:8.0"),
            InlineKeyboardButton(text="IELTS 8.5+", callback_data="reg:band:8.5"),
        ]
    ])
    await callback.message.edit_text("<b>Step 5/6:</b> What is your <b>target IELTS band score</b>?", reply_markup=kb)
    await callback.answer()


@dp.callback_query(RegStates.target_band, F.data.startswith("reg:band:"))
async def reg_band(callback: CallbackQuery, state: FSMContext):
    band = float(callback.data.split(":")[2])
    await state.update_data(target_band=band)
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
        user_id=callback.from_user.id,
        username=callback.from_user.username,
        full_name=data["full_name"],
        phone=data["phone"],
        age=data["age"],
        current_level=data["current_level"],
        target_band=data["target_band"],
        goal=goal,
    )
    await state.clear()

    await callback.message.edit_text(
        "✅ <b>Profile Created Successfully!</b>\n\n"
        f"👤 Name: <b>{data['full_name']}</b>\n"
        f"📊 Level: <b>{data['current_level']}</b> → Target: <b>IELTS {data['target_band']}</b>\n"
        f"🎯 Goal: <b>{goal}</b>\n\n"
        "Your personal <b>SPEAK TO SCORE</b> workspace is ready!"
    )
    await callback.message.answer(
        "Tap <b>🚀 Open SPEAK TO SCORE</b> below to begin your Grammar Diagnostic and IELTS prep.",
        reply_markup=_main_menu_kb()
    )
    inline_kb = _open_app_inline_kb()
    if inline_kb:
        await callback.message.answer("Open the interactive app:", reply_markup=inline_kb)
    await callback.answer("Welcome aboard!")


@dp.message(F.text == "🚀 Open SPEAK TO SCORE")
async def msg_open_app_fallback(message: Message):
    inline_kb = _open_app_inline_kb()
    if inline_kb:
        await message.answer("Launch the SPEAK TO SCORE platform:", reply_markup=inline_kb)
    else:
        await message.answer("⚙️ WebApp URL is being configured. Please check back in a moment.")


@dp.message(F.text == "👤 My Profile")
async def msg_profile(message: Message):
    user = await db.get_user(message.from_user.id)
    if not user:
        await message.answer("Please tap /start to create your profile first.")
        return

    if user["is_pro"]:
        plan = (
            f"💎 PRO (until {user['pro_until'].strftime('%Y-%m-%d')})"
            if user["pro_until"] else "💎 PRO (Lifetime)"
        )
    else:
        plan = "🆓 FREE Plan"

    await message.answer(
        "<b>👤 Your SPEAK TO SCORE Profile</b>\n\n"
        f"Name: <b>{user['full_name']}</b>\n"
        f"Phone: <code>{user['phone']}</code>\n"
        f"Age: <b>{user['age']}</b>\n"
        f"English Level: <b>{user['current_level']}</b>\n"
        f"Target Band: <b>IELTS {user['target_band']}</b>\n"
        f"Goal: <b>{user['goal']}</b>\n"
        f"Subscription: <b>{plan}</b>\n"
        f"Grammar Level: <b>{user['grammar_level'] or 'Pending Diagnostic'}</b>"
    )


@dp.message(F.text == "🆘 Support")
async def msg_support(message: Message):
    support_handle = await db.get_setting("support_username", "@Abdullayev24")
    await message.answer(
        "<b>🆘 SPEAK TO SCORE Support</b>\n\n"
        f"Need help with your account, Pro upgrade, or feedback?\n"
        f"Contact our administrator directly: <b>{support_handle}</b>"
    )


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
        "<b>💎 SPEAK TO SCORE — PRO MEMBERSHIP</b>\n"
        f"{sale_note}{promo_note}\n\n"
        "<b>Unlock Everything Unlimited:</b>\n"
        "• ✅ All 10+ Full IELTS Reading & Listening Mocks (Cambridge 11–18 Standard)\n"
        "• ✅ Unlimited Vocabulary Vault (B1 → IELTS 8.5+ with Uzbek toggle)\n"
        "• ✅ Complete Band 7.0–9.0 Writing & Speaking Strategy Lessons\n"
        "• ✅ Native Movies & Books Expression Library\n"
        "• ✅ Unlimited Grammar Diagnostics & Priority Updates\n\n"
        f"💰 Price: {price_line}\n\n"
        f"<b>Payment Details:</b>\n"
        f"💳 Card: <code>{p['card_number']}</code>\n"
        f"👤 Holder: <b>{p['card_holder']}</b>\n\n"
        "After transferring, tap the button below and send your payment screenshot."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 Send Payment Receipt", callback_data="user:send_receipt")]
    ])
    await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data == "user:send_receipt")
async def cb_send_receipt(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserActionStates.waiting_receipt)
    await callback.message.answer(
        "📤 Please send a clear <b>photo or PDF screenshot</b> of your payment receipt now.\n"
        "<i>(Or send /start to cancel)</i>"
    )
    await callback.answer()


@dp.message(UserActionStates.waiting_receipt, F.photo | F.document)
async def msg_receive_receipt(message: Message, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not user:
        return
    p = await db.get_effective_price(user["user_id"])

    if message.photo:
        file_id = message.photo[-1].file_id
        file_type = "photo"
    else:
        file_id = message.document.file_id
        file_type = "document"

    pid = await db.create_payment(user["user_id"], p["final_price"], file_id, file_type)
    await state.clear()

    await message.answer(
        f"✅ <b>Receipt #{pid} Received!</b>\n\n"
        "Our administrator is verifying your transfer. You will receive an instant notification as soon as Pro is activated."
    )

    admin_ids = await db.get_admin_notify_ids()
    caption = (
        f"<b>🔔 New Pro Payment Receipt #{pid}</b>\n\n"
        f"User: <b>{user['full_name']}</b> (@{user['username'] or 'none'})\n"
        f"ID: <code>{user['user_id']}</code> | Phone: <code>{user['phone']}</code>\n"
        f"Amount: <b>{_fmt_uzs(p['final_price'])}</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Approve (30d)", callback_data=f"adm:pay:ok30:{pid}"),
            InlineKeyboardButton(text="✅ Approve (90d)", callback_data=f"adm:pay:ok90:{pid}"),
        ],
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
    prefix = "🎉" if ok else "❌"
    await message.answer(f"{prefix} {feedback}")


async def subscription_watcher():
    while True:
        try:
            expiring_ids, expired_ids = await db.check_subscriptions()
            for uid in expiring_ids:
                try:
                    await bot.send_message(
                        uid,
                        "⏳ <b>Pro Subscription Reminder</b>\n\n"
                        "Your <b>SPEAK TO SCORE Pro</b> access expires in less than 48 hours. "
                        "Tap <b>💎 Upgrade to Pro</b> to renew without interruption."
                    )
                except Exception:
                    pass
            for uid in expired_ids:
                try:
                    await bot.send_message(
                        uid,
                        "ℹ️ Your <b>SPEAK TO SCORE Pro</b> subscription has ended and your account is now on the Free plan.\n"
                        "Tap <b>💎 Upgrade to Pro</b> anytime to reactivate unlimited access."
                    )
                except Exception:
                    pass
        except Exception as exc:
            logger.error("Subscription watcher error: %s", exc)
        await asyncio.sleep(6 * 3600)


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


@asynccontextmanager
async def lifespan(app: FastAPI):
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
        logger.info("Running in local polling mode (no HTTPS WEBAPP_URL set).")

    yield

    watcher_task.cancel()
    if polling_task:
        polling_task.cancel()
    await bot.session.close()
    await db.close_db()


app = FastAPI(title="SPEAK TO SCORE API", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "brand": "SPEAK TO SCORE", "phase": 1}


@app.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def serve_webapp():
    html_path = Path(__file__).parent / "webapp" / "index.html"
    if not html_path.exists():
        html_path = Path(__file__).parent / "index.html"
    if not html_path.exists():
        raise HTTPException(status_code=404, detail="Mini App index.html not found.")
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


@app.post("/api/bootstrap")
async def api_bootstrap(request: Request):
    body = await request.json()
    init_data = body.get("initData", "")
    tg_user = verify_telegram_init_data(init_data)

    counts = await db.get_content_counts()
    support = await db.get_setting("support_username", "@Abdullayev24")

    if tg_user:
        uid = int(tg_user["id"])
        user = await db.get_user(uid)
        pricing = await db.get_effective_price(uid)
        if not user:
            return JSONResponse({
                "authenticated": True,
                "registered": False,
                "pricing": pricing,
                "counts": counts,
                "support": support,
            })
        return JSONResponse({
            "authenticated": True,
            "registered": True,
            "user": {
                "user_id": user["user_id"],
                "full_name": user["full_name"],
                "username": user["username"],
                "phone": user["phone"],
                "age": user["age"],
                "current_level": user["current_level"],
                "target_band": user["target_band"],
                "goal": user["goal"],
                "is_pro": user["is_pro"],
                "pro_until": user["pro_until"].strftime("%Y-%m-%d") if user["pro_until"] else ("Lifetime" if user["is_pro"] else None),
                "grammar_level": user["grammar_level"],
                "grammar_score": user["grammar_score"],
                "free_mocks_used": user["free_mocks_used"],
            },
            "pricing": pricing,
            "counts": counts,
            "support": support,
        })

    pricing = await db.get_effective_price()
    return JSONResponse({
        "authenticated": False,
        "registered": False,
        "preview": True,
        "user": {
            "full_name": "Demo Learner",
            "current_level": "B2",
            "target_band": 7.5,
            "goal": "University",
            "is_pro": False,
            "pro_until": None,
            "grammar_level": None,
            "free_mocks_used": 0,
        },
        "pricing": pricing,
        "counts": counts,
        "support": support,
    })
