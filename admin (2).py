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
VERIFIED_ADMIN_SESSIONS: set[int] = set()


class AdminStates(StatesGroup):
    enter_password = State()
    change_password = State()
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


async def _ensure_admin_verified(event: Message | CallbackQuery) -> bool:
    user = event.from_user
    if not user:
        return False
    if user.id in VERIFIED_ADMIN_SESSIONS:
        return True
    if isinstance(event, CallbackQuery):
        await event.answer("Please log in via /admin with your password first.", show_alert=True)
    return False


def _admin_home_kb(pending_count: int) -> InlineKeyboardMarkup:
    badge = f" ({pending_count})" if pending_count > 0 else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Dashboard & Stats", callback_data="adm:stats"), InlineKeyboardButton(text=f"💳 Receipts{badge}", callback_data="adm:pending")],
        [InlineKeyboardButton(text="👤 Manage User / Pro", callback_data="adm:find_user"), InlineKeyboardButton(text="💎 Pro Users & Revoke", callback_data="adm:pro_list")],
        [InlineKeyboardButton(text="💰 Price & Sales", callback_data="adm:pricing"), InlineKeyboardButton(text="🎟 Promo Codes", callback_data="adm:promos")],
        [InlineKeyboardButton(text="📢 Broadcast", callback_data="adm:broadcast"), InlineKeyboardButton(text="📦 Update Content (JSON)", callback_data="adm:import")],
        [InlineKeyboardButton(text="🔑 Change Password", callback_data="adm:chg_pass"), InlineKeyboardButton(text="🔒 Lock Session", callback_data="adm:lock")],
    ])


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")]])


async def _send_admin_home(target: Message | CallbackQuery):
    stats = await db.get_stats()
    text = (
        "<b>🛠 SPEAK TO SCORE — Admin Control Center</b>\n\n"
        f"👥 Users: <b>{stats['total']}</b> (Pro: <b>{stats['pro']}</b> | Free: <b>{stats['free']}</b>)\n"
        f"💳 Pending Receipts: <b>{stats['pending']}</b>\n"
        f"💰 This Month Revenue: <b>{_fmt_uzs(stats['revenue_month'])}</b>\n"
        f"📦 DB: <b>{stats['mocks_db']}</b> Mocks | <b>{stats['vocab_db']}</b> Words | <b>{stats['lessons_db']}</b> Lessons"
    )
    kb = _admin_home_kb(stats["pending"])
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb)
    else:
        await target.answer(text, reply_markup=kb)


@admin_router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    username = message.from_user.username

    if uid in VERIFIED_ADMIN_SESSIONS:
        await _send_admin_home(message)
        return

    if await db.is_admin_account(uid, username):
        await state.set_state(AdminStates.enter_password)
        await message.answer("🔐 <b>Admin Verification Required</b>\n\nEnter your <b>Admin Password</b> to unlock the Control Center:")
    else:
        await message.answer("🚫 Access denied. This command is restricted to administrators.")


@admin_router.message(AdminStates.enter_password)
async def msg_admin_password(message: Message, state: FSMContext):
    candidate = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass

    if await db.verify_admin_password(candidate):
        VERIFIED_ADMIN_SESSIONS.add(message.from_user.id)
        await db.ensure_primary_admin(message.from_user.id)
        await state.clear()
        await _send_admin_home(message)
    else:
        await message.answer("❌ Incorrect password. Send /admin to try again.")
        await state.clear()


@admin_router.callback_query(F.data == "adm:lock")
async def cb_admin_lock(callback: CallbackQuery, state: FSMContext):
    VERIFIED_ADMIN_SESSIONS.discard(callback.from_user.id)
    await state.clear()
    await callback.message.edit_text("🔒 <b>Admin session locked.</b> Send /admin and enter your password to reopen.")
    await callback.answer("Locked!")


