import io
import json
import asyncio
from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

import database as db

admin_router = Router()


class AdminStates(StatesGroup):
    find_user = State()
    set_base_price = State()
    set_sale_price = State()
    set_sale_label = State()
    set_card_number = State()
    set_card_holder = State()
    create_promo = State()
    broadcast_content = State()
    import_json = State()


def _fmt_uzs(amount: int | str) -> str:
    return f"{int(amount):,}".replace(",", " ") + " UZS"


async def _ensure_admin(event: Message | CallbackQuery) -> bool:
    user = event.from_user
    if not user:
        return False
    allowed = await db.is_admin(user.id, user.username)
    if not allowed:
        if isinstance(event, CallbackQuery):
            await event.answer("Access denied.", show_alert=True)
        return False
    return True


def _admin_home_kb(pending_count: int) -> InlineKeyboardMarkup:
    badge = f" ({pending_count})" if pending_count > 0 else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📊 Dashboard & Stats", callback_data="adm:stats"),
            InlineKeyboardButton(text=f"💳 Receipts{badge}", callback_data="adm:pending"),
        ],
        [
            InlineKeyboardButton(text="👤 Manage User / Pro", callback_data="adm:find_user"),
            InlineKeyboardButton(text="💰 Price & Sales", callback_data="adm:pricing"),
        ],
        [
            InlineKeyboardButton(text="🎟 Promo Codes", callback_data="adm:promos"),
            InlineKeyboardButton(text="📢 Broadcast", callback_data="adm:broadcast"),
        ],
        [
            InlineKeyboardButton(text="📦 Update Content (JSON)", callback_data="adm:import"),
        ],
    ])


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")]
    ])


@admin_router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    await state.clear()
    stats = await db.get_stats()
    await message.answer(
        "<b>🛠 SPEAK TO SCORE — Admin Control Center</b>\n\n"
        f"👥 Users: <b>{stats['total']}</b> (Pro: <b>{stats['pro']}</b> | Free: <b>{stats['free']}</b>)\n"
        f"💳 Pending Receipts: <b>{stats['pending']}</b>\n"
        f"💰 This Month Revenue: <b>{_fmt_uzs(stats['revenue_month'])}</b>",
        reply_markup=_admin_home_kb(stats["pending"])
    )