@admin_router.callback_query(F.data == "adm:chg_pass")
async def cb_admin_change_pass(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    await state.set_state(AdminStates.change_password)
    await callback.message.edit_text(
        "🔑 <b>Change Admin Password</b>\n\nSend your new Admin Password (4–40 characters).\n"
        "This password protects both Bot <code>/admin</code> and the Mini App Admin Panel:",
        reply_markup=_back_kb()
    )
    await callback.answer()


@admin_router.message(AdminStates.change_password)
async def msg_admin_change_pass(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
        return
    new_pass = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass
    if len(new_pass) < 4 or len(new_pass) > 40:
        await message.answer("❌ Password must be 4–40 characters.")
        return
    await db.set_setting("admin_password", new_pass)
    await state.clear()
    await message.answer("✅ <b>Admin Password updated!</b> (Your message was deleted for security.)", reply_markup=_back_kb())


@admin_router.callback_query(F.data == "adm:home")
async def cb_admin_home(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    await state.clear()
    await _send_admin_home(callback)
    await callback.answer()


@admin_router.callback_query(F.data == "adm:stats")
async def cb_stats(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    st = await db.get_stats()
    pricing = await db.get_effective_price()
    sale_status = f"ON ({_fmt_uzs(pricing['discount_price'])})" if pricing["discount_active"] else "OFF"
    text = (
        "<b>📊 SPEAK TO SCORE — Live Analytics</b>\n\n"
        f"👥 Total Users: <b>{st['total']}</b> (+{st['today']} today)\n"
        f"💎 Active Pro: <b>{st['pro']}</b> | 🆓 Free: <b>{st['free']}</b>\n\n"
        f"💰 Monthly Revenue: <b>{_fmt_uzs(st['revenue_month'])}</b>\n"
        f"🏦 Lifetime Revenue: <b>{_fmt_uzs(st['revenue_total'])}</b>\n"
        f"🏷 Base Price: <b>{_fmt_uzs(pricing['base_price'])}</b> | Sale: <b>{sale_status}</b>\n"
        f"⏳ Pending Receipts: <b>{st['pending']}</b>\n\n"
        f"📝 Mocks Taken: <b>{st['mocks_taken']}</b> (Anti-cheat 0-scores: <b>{st['cheated']}</b>)\n"
        f"📦 DB Content: <b>{st['mocks_db']}</b> Mocks | <b>{st['vocab_db']}</b> Vocab | <b>{st['lessons_db']}</b> Lessons"
    )
    await callback.message.edit_text(text, reply_markup=_back_kb())
    await callback.answer()


# -------------------- PRO USERS LIST & ONE-TAP REVOKE --------------------

async def _render_pro_users_panel() -> tuple[str, InlineKeyboardMarkup]:
    data = await db.list_pro_users(limit=20)
    active = data["active"]
    pending = data["pending_grants"]

    lines = ["<b>💎 Active Pro Users & Instant Revoke</b>\n"]
    buttons = []

    if not active and not pending:
        lines.append("No active Pro users or pending grants right now.")
    else:
        for u in active:
            uname = f"@{u['username']}" if u["username"] else f"ID {u['user_id']}"
            lines.append(f"• <b>{u['full_name']}</b> ({uname}) — <code>{u['pro_until']}</code>")
            buttons.append([
                InlineKeyboardButton(text=f"❌ Revoke {uname[:18]}", callback_data=f"adm:rev_q:{u['user_id']}")
            ])
        if pending:
            lines.append("\n<b>⏳ Pending Pre-Grants (auto-activate on open):</b>")
            for g in pending:
                lines.append(f"• <code>{g['grant_key']}</code> — {g['pro_until']}")
                buttons.append([
                    InlineKeyboardButton(text=f"❌ Remove {g['grant_key'][:18]}", callback_data=f"adm:rev_q:{g['grant_key']}")
                ])

    buttons.append([InlineKeyboardButton(text="➕ Grant / Manage Any User", callback_data="adm:find_user")])
    buttons.append([InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@admin_router.callback_query(F.data == "adm:pro_list")
async def cb_pro_list(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    text, kb = await _render_pro_users_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:rev_q:"))
async def cb_quick_revoke(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin_verified(callback):
        return
    query_key = callback.data.split(":", 2)[2]
    ok, target_uid, msg, notice = await db.grant_or_revoke_by_query(query_key, "off", granted_by=callback.from_user.id)
    if ok and target_uid and notice:
        try:
            await bot.send_message(target_uid, notice)
        except Exception:
            pass
    text, kb = await _render_pro_users_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Pro revoked!" if ok else "Not found")


# -------------------- MANAGE ANY USER (EVEN BEFORE /start!) --------------------

@admin_router.callback_query(F.data == "adm:find_user")
async def cb_find_user(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    await state.set_state(AdminStates.find_user)
    await callback.message.edit_text(
        "<b>👤 Manage User / Pro Access</b>\n\n"
        "Send ANY user's <b>Telegram ID</b>, <b>@username</b>, or <b>phone number</b>.\n"
        "<i>Even if they haven't pressed /start yet, you can pre-grant or revoke Pro by Telegram ID or @username!</i>",
        reply_markup=_back_kb()
    )
    await callback.answer()


def _user_manage_card(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    uid = user["user_id"]
    pro_str = "❌ Free"
    if user["is_pro"]:
        pro_str = f"💎 Pro until {user['pro_until'].strftime('%Y-%m-%d')}" if user["pro_until"] else "💎 Pro (Lifetime)"
    ban_str = "🚫 BANNED" if user["is_banned"] else "✅ Active"
    text = (
        f"<b>👤 User Profile</b>\n\n"
        f"Name: <b>{user['full_name']}</b>\n"
        f"ID: <code>{uid}</code> | @{user['username'] or 'none'}\n"
        f"Phone: <code>{user['phone']}</code>\n"
        f"Level: <b>{user['current_level']}</b> → Target <b>{user['target_band']}</b>\n"
        f"Status: <b>{pro_str}</b> | Account: <b>{ban_str}</b>\n"
        f"Grammar: <b>{user['grammar_level'] or 'Not taken'}</b>"
    )
    ban_btn_text = "✅ Unban User" if user["is_banned"] else "🚫 Ban User"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 +30 Days Pro", callback_data=f"adm:pro:{uid}:30"), InlineKeyboardButton(text="💎 +90 Days Pro", callback_data=f"adm:pro:{uid}:90")],
        [InlineKeyboardButton(text="♾ Lifetime Pro", callback_data=f"adm:pro:{uid}:life"), InlineKeyboardButton(text="❌ Revoke Pro", callback_data=f"adm:pro:{uid}:off")],
        [InlineKeyboardButton(text=ban_btn_text, callback_data=f"adm:ban:{uid}")],
        [InlineKeyboardButton(text="🔍 Search Another", callback_data="adm:find_user"), InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:home")],
    ])
    return text, kb


@admin_router.message(AdminStates.find_user)
async def msg_find_user(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
        return
    q = (message.text or "").strip()
    user = await db.find_user(q)
    await state.clear()

    if user:
        text, kb = _user_manage_card(user)
        await message.answer(text, reply_markup=kb)
        return

    # Not yet in DB — offer direct Pre-Grant / Revoke by ID or @username!
    clean = q.lstrip("@")
    if clean.isdigit() or (len(clean) >= 3 and " " not in clean and all(c.isalnum() or c == "_" for c in clean)):
        gkey = clean if clean.isdigit() else f"@{clean.lower()}"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💎 Pre-Grant 30d Pro", callback_data=f"adm:pre:{gkey}:30"), InlineKeyboardButton(text="♾ Pre-Grant Lifetime", callback_data=f"adm:pre:{gkey}:life")],
            [InlineKeyboardButton(text="❌ Remove Pre-Grant", callback_data=f"adm:pre:{gkey}:off")],
            [InlineKeyboardButton(text="⬅️ Admin Menu", callback_data="adm:home")],
        ])
        await message.answer(
            f"ℹ️ <code>{gkey}</code> has not opened the bot yet.\n\n"
            "You can still <b>pre-grant Pro now</b> — it will activate automatically the instant they open SPEAK TO SCORE!",
            reply_markup=kb
        )
    else:
        await message.answer("❌ User not found. Enter a valid numeric Telegram ID or @username.", reply_markup=_back_kb())


@admin_router.callback_query(F.data.startswith("adm:pre:"))
async def cb_pre_grant(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    _, _, gkey, mode = callback.data.split(":", 3)
    ok, _, msg, _ = await db.grant_or_revoke_by_query(gkey, mode, granted_by=callback.from_user.id)
    await callback.message.edit_text(msg, reply_markup=_back_kb())
    await callback.answer("Saved!" if ok else "Error")


@admin_router.callback_query(F.data.startswith("adm:pro:"))
async def cb_toggle_pro(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin_verified(callback):
        return
    _, _, uid_str, mode = callback.data.split(":")
    ok, uid, msg, notice = await db.grant_or_revoke_by_query(uid_str, mode, granted_by=callback.from_user.id)

    if ok and uid and notice:
        try:
            await bot.send_message(uid, notice)
        except Exception:
            pass

    if uid:
        user = await db.get_user(uid)
        if user:
            text, kb = _user_manage_card(user)
            await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Updated!")


@admin_router.callback_query(F.data.startswith("adm:ban:"))
async def cb_toggle_ban(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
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
    await callback.answer("Updated!")


@admin_router.callback_query(F.data == "adm:pending")
async def cb_pending_payments(callback: CallbackQuery, bot: Bot):
    if not await _ensure_admin_verified(callback):
        return
    items = await db.get_pending_payments(limit=5)
    if not items:
        await callback.message.edit_text("✅ No pending payment receipts right now.", reply_markup=_back_kb())
        await callback.answer()
        return

    await callback.answer(f"Loading {len(items)} receipt(s)...")
    for p in items:
        caption = (
            f"<b>💳 Receipt #{p['id']}</b>\n"
            f"User: <b>{p['full_name']}</b> (@{p['username'] or 'none'})\n"
            f"ID: <code>{p['user_id']}</code> | Phone: <code>{p['phone']}</code>\n"
            f"Amount: <b>{_fmt_uzs(p['amount'])}</b>"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Approve (30d)", callback_data=f"adm:pay:ok30:{p['id']}"), InlineKeyboardButton(text="✅ Approve (90d)", callback_data=f"adm:pay:ok90:{p['id']}")],
            [InlineKeyboardButton(text="❌ Reject", callback_data=f"adm:pay:no:{p['id']}")]
        ])
        if p["file_type"] == "document":
            await bot.send_document(callback.from_user.id, p["file_id"], caption=caption, reply_markup=kb)
        else:
            await bot.send_photo(callback.from_user.id, p["file_id"], caption=caption, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("adm:pay:"))
async def cb_review_payment(callback: CallbackQuery, bot: Bot):
    if not await db.is_admin_account(callback.from_user.id, callback.from_user.username):
        await callback.answer("Access denied.", show_alert=True)
        return
    _, _, action, pid_str = callback.data.split(":")
    pid = int(pid_str)

    if action in ("ok30", "ok90"):
        days = 30 if action == "ok30" else 90
        payment = await db.update_payment_status(pid, "approved", callback.from_user.id)
        if not payment:
            await callback.answer("Already processed.", show_alert=True)
            return
        until = await db.set_pro_status(payment["user_id"], True, days=days, granted_by=callback.from_user.id)
        try:
            await bot.send_message(
                payment["user_id"],
                f"🎉 <b>Payment Approved!</b>\nYour <b>SPEAK TO SCORE Pro ({days} days)</b> is active until <b>{until.strftime('%Y-%m-%d')}</b>!"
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
                "❌ <b>Payment Verification Failed.</b> Please re-check your receipt and contact support."
            )
        except Exception:
            pass
        status_note = "\n\n❌ <b>REJECTED</b>"

    try:
        await callback.message.edit_caption(caption=(callback.message.caption or "") + status_note, reply_markup=None)
    except Exception:
        pass
    await callback.answer("Done!")


async def _render_pricing_panel() -> tuple[str, InlineKeyboardMarkup]:
    p = await db.get_effective_price()
    sale_btn = "🔴 Turn Sale OFF" if p["discount_active"] else "🟢 Turn Sale ON"
    text = (
        "<b>💰 Pricing, Sales & Payment Card</b>\n\n"
        f"Base Price: <b>{_fmt_uzs(p['base_price'])}</b>\n"
        f"Global Sale: <b>{'YES 🔥' if p['discount_active'] else 'NO'}</b> ({_fmt_uzs(p['discount_price'])})\n"
        f"Banner: <b>{p['discount_label']}</b>\n\n"
        f"💳 Card: <code>{p['card_number']}</code>\n"
        f"👤 Holder: <b>{p['card_holder']}</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Base Price", callback_data="adm:set:base_price"), InlineKeyboardButton(text=sale_btn, callback_data="adm:toggle:sale")],
        [InlineKeyboardButton(text="🏷 Sale Price", callback_data="adm:set:sale_price"), InlineKeyboardButton(text="📝 Sale Label", callback_data="adm:set:sale_label")],
        [InlineKeyboardButton(text="💳 Card Number", callback_data="adm:set:card_num"), InlineKeyboardButton(text="👤 Card Holder", callback_data="adm:set:card_holder")],
        [InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")],
    ])
    return text, kb


@admin_router.callback_query(F.data == "adm:pricing")
async def cb_pricing(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    text, kb = await _render_pricing_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data == "adm:toggle:sale")
async def cb_toggle_sale(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    cur = await db.get_setting("discount_active", "false")
    await db.set_setting("discount_active", "false" if cur == "true" else "true")
    text, kb = await _render_pricing_panel()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Updated!")


@admin_router.callback_query(F.data.startswith("adm:set:"))
async def cb_start_setting_edit(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    field = callback.data.split(":")[2]
    mapping = {
        "base_price": (AdminStates.set_base_price, "Enter new <b>Base Pro Price</b> in UZS (e.g. <code>25000</code>):"),
        "sale_price": (AdminStates.set_sale_price, "Enter new <b>Sale Price</b> in UZS (e.g. <code>15000</code>):"),
        "sale_label": (AdminStates.set_sale_label, "Enter new <b>Sale Banner Label</b>:"),
        "card_num": (AdminStates.set_card_number, "Enter new <b>Payment Card Number</b>:"),
        "card_holder": (AdminStates.set_card_holder, "Enter <b>Card Holder Full Name</b>:"),
    }
    st, prompt = mapping[field]
    await state.set_state(st)
    await callback.message.edit_text(prompt, reply_markup=_back_kb())
    await callback.answer()


@admin_router.message(AdminStates.set_base_price)
async def msg_set_base_price(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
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
    if not await _ensure_admin_verified(message):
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
    if not await _ensure_admin_verified(message):
        return
    await db.set_setting("discount_label", (message.text or "Special Offer").strip()[:60])
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_card_number)
async def msg_set_card_number(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
        return
    await db.set_setting("card_number", (message.text or "").strip())
    await state.clear()
    text, kb = await _render_pricing_panel()
    await message.answer(text, reply_markup=kb)


@admin_router.message(AdminStates.set_card_holder)
async def msg_set_card_holder(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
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
            buttons.append([InlineKeyboardButton(text=f"{'Disable' if pr['is_active'] else 'Enable'} {pr['code']}", callback_data=f"adm:promo:toggle:{pr['code']}")])
    buttons.append([InlineKeyboardButton(text="⬅️ Back to Admin Panel", callback_data="adm:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@admin_router.callback_query(F.data == "adm:promos")
async def cb_promos(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    text, kb = await _render_promos()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data == "adm:promo:new")
async def cb_promo_new(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    await state.set_state(AdminStates.create_promo)
    await callback.message.edit_text(
        "<b>➕ Create Promo Code</b>\n\nSend: <code>CODE DISCOUNT_PERCENT FREE_DAYS MAX_USES</code>\n"
        "Examples: <code>STS50 50 0 30</code> or <code>FREE7 0 7 50</code>",
        reply_markup=_back_kb()
    )
    await callback.answer()


@admin_router.message(AdminStates.create_promo)
async def msg_create_promo(message: Message, state: FSMContext):
    if not await _ensure_admin_verified(message):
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
    if not await _ensure_admin_verified(callback):
        return
    await db.toggle_promo(callback.data.split(":")[3])
    text, kb = await _render_promos()
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Updated!")


@admin_router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast_menu(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 All Users", callback_data="adm:bc:all")],
        [InlineKeyboardButton(text="🆓 Free Only", callback_data="adm:bc:free"), InlineKeyboardButton(text="💎 Pro Only", callback_data="adm:bc:pro")],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")],
    ])
    await callback.message.edit_text("<b>📢 Smart Broadcast</b>\n\nChoose target audience:", reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:bc:"))
async def cb_broadcast_segment(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    seg = callback.data.split(":")[2]
    users = await db.get_broadcast_users(seg)
    await state.update_data(bc_segment=seg)
    await state.set_state(AdminStates.broadcast_content)
    await callback.message.edit_text(f"<b>📢 Segment: {seg.upper()}</b> ({len(users)} users)\n\nSend message to broadcast:", reply_markup=_back_kb())
    await callback.answer()


@admin_router.message(AdminStates.broadcast_content)
async def msg_broadcast_send(message: Message, state: FSMContext, bot: Bot):
    if not await _ensure_admin_verified(message):
        return
    data = await state.get_data()
    seg = data.get("bc_segment", "all")
    user_ids = await db.get_broadcast_users(seg)
    await state.clear()
    progress = await message.answer(f"🚀 Broadcasting to <b>{len(user_ids)}</b> users...")
    sent = failed = 0
    for uid in user_ids:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await progress.edit_text(f"✅ <b>Broadcast Complete</b>\nDelivered: <b>{sent}</b> | Failed: <b>{failed}</b>", reply_markup=_back_kb())


@admin_router.callback_query(F.data == "adm:import")
async def cb_import_menu(callback: CallbackQuery):
    if not await _ensure_admin_verified(callback):
        return
    counts = await db.get_content_counts()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Append Mocks JSON (+10)", callback_data="adm:imp:mocks")],
        [InlineKeyboardButton(text="📖 Append Vocabulary JSON", callback_data="adm:imp:vocab")],
        [InlineKeyboardButton(text="⬅️ Back", callback_data="adm:home")],
    ])
    await callback.message.edit_text(
        "<b>📦 Database Content Updater</b>\n\n"
        f"Current DB: <b>{counts['mocks']}</b> Mocks | <b>{counts['vocab']}</b> Words\n"
        "Uploading a JSON file <b>only appends new items</b> — existing users, mocks, and vocabulary are never overwritten.",
        reply_markup=kb
    )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("adm:imp:"))
async def cb_import_select(callback: CallbackQuery, state: FSMContext):
    if not await _ensure_admin_verified(callback):
        return
    target = callback.data.split(":")[2]
    await state.update_data(import_target=target)
    await state.set_state(AdminStates.import_json)
    await callback.message.edit_text(f"📤 Upload the <b>.json</b> file for <b>{target.upper()}</b> now:", reply_markup=_back_kb())
    await callback.answer()


@admin_router.message(AdminStates.import_json, F.document)
async def msg_import_json(message: Message, state: FSMContext, bot: Bot):
    if not await _ensure_admin_verified(message):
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
    count = await (db.import_mocks_batch(payload) if target == "mocks" else db.import_vocab_batch(payload))
    await state.clear()
    counts = await db.get_content_counts()
    await message.answer(
        f"✅ <b>Import Complete!</b>\nProcessed: <b>{count}</b> items into <b>{target.upper()}</b>\n"
        f"Totals: <b>{counts['mocks']}</b> Mocks | <b>{counts['vocab']}</b> Words",
        reply_markup=_back_kb()
    )