@admin_router.callback_query(F.data == "adm:home")
async def cb_admin_home(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    await state.clear()
    stats = await db.get_stats()
    await callback.message.edit_text(
        "<b>🛠 SPEAK TO SCORE — Admin Control Center</b>\n\n"
        f"👥 Users: <b>{stats['total']}</b> (Pro: <b>{stats['pro']}</b> | Free: <b>{stats['free']}</b>)\n"
        f"💳 Pending Receipts: <b>{stats['pending']}</b>\n"
        f"💰 This Month Revenue: <b>{_fmt_uzs(stats['revenue_month'])}</b>",
        reply_markup=_admin_home_kb(stats["pending"])
    )
    await callback.answer()


@admin_router.callback_query(F.data == "adm:stats")
async def cb_stats(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    st = await db.get_stats()
    pricing = await db.get_effective_price()
    sale_status = f"ON ({_fmt_uzs(pricing['discount_price'])})" if pricing["discount_active"] else "OFF"
    text = (
        "<b>📊 SPEAK TO SCORE — Live Analytics</b>\n\n"
        f"👥 Total Users: <b>{st['total']}</b> (+{st['today']} today)\n"
        f"💎 Active Pro: <b>{st['pro']}</b>\n"
        f"🆓 Free Users: <b>{st['free']}</b>\n\n"
        f"💰 Monthly Revenue: <b>{_fmt_uzs(st['revenue_month'])}</b>\n"
        f"🏦 Lifetime Revenue: <b>{_fmt_uzs(st['revenue_total'])}</b>\n"
        f"🏷 Base Price: <b>{_fmt_uzs(pricing['base_price'])}</b> | Sale: <b>{sale_status}</b>\n"
        f"⏳ Pending Receipts: <b>{st['pending']}</b>\n\n"
        f"📝 Mocks Taken: <b>{st['mocks_taken']}</b> (Anti-cheat 0-scores: <b>{st['cheated']}</b>)\n"
        f"📦 DB Content: <b>{st['mocks_db']}</b> Mocks | <b>{st['vocab_db']}</b> Vocab | <b>{st['lessons_db']}</b> Lessons"
    )
    await callback.message.edit_text(text, reply_markup=_back_kb())
    await callback.answer()


@admin_router.callback_query(F.data == "adm:find_user")
async def cb_find_user(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    await state.set_state(AdminStates.find_user)
    await callback.message.edit_text(
        "<b>👤 Manage User / Pro Access</b>\n\n"
        "Send the user's <b>Telegram ID</b>, <b>@username</b>, or <b>phone number</b>:",
        reply_markup=_back_kb()
    )
    await callback.answer()


def _user_manage_card(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    uid = user["user_id"]
    pro_str = "❌ Free"
    if user["is_pro"]:
        pro_str = (
            f"💎 Pro until {user['pro_until'].strftime('%Y-%m-%d')}"
            if user["pro_until"] else "💎 Pro (Lifetime)"
        )
    ban_str = "🚫 BANNED" if user["is_banned"] else "✅ Active"
    text = (
        f"<b>👤 User Profile</b>\n\n"
        f"Name: <b>{user['full_name']}</b>\n"
        f"ID: <code>{uid}</code> | @{user['username'] or 'none'}\n"
        f"Phone: <code>{user['phone']}</code>\n"
        f"Level: <b>{user['current_level']}</b> → Target <b>{user['target_band']}</b>\n"
        f"Status: <b>{pro_str}</b>\n"
        f"Account: <b>{ban_str}</b>\n"
        f"Grammar Diagnostic: <b>{user['grammar_level'] or 'Not taken'}</b>"
    )
    ban_btn_text = "✅ Unban User" if user["is_banned"] else "🚫 Ban User"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💎 +30 Days Pro", callback_data=f"adm:pro:{uid}:30"),
            InlineKeyboardButton(text="💎 +90 Days Pro", callback_data=f"adm:pro:{uid}:90"),
        ],
        [
            InlineKeyboardButton(text="♾ Lifetime Pro", callback_data=f"adm:pro:{uid}:life"),
            InlineKeyboardButton(text="❌ Revoke Pro", callback_data=f"adm:pro:{uid}:off"),
        ],
        [
            InlineKeyboardButton(text=ban_btn_text, callback_data=f"adm:ban:{uid}"),
        ],
        [
            InlineKeyboardButton(text="🔍 Search Another", callback_data="adm:find_user"),
            InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:home"),
        ]
    ])
    return text, kb


@admin_router.message(AdminStates.find_user)
async def msg_find_user(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    user = await db.find_user(message.text or "")
    if not user:
        await message.answer("❌ User not found. Try another ID, @username, or phone.", reply_markup=_back_kb())
        return
    await state.clear()
    text, kb = _user_manage_card(user)
    await message.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("adm:pro:"))
async def cb_toggle_pro(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin(callback):
        return
    _, _, uid_str, mode = callback.data.split(":")
    uid = int(uid_str)

    if mode == "off":
        await db.set_pro_status(uid, False)
        notice = "ℹ️ Your <b>SPEAK TO SCORE Pro</b> subscription has been updated to the Free plan."
    elif mode == "life":
        await db.set_pro_status(uid, True, days=None)
        notice = "🎉 Congratulations! <b>Lifetime Pro Access</b> has been activated on your SPEAK TO SCORE account!"
    else:
        days = int(mode)
        until = await db.set_pro_status(uid, True, days=days)
        notice = (
            f"🎉 Congratulations! <b>SPEAK TO SCORE Pro ({days} days)</b> is now active!\n"
            f"Valid until: <b>{until.strftime('%Y-%m-%d')}</b>\n\n"
            "Open the platform to enjoy unlimited Mocks, full Vocabulary Vault, and Band 7.0–9.0 lessons."
        )

    try:
        await bot.send_message(uid, notice)
    except Exception:
        pass

    user = await db.get_user(uid)
    if user:
        text, kb = _user_manage_card(user)
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Updated successfully!")


@admin_router.callback_query(F.data.startswith("adm:ban:"))
async def cb_toggle_ban(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    uid = int(callback.data.split(":")[2])
    user = await db.get_user(uid)
    if not user:
        await callback.answer("User not found.", show_alert=True)
        return
    await db.set_ban_status(uid, not user["is_banned"])
    updated = await db.get_user(uid)
    text, kb = _user_manage_card(updated)
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Account status updated.")


@admin_router.callback_query(F.data == "adm:pending")
async def cb_pending_payments(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin(callback):
        return
    items = await db.get_pending_payments(limit=5)
    if not items:
        await callback.message.edit_text("✅ No pending payment receipts right now.", reply_markup=_back_kb())
        await callback.answer()
        return

    await callback.answer(f"Loading {len(items)} pending receipt(s)...")
    for p in items:
        caption = (
            f"<b>💳 Receipt #{p['id']}</b>\n"
            f"User: <b>{p['full_name']}</b> (@{p['username'] or 'none'})\n"
            f"ID: <code>{p['user_id']}</code> | Phone: <code>{p['phone']}</code>\n"
            f"Expected Amount: <b>{_fmt_uzs(p['amount'])}</b>"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Approve (30d)", callback_data=f"adm:pay:ok30:{p['id']}"),
                InlineKeyboardButton(text="✅ Approve (90d)", callback_data=f"adm:pay:ok90:{p['id']}"),
            ],
            [
                InlineKeyboardButton(text="❌ Reject", callback_data=f"adm:pay:no:{p['id']}"),
            ]
        ])
        if p["file_type"] == "document":
            await bot.send_document(callback.from_user.id, p["file_id"], caption=caption, reply_markup=kb)
        else:
            await bot.send_photo(callback.from_user.id, p["file_id"], caption=caption, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("adm:pay:"))
async def cb_review_payment(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin(callback):
        return
    _, _, action, pid_str = callback.data.split(":")
    pid = int(pid_str)

    if action in ("ok30", "ok90"):
        days = 30 if action == "ok30" else 90
        payment = await db.update_payment_status(pid, "approved", callback.from_user.id)
        if not payment:
            await callback.answer("Already processed.", show_alert=True)
            return
        until = await db.set_pro_status(payment["user_id"], True, days=days)
        try:
            await bot.send_message(
                payment["user_id"],
                f"🎉 <b>Payment Approved!</b>\n\n"
                f"Your <b>SPEAK TO SCORE Pro ({days} days)</b> is now active until <b>{until.strftime('%Y-%m-%d')}</b>.\n"
                f"Tap <b>🚀 Open SPEAK TO SCORE</b> to unlock everything!"
            )
        except Exception:
            pass
        status_note = f"\n\n✅ <b>APPROVED ({days} days Pro)</b>"
    else:
        payment = await db.update_payment_status(pid, "rejected", callback.from_user.id)
        if not payment:
            await callback.answer("Already processed.", show_alert=True)
            return
        try:
            await bot.send_message(
                payment["user_id"],
                "❌ <b>Payment Verification Failed</b>\n\n"
                "We could not verify your receipt. Please double-check the transfer amount and send a clear screenshot, "
                "or contact support."
            )
        except Exception:
            pass
        status_note = "\n\n❌ <b>REJECTED</b>"

    try:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + status_note,
            reply_markup=None
        )
    except Exception:
        pass
    await callback.answer("Done!")


async def _render_pricing_panel() -> tuple[str, InlineKeyboardMarkup]:
    p = await db.get_effective_price()
    sale_btn = "🔴 Turn Sale OFF" if p["discount_active"] else "🟢 Turn Sale ON"
    text = (
        "<b>💰 Pricing, Sales & Payment Card</b>\n\n"
        f"Base Monthly Price: <b>{_fmt_uzs(p['base_price'])}</b>\n"
        f"Global Sale Active: <b>{'YES 🔥' if p['discount_active'] else 'NO'}</b>\n"
        f"Sale Price: <b>{_fmt_uzs(p['discount_price'])}</b>\n"
        f"Sale Banner: <b>{p['discount_label']}</b>\n\n"
        f"💳 Card: <code>{p['card_number']}</code>\n"
        f"👤 Holder: <b>{p['card_holder']}</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Base Price", callback_data="adm:set:base_price"),
            InlineKeyboardButton(text=sale_btn, callback_data="adm:toggle:sale"),
        ],
        [
            InlineKeyboardButton(text="🏷 Sale Price", callback_data="adm:set:sale_price"),
            InlineKeyboardButton(text="📝 Sale Label", callback_data="adm:set:sale_label"),
        ],
        [
            InlineKeyboardButton(text="💳 Card Number", callback_data="adm:set:card_num"),
            InlineKeyboardButton(text="👤 Card Holder", callback_data="adm:set:card_holder"),
        ],
        [InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")],
    ])
    return text, kb


@admin_router.callback_query(F.data == "adm:pricing")
async def cb_pricing(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    text, kb = await _render_pricing_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data == "adm:toggle:sale")
async def cb_toggle_sale(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    cur = await db.get_setting("discount_active", "false")
    await db.set_setting("discount_active", "false" if cur == "true" else "true")
    text, kb = await _render_pricing_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Sale status updated!")


@admin_router.callback_query(F.data.startswith("adm:set:"))
async def cb_start_setting_edit(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    field = callback.data.split(":")[2]
    mapping = {
        "base_price": (AdminStates.set_base_price, "Enter new <b>Base Pro Price</b> in UZS (numbers only, e.g. <code>25000</code>):"),
        "sale_price": (AdminStates.set_sale_price, "Enter new <b>Sale Price</b> in UZS (numbers only, e.g. <code>15000</code>):"),
        "sale_label": (AdminStates.set_sale_label, "Enter new <b>Sale Banner Label</b> (e.g. <code>Flash Sale -40%</code>):"),
        "card_num": (AdminStates.set_card_number, "Enter new <b>Payment Card Number</b> (e.g. <code>8600 1234 5678 9012</code>):"),
        "card_holder": (AdminStates.set_card_holder, "Enter <b>Card Holder Full Name</b>:"),
    }
    st, prompt = mapping[field]
    await state.set_state(st)
    await callback.message.edit_text(prompt, reply_markup=_back_kb())
    await callback.answer()


@admin_router.message(AdminStates.set_base_price)
async def msg_set_base_price(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    val = (message.text or "").replace(" ", "")
    if not val.isdigit() or int(val) < 1000:
        await message.answer("❌ Enter a valid amount in UZS (e.g. 25000).")
        return
    await db.set_setting("pro_price", val)
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_sale_price)
async def msg_set_sale_price(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    val = (message.text or "").replace(" ", "")
    if not val.isdigit() or int(val) < 1000:
        await message.answer("❌ Enter a valid sale price in UZS (e.g. 15000).")
        return
    await db.set_setting("discount_price", val)
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_sale_label)
async def msg_set_sale_label(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    await db.set_setting("discount_label", (message.text or "Special Offer").strip()[:60])
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_card_number)
async def msg_set_card_number(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    await db.set_setting("card_number", (message.text or "").strip())
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_card_holder)
async def msg_set_card_holder(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    await db.set_setting("card_holder", (message.text or "").strip().upper())
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


async def _render_promos() -> tuple[str, InlineKeyboardMarkup]:
    promos = await db.list_promos()
    lines = ["<b>🎟 Promo Codes Manager</b>\n"]
    buttons = [[InlineKeyboardButton(text="➕ Create Promo Code", callback_data="adm:promo:new")]]
    if not promos:
        lines.append("No promo codes created yet.")
    else:
        for pr in promos:
            status = "🟢" if pr["is_active"] else "🔴"
            reward = f"{pr['free_pro_days']}d Free Pro" if pr["free_pro_days"] > 0 else f"{pr['discount_percent']}% OFF"
            lines.append(f"{status} <code>{pr['code']}</code> — {reward} ({pr['used_count']}/{pr['max_uses']})")
            buttons.append([
                InlineKeyboardButton(
                    text=f"{'Disable' if pr['is_active'] else 'Enable'} {pr['code']}",
                    callback_data=f"adm:promo:toggle:{pr['code']}"
                )
            ])
    buttons.append([InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@admin_router.callback_query(F.data == "adm:promos")
async def cb_promos(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    text, kb = await _render_promos()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data == "adm:promo:new")
async def cb_promo_new(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    await state.set_state(AdminStates.create_promo)
    await callback.message.edit_text(
        "<b>➕ Create Promo Code</b>\n\n"
        "Send in one line: <code>CODE DISCOUNT_PERCENT FREE_DAYS MAX_USES</code>\n\n"
        "Examples:\n"
        "• <code>STS50 50 0 30</code> → 50% off for 30 users\n"
        "• <code>FREE7 0 7 50</code> → 7 days free Pro for 50 users",
        reply_markup=_back_kb()
    )
    await callback.answer()


@admin_router.message(AdminStates.create_promo)
async def msg_create_promo(message: Message, state: FSMContext):
    if not await _ensure_admin(message):
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 4 or not all(p.isdigit() for p in parts[1:]):
        await message.answer("❌ Format error. Example: <code>STS50 50 0 30</code>")
        return
    code = parts[0].upper()
    disc, days, max_uses = int(parts[1]), int(parts[2]), int(parts[3])
    if disc > 95 or max_uses < 1:
        await message.answer("❌ Discount must be 0–95 and max_uses >= 1.")
        return
    await db.create_promo(code, disc, days, max_uses)
    await state.clear()
    text, kb = await _render_promos()
    await message.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("adm:promo:toggle:"))
async def cb_promo_toggle(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    code = callback.data.split(":")[3]
    await db.toggle_promo(code)
    text, kb = await _render_promos()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Promo updated!")


@admin_router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast_menu(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 All Users", callback_data="adm:bc:all")],
        [
            InlineKeyboardButton(text="🆓 Free Users Only", callback_data="adm:bc:free"),
            InlineKeyboardButton(text="💎 Pro Users Only", callback_data="adm:bc:pro"),
        ],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")],
    ])
    await callback.message.edit_text(
        "<b>📢 Smart Broadcast</b>\n\nChoose target audience:",
        reply_markup=kb
    )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:bc:"))
async def cb_broadcast_segment(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    seg = callback.data.split(":")[2]
    users = await db.get_broadcast_users(seg)
    await state.update_data(bc_segment=seg)
    await state.set_state(AdminStates.broadcast_content)
    await callback.message.edit_text(
        f"<b>📢 Segment: {seg.upper()}</b> ({len(users)} users)\n\n"
        "Send the message (text, photo, or video) you want to broadcast:",
        reply_markup=_back_kb()
    )
    await callback.answer()


@admin_router.message(AdminStates.broadcast_content)
async def msg_broadcast_send(message: Message, state: FSMContext, bot: Bot):
    if not await _ensure_admin(message):
        return
    data = await state.get_data()
    seg = data.get("bc_segment", "all")
    user_ids = await db.get_broadcast_users(seg)
    await state.clear()

    progress = await message.answer(f"🚀 Sending broadcast to <b>{len(user_ids)}</b> users...")
    sent = 0
    failed = 0
    for uid in user_ids:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)

    await progress.edit_text(
        f"✅ <b>Broadcast Complete</b>\n\n"
        f"Segment: <b>{seg.upper()}</b>\n"
        f"Delivered: <b>{sent}</b>\n"
        f"Blocked/Failed: <b>{failed}</b>",
        reply_markup=_back_kb()
    )


@admin_router.callback_query(F.data == "adm:import")
async def cb_import_menu(callback: CallbackQuery):
    if not await _ensure_admin(callback):
        return
    counts = await db.get_content_counts()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Append Mocks JSON (+10)", callback_data="adm:imp:mocks")],
        [InlineKeyboardButton(text="📖 Append Vocabulary JSON", callback_data="adm:imp:vocab")],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")],
    ])
    await callback.message.edit_text(
        "<b>📦 Database Content Updater</b>\n\n"
        f"Current DB: <b>{counts['mocks']}</b> Mocks | <b>{counts['vocab']}</b> Words\n\n"
        "Uploading a new JSON file <b>only adds new items</b> — existing users, mocks, and vocabulary are never overwritten.",
        reply_markup=kb
    )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:imp:"))
async def cb_import_select(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin(callback):
        return
    target = callback.data.split(":")[2]
    await state.update_data(import_target=target)
    await state.set_state(AdminStates.import_json)
    await callback.message.edit_text(
        f"📤 Send the <b>.json</b> file for <b>{target.upper()}</b> now:",
        reply_markup=_back_kb()
    )
    await callback.answer()


@admin_router.message(AdminStates.import_json, F.document)
async def msg_import_json(message: Message, state: FSMContext, bot: Bot):
    if not await _ensure_admin(message):
        return
    doc = message.document
    if not doc.file_name or not doc.file_name.endswith(".json"):
        await message.answer("❌ Please upload a valid <code>.json</code> file.")
        return

    data = await state.get_data()
    target = data.get("import_target")
    buf = io.BytesIO()
    await bot.download(doc, destination=buf)
    try:
        payload = json.loads(buf.getvalue().decode("utf-8"))
        if not isinstance(payload, list):
            raise ValueError("Root JSON must be a list of objects.")
    except Exception as exc:
        await message.answer(f"❌ JSON parse error: <code>{exc}</code>")
        return

    if target == "mocks":
        count = await db.import_mocks_batch(payload)
    else:
        count = await db.import_vocab_batch(payload)

    await state.clear()
    counts = await db.get_content_counts()
    await message.answer(
        f"✅ <b>Import Complete!</b>\n\n"
        f"Processed: <b>{count}</b> items into <b>{target.upper()}</b>\n"
        f"New Totals: <b>{counts['mocks']}</b> Mocks | <b>{counts['vocab']}</b> Words",
        reply_markup=_back_kb()
    )
