"""User-facing handlers: dashboard, Force Join gate, edit-in-place cached banners, UPI-only deposits, Refer & Earn, Redeem Codes, S1 OTP, and S2 inventory."""

from __future__ import annotations

import asyncio
import html
import math
import time
from typing import Any
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot_api_extensions import (
    MediaCacheManager,
    icon_button,
    premium_loader,
    react_message,
    safe_edit_message,
)
from config import Settings, flag_emoji, format_tos, tg_emoji
from database import Database
from keyboards import (
    back_main_kb,
    build_country_grid_kb,
    deposit_menu_kb,
    force_join_kb,
    main_menu_kb,
    order_action_kb,
    profile_kb,
    s2_filters_kb,
    store_servers_kb,
    tos_kb,
)
from providers import TigerSMSClient


class UserStates(StatesGroup):
    deposit_amount = State()
    deposit_screenshot = State()
    search_s1_country = State()
    search_s2_query = State()
    redeem_code = State()


def _safe_int(raw: str | None) -> int | None:
    try:
        return int((raw or "").strip())
    except (ValueError, TypeError):
        return None


_buying_lock_users: set[int] = set()
_redeem_fails: dict[int, list[float]] = {}
_cached_bot_username: str = ""


def _status_emoji(status: str) -> str:
    return {
        "COMPLETED": tg_emoji("check"),
        "PENDING": tg_emoji("bolt"),
        "CANCELLED": tg_emoji("cross"),
        "EXPIRED": tg_emoji("warn"),
    }.get(status, tg_emoji("stats"))


def _full_name(user: Any) -> str:
    parts = [getattr(user, "first_name", "") or "", getattr(user, "last_name", "") or ""]
    return " ".join(p for p in parts if p).strip() or f"User {user.id}"


async def get_force_join_config(db: Database) -> tuple[bool, list[str], list[str]]:
    enabled = (await db.get_setting("fj_enabled", "0")) == "1"
    raw_ch = await db.get_setting("fj_channels", "")
    raw_lk = await db.get_setting("fj_links", "")
    chats = [c.strip() for c in raw_ch.split(",") if c.strip()]
    links = [l.strip() for l in raw_lk.split(",") if l.strip()]
    return enabled and bool(chats), chats, links


async def check_force_join(bot: Bot, db: Database, user_id: int) -> tuple[bool, list[str]]:
    if await db.is_admin(user_id):
        return True, []
    active, chats, links = await get_force_join_config(db)
    if not active:
        return True, []
    missing_links: list[str] = []
    for idx, chat in enumerate(chats):
        link = links[idx] if idx < len(links) else (
            f"https://t.me/{chat.lstrip('@')}" if chat.startswith("@") else "https://t.me/"
        )
        try:
            member = await bot.get_chat_member(chat_id=chat, user_id=user_id)
            if member.status not in ("member", "administrator", "creator"):
                missing_links.append(link)
        except Exception:
            missing_links.append(link)
    return len(missing_links) == 0, missing_links


async def store_closed(db: Database, user_id: int) -> bool:
    return (await db.get_setting("maintenance", "0")) == "1" and not (await db.is_admin(user_id))


async def guard_access(
    bot: Bot, db: Database, user_id: int, reply_target: Message | CallbackQuery
) -> bool:
    row = await db.get_user(user_id)
    if row and row["banned"]:
        txt = f"{tg_emoji('ban')} You are banned from using this store."
        if isinstance(reply_target, CallbackQuery):
            await reply_target.answer("You are banned.", show_alert=True)
        else:
            await reply_target.answer(txt)
        return False

    if await store_closed(db, user_id):
        txt = f"{tg_emoji('warn')} <b>Store Under Maintenance</b>\nWe will be back shortly."
        if isinstance(reply_target, CallbackQuery):
            await reply_target.answer("Store under maintenance.", show_alert=True)
        else:
            await reply_target.answer(txt)
        return False

    ok, missing_links = await check_force_join(bot, db, user_id)
    if not ok:
        raw_titles = await db.get_setting("fj_titles", "")
        titles = [t.strip() for t in raw_titles.split(",") if t.strip()]
        txt = (
            f"{tg_emoji('warn')} <b>Action Required</b>\n\n"
            "You must join all our channels to use this bot!"
        )
        kb = force_join_kb(missing_links, titles=titles if len(titles) == len(missing_links) else None)
        if isinstance(reply_target, CallbackQuery):
            await reply_target.answer("Please join all required channels first.", show_alert=True)
            if reply_target.message:
                await safe_edit_message(bot, reply_target.message, txt, reply_markup=kb)
        else:
            await reply_target.answer(txt, reply_markup=kb)
        return False
    return True


async def notify_admins(bot: Bot, db: Database, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    for aid in await db.admin_ids():
        try:
            await bot.send_message(aid, text, reply_markup=reply_markup)
        except Exception:
            pass


async def notify_admins_media(
    bot: Bot,
    db: Database,
    file_id: str,
    kind: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Deliver payment screenshot (photo or image document) to every admin, falling back to text."""
    for aid in await db.admin_ids():
        sent = False
        if file_id:
            try:
                if kind == "document":
                    await bot.send_document(aid, file_id, caption=caption, reply_markup=reply_markup)
                else:
                    await bot.send_photo(aid, file_id, caption=caption, reply_markup=reply_markup)
                sent = True
            except Exception:
                sent = False
        if not sent:
            try:
                await bot.send_message(aid, caption, reply_markup=reply_markup)
            except Exception:
                pass


async def deliver_otp_order(
    bot: Bot, db: Database, sms: TigerSMSClient, order: dict[str, Any], code: str
) -> bool:
    ok = await db.settle_complete(int(order["order_id"]), code)
    if not ok:
        return False
    await sms.confirm_complete(str(order["activation_id"]))
    try:
        await bot.send_message(
            int(order["user_id"]),
            f"{tg_emoji('check')} <b>OTP RECEIVED!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('phone')} Number: <code>+{html.escape(str(order['phone']))}</code>\n"
            f"{tg_emoji('bolt')} OTP Code: <code>{html.escape(code)}</code>",
            reply_markup=back_main_kb("Main Menu"),
        )
    except Exception:
        pass
    await post_proof(bot, db, sms, order)
    return True


async def post_proof(bot: Bot, db: Database, sms: TigerSMSClient, order: dict[str, Any]) -> None:
    ch = (await db.get_setting("proof_channel", "")).strip()
    if not ch:
        return
    svc = await db.get_service(str(order["service"])) or {"name": str(order["service"]).upper()}
    where = sms.country_label(str(order["country"]))
    masked_uid = str(order["user_id"])[-3:]
    try:
        await bot.send_message(
            ch,
            f"{tg_emoji('check')} <b>Order Completed</b>\n"
            f"{tg_emoji('phone')} {html.escape(svc['name'])} · {html.escape(where)}\n"
            f"{tg_emoji('user')} Buyer: <code>***{masked_uid}</code>\n"
            f"{tg_emoji('money')} Amount: <b>₹{float(order['cost']):.2f}</b>",
        )
    except Exception:
        pass
async def post_account_proof(
    bot: Bot, db: Database, user_id: int, label: str, amount: float, server_tag: str = "S2"
) -> None:
    ch = (await db.get_setting("proof_channel", "")).strip()
    if not ch:
        return
    masked_uid = str(user_id)[-3:]
    try:
        await bot.send_message(
            ch,
            f"{tg_emoji('check')} <b>Order Completed [{html.escape(server_tag)}]</b>\n"
            f"{tg_emoji('bag')} {html.escape(label[:60])}\n"
            f"{tg_emoji('user')} Buyer: <code>***{masked_uid}</code>\n"
            f"{tg_emoji('money')} Amount: <b>₹{float(amount):.2f}</b>",
        )
    except Exception:
        pass

async def cancel_and_refund_order(
    bot: Bot,
    db: Database,
    sms: TigerSMSClient,
    order_id: int,
    final_status: str,
    ttype: str,
    note: str,
    force: bool = False,
) -> tuple[str, Any]:
    fresh = await db.get_order(order_id)
    if not fresh or fresh["status"] != "PENDING" or fresh["server"] != "s1":
        return "ALREADY", None
    act_id = str(fresh["activation_id"])
    state, code = await sms.get_status(act_id)
    if state == "OK" and code:
        await deliver_otp_order(bot, db, sms, fresh, code)
        return "OTP", code

    refundable = state == "CANCEL"
    detail = ""
    if not refundable:
        res, detail = await sms.cancel_activation(act_id)
        if res in ("OK", "GONE"):
            refundable = True
        elif res == "EARLY":
            return "EARLY", detail
        elif res == "BADSTATUS":
            state, code = await sms.get_status(act_id)
            if state == "OK" and code:
                await deliver_otp_order(bot, db, sms, fresh, code)
                return "OTP", code
            refundable = state == "CANCEL"

    if not refundable and not force:
        return "ERROR", detail

    refunded = await db.settle_refund(order_id, final_status, ttype, note)
    if not refunded:
        return "ALREADY", None
    if not refundable:
        await notify_admins(
            bot,
            db,
            f"{tg_emoji('warn')} <b>Provider cancel unconfirmed</b>\n"
            f"Order #{order_id} · +{refunded['phone']} · ₹{refunded['cost']:.2f}\n"
            f"User refunded anyway. Provider reply: <code>{html.escape(detail[:120])}</code>",
        )
    return "REFUNDED", refunded


async def render_dashboard(
    bot: Bot,
    db: Database,
    media: MediaCacheManager,
    settings: Settings,
    chat_id: int,
    user: Any,
    edit_target: Message | None = None,
) -> None:
    urow, _ = await db.ensure_user(user.id, _full_name(user), user.username)
    bal = float(urow["balance"])
    rate = await db.get_usd_to_inr()
    usd = bal / rate if rate > 0 else 0.0
    is_adm = await db.is_admin(user.id)

    text = (
        f"{tg_emoji('diamond')} <b>{html.escape(settings.bot_name)} Marketplace</b>\n"
        f"{tg_emoji('wave')} Welcome back, <b>{html.escape(_full_name(user))}</b>!\n\n"
        f"<blockquote>"
        f"{tg_emoji('money')} <b>Wallet Balance:</b> <code>₹{bal:.2f}</code> <i>(${usd:.2f})</i>\n"
        f"{tg_emoji('uid')} <b>Account UID:</b> <code>{user.id}</code>\n"
        f"{tg_emoji('bolt')} <b>Membership:</b> <code>Verified VIP</code>"
        f"</blockquote>\n\n"
        f"<i>{html.escape(settings.bot_tagline)}</i>"
    )
    kb = main_menu_kb(settings, is_admin=is_adm)
    banner_url = (await db.get_setting("store_banner_url", settings.store_banner_url)).strip()
    await safe_edit_message(
        bot,
        edit_target,
        text,
        reply_markup=kb,
        chat_id=chat_id,
        media_cache=media,
        media_key="store_banner",
        media_url=banner_url,
    )


def build_user_router(
    db: Database,
    sms: TigerSMSClient,
    media: MediaCacheManager,
    settings: Settings,
) -> Router:
    router = Router(name="user_store_router")

    async def _store_banner() -> str:
        return (await db.get_setting("store_banner_url", settings.store_banner_url)).strip()

    async def _edit_user_card(
        bot: Bot,
        target: Message | None,
        chat_id: int,
        text: str,
        kb: InlineKeyboardMarkup | None = None,
        *,
        media_key: str = "store_banner",
        media_url: str | None = None,
    ) -> Message:
        eff_url = media_url if media_url is not None else await _store_banner()
        return await safe_edit_message(
            bot,
            target,
            text,
            reply_markup=kb,
            chat_id=chat_id,
            media_cache=media,
            media_key=media_key,
            media_url=eff_url,
        )

    # ---------- /start & /cancel ----------
    @router.message(Command("cancel"), StateFilter("*"))
    async def cmd_cancel(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await _edit_user_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('cross')} <b>Action Cancelled</b>\nYour current operation has been safely aborted.",
            back_main_kb("Main Menu"),
        )

    @router.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        user = message.from_user
        if not user:
            return
        ref_id: int | None = None
        if message.text and "ref_" in message.text:
            raw_ref = message.text.split("ref_", 1)[1].strip().split()[0]
            if raw_ref.isdigit():
                ref_id = int(raw_ref)
        urow, is_new = await db.ensure_user(user.id, _full_name(user), user.username, ref_id)
        if is_new and urow["referred_by"]:
            try:
                await bot.send_message(
                    int(urow["referred_by"]),
                    f"{tg_emoji('gift')} <b>New Referral!</b>\n"
                    f"{html.escape(_full_name(user))} joined with your invite link.",
                )
            except Exception:
                pass
        if not await guard_access(bot, db, user.id, message):
            return
        if not urow["tos_accepted"]:
            await message.answer(format_tos(settings), reply_markup=tos_kb())
            return
        await render_dashboard(bot, db, media, settings, message.chat.id, user)

    @router.callback_query(F.data == "cancel_task")
    async def cb_cancel_task(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer("Cancelled")
        if call.message:
            await _edit_user_card(
                bot,
                call.message,
                call.message.chat.id,
                f"{tg_emoji('cross')} <b>Action Cancelled</b>\nYour current operation has been safely aborted.",
                back_main_kb("Main Menu"),
            )

    @router.callback_query(F.data == "noop")
    async def cb_noop(call: CallbackQuery) -> None:
        await call.answer()

    @router.callback_query(F.data == "check_fsub")
    async def cb_check_fsub(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        user = call.from_user
        await db.ensure_user(user.id, _full_name(user), user.username)
        ok, missing_links = await check_force_join(bot, db, user.id)
        if not ok:
            raw_titles = await db.get_setting("fj_titles", "")
            titles = [t.strip() for t in raw_titles.split(",") if t.strip()]
            await call.answer("You haven't joined all required channels yet!", show_alert=True)
            if call.message and missing_links:
                await safe_edit_message(
                    bot,
                    call.message,
                    f"{tg_emoji('warn')} <b>Action Required</b>\n\n"
                    "You must join all our channels to use this bot!",
                    reply_markup=force_join_kb(missing_links, titles=titles if len(titles) == len(missing_links) else None),
                )
            return
        await call.answer("Thank you for joining!")
        row = await db.get_user(user.id)
        if row and not row["tos_accepted"] and call.message:
            await _edit_user_card(bot, call.message, call.message.chat.id, format_tos(settings), tos_kb())
        elif call.message:
            await render_dashboard(
                bot, db, media, settings, call.message.chat.id, user, edit_target=call.message
            )

    @router.callback_query(F.data == "accept_tos")
    async def cb_accept_tos(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await db.ensure_user(call.from_user.id, _full_name(call.from_user), call.from_user.username)
        await db.execute("UPDATE users SET tos_accepted = 1 WHERE user_id = ?", (call.from_user.id,))
        await call.answer("Terms accepted!")
        if call.message:
            await render_dashboard(
                bot, db, media, settings, call.message.chat.id, call.from_user, edit_target=call.message
            )

    @router.callback_query(F.data == "back_main")
    async def cb_back_main(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message:
            await render_dashboard(
                bot, db, media, settings, call.message.chat.id, call.from_user, edit_target=call.message
            )

    # ---------- /balance ----------
    @router.message(Command("balance"))
    async def cmd_balance(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        user = message.from_user
        if not user:
            return
        await db.ensure_user(user.id, _full_name(user), user.username)
        if not await guard_access(bot, db, user.id, message):
            return
        bal = await db.get_balance(user.id)
        rate = await db.get_usd_to_inr()
        usd = bal / rate if rate > 0 else 0.0
        await _edit_user_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('money')} Balance: ₹{bal:.2f} | ${usd:.2f}",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button("Add Funds", callback_data="recharge", style="success", emoji_key="card")],
                    [icon_button("Back", callback_data="back_main", style="danger", emoji_key="back")],
                ]
            ),
        )

    # ---------- /recharge & Direct QR 1 Screenshot Verification ----------
    async def _send_deposit_menu(target: Message | CallbackQuery, bot: Bot) -> None:
        qr1 = (await db.get_setting("qr1", "")).strip()
        msg_obj = target.message if isinstance(target, CallbackQuery) else None
        chat_id = msg_obj.chat.id if msg_obj else target.chat.id  # type: ignore[union-attr]

        effective_url = qr1
        if effective_url:
            resolved = await media.resolve_photo("qr1", effective_url)
            if resolved is None:
                effective_url = ""

        if effective_url:
            caption = (
                f"{tg_emoji('card')} <b>Deposit Funds</b>\n\n"
                f"Scan the QR code above and complete your UPI payment.\n"
                f"After paying, tap <b>I Have Paid</b> to enter the amount and upload your payment screenshot."
            )
            await _edit_user_card(
                bot,
                msg_obj,
                chat_id,
                caption,
                deposit_menu_kb(),
                media_key="qr1",
                media_url=effective_url,
            )
            return

        fallback_text = (
            f"{tg_emoji('warn')} <b>QR Code Currently Unavailable</b>\n\n"
            f"The payment QR has not been configured or could not be loaded.\n"
            f"Please contact support: {html.escape(settings.support_contact)}"
        )
        await _edit_user_card(bot, msg_obj, chat_id, fallback_text, back_main_kb("Back"))

    @router.message(Command("recharge"))
    async def cmd_recharge(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not message.from_user:
            return
        await db.ensure_user(message.from_user.id, _full_name(message.from_user), message.from_user.username)
        if not await guard_access(bot, db, message.from_user.id, message):
            return
        await _send_deposit_menu(message, bot)

    @router.callback_query(F.data.in_({"recharge", "dep_qr_1"}))
    async def cb_recharge(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        await db.ensure_user(call.from_user.id, _full_name(call.from_user), call.from_user.username)
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        await _send_deposit_menu(call, bot)

    @router.callback_query(F.data.in_({"dep_crypto_binance", "dep_crypto_cwallet", "dep_stars"}))
    async def cb_dep_disabled(call: CallbackQuery) -> None:
        await call.answer("Only UPI QR payments are accepted in this store.", show_alert=True)

    @router.callback_query(F.data.startswith("dep_paid:"))
    async def cb_dep_paid(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        pending = await db.fetch_one(
            "SELECT COUNT(*) c FROM deposits WHERE user_id = ? AND status = 'PENDING'",
            (call.from_user.id,),
        )
        if pending and int(pending["c"]) >= 3:
            await call.answer(
                "You already have 3 pending deposit requests. Please wait for verification.",
                show_alert=True,
            )
            return
        min_dep = await db.get_float_setting("min_deposit", 10.0)
        await state.set_state(UserStates.deposit_amount)
        await state.update_data(dep_method="UPI QR 1")
        await call.answer()
        if call.message:
            await _edit_user_card(
                bot,
                call.message,
                call.message.chat.id,
                f"{tg_emoji('money')} <b>Enter Amount Sent (INR)</b>\n"
                f"<i>Minimum: ₹{min_dep:g}</i>\n\n"
                f"Example: <code>250</code>",
                InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")]]
                ),
            )

    @router.message(UserStates.deposit_amount)
    async def fsm_deposit_amount(message: Message, state: FSMContext) -> None:
        raw_text = (message.text or "").strip()
        if not raw_text:
            await message.answer(
                f"{tg_emoji('cross')} Please send the amount as a number first (e.g. <code>250</code>)."
            )
            return
        try:
            amt = float(raw_text.replace("₹", "").replace(",", "").strip())
            if not math.isfinite(amt) or amt <= 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid amount. Enter a valid number in ₹.")
            return
        min_dep = await db.get_float_setting("min_deposit", 10.0)
        if amt < min_dep:
            await message.answer(f"{tg_emoji('warn')} Minimum deposit is <b>₹{min_dep:g}</b>.")
            return
        if amt > 100000:
            await message.answer(f"{tg_emoji('warn')} For deposits above ₹1,00,000 please contact {settings.support_contact}.")
            return
        await state.update_data(dep_amount=round(amt, 2))
        await state.set_state(UserStates.deposit_screenshot)
        await message.answer(
            f"{tg_emoji('idcard')} <b>Send Your Payment Screenshot</b>\n\n"
            f"Upload a clear photo/screenshot of your <b>₹{amt:.2f}</b> payment.\n"
            f"<i>Optional: add your UTR or note in the image caption.</i>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")]]
            ),
        )

    @router.message(UserStates.deposit_screenshot)
    async def fsm_deposit_screenshot(message: Message, state: FSMContext, bot: Bot) -> None:
        user = message.from_user
        if not user:
            return
        fid = ""
        kind = "photo"
        if message.photo:
            fid = message.photo[-1].file_id
            kind = "photo"
        elif message.document and (message.document.mime_type or "").startswith("image/"):
            fid = message.document.file_id
            kind = "document"
        else:
            await message.answer(
                f"{tg_emoji('cross')} Please send a <b>payment screenshot image</b> (photo or image file).\n"
                f"Or tap Cancel below.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")]]
                ),
            )
            return

        pending = await db.fetch_one(
            "SELECT COUNT(*) c FROM deposits WHERE user_id = ? AND status = 'PENDING'", (user.id,)
        )
        if pending and int(pending["c"]) >= 3:
            await state.clear()
            await message.answer(
                f"{tg_emoji('warn')} You already have 3 pending requests. Please wait for approval."
            )
            return

        data = await state.get_data()
        amount = float(data.get("dep_amount", 0.0))
        if amount <= 0:
            await state.clear()
            await message.answer(
                f"{tg_emoji('warn')} Deposit session expired. Please tap Add Funds to try again.",
                reply_markup=back_main_kb("Main Menu"),
            )
            return

        note = (message.caption or "").strip()[:240]
        await state.update_data(
            dep_method="UPI QR 1",
            dep_ref=note,
            dep_screenshot_fid=fid,
            dep_screenshot_kind=kind,
        )
        await state.set_state(None)
        await react_message(bot, message.chat.id, message.message_id, "⚡")

        preview_caption = (
            f"{tg_emoji('check')} <b>CONFIRM DEPOSIT REQUEST</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('card')} Method: <b>UPI QR 1</b>\n"
            f"{tg_emoji('money')} Amount: <b>₹{amount:.2f}</b>\n"
            + (f"{tg_emoji('idcard')} Note/UTR: <code>{html.escape(note)}</code>\n" if note else "")
            + f"\nTap <b>Confirm & Submit</b> to send this screenshot to the admin for verification:"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [icon_button(f"Confirm & Submit ₹{amount:.2f}", callback_data="dep_confirm_submit", style="success", emoji_key="check")],
                [icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")],
            ]
        )
        if kind == "document":
            await message.answer_document(fid, caption=preview_caption, reply_markup=kb)
        else:
            await message.answer_photo(fid, caption=preview_caption, reply_markup=kb)

    @router.callback_query(F.data == "dep_confirm_submit")
    async def cb_dep_confirm_submit(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        user = call.from_user
        data = await state.get_data()
        await state.clear()
        amount = float(data.get("dep_amount") or 0.0)
        method = str(data.get("dep_method") or "UPI QR 1")
        ref = str(data.get("dep_ref") or "")
        fid = str(data.get("dep_screenshot_fid") or "")
        kind = str(data.get("dep_screenshot_kind") or "photo")
        if amount <= 0 or not fid:
            await call.answer("Deposit session expired. Please start again.", show_alert=True)
            return
        pending = await db.fetch_one(
            "SELECT COUNT(*) c FROM deposits WHERE user_id = ? AND status = 'PENDING'", (user.id,)
        )
        if pending and int(pending["c"]) >= 3:
            await call.answer("You already have 3 pending requests. Please wait.", show_alert=True)
            return

        await call.answer("Sending screenshot to admin...")
        dep_id = await db.create_deposit(
            user.id,
            amount,
            method=method,
            reference=ref,
            screenshot_file_id=fid,
            screenshot_kind=kind,
        )
        uname = f"@{user.username}" if user.username else "No username"
        admin_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    icon_button("Approve", callback_data=f"apprv_{dep_id}", style="success", emoji_key="check"),
                    icon_button("Reject", callback_data=f"rej_{dep_id}", style="danger", emoji_key="cross"),
                ]
            ]
        )
        admin_caption = (
            f"{tg_emoji('money')} <b>NEW PAYMENT VERIFICATION</b> <code>#{dep_id}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} User: <b>{html.escape(_full_name(user))}</b> ({html.escape(uname)})\n"
            f"{tg_emoji('uid')} UID: <code>{user.id}</code>\n"
            f"{tg_emoji('card')} Method: <b>{html.escape(method)}</b>\n"
            f"{tg_emoji('money')} Amount: <b>₹{amount:.2f}</b>\n"
            + (f"{tg_emoji('idcard')} Note/UTR: <code>{html.escape(ref)}</code>\n" if ref else "")
            + "\nVerify the screenshot above and tap Approve or Reject."
        )
        await notify_admins_media(bot, db, fid, kind, admin_caption, reply_markup=admin_kb)

        done_text = (
            f"{tg_emoji('check')} <b>Payment Proof Submitted!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Receipt ID: <code>#{dep_id}</code>\n"
            f"Amount: <b>₹{amount:.2f}</b> ({html.escape(method)})\n"
            f"Status: <b>Pending Admin Verification</b>\n\n"
            f"Your screenshot has been sent to the admin. Your wallet will be credited once verified."
        )
        if call.message and (call.message.photo or call.message.document):
            try:
                await bot.edit_message_caption(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    caption=done_text,
                    reply_markup=back_main_kb("Main Menu"),
                )
                return
            except Exception:
                pass
        if call.message:
            await _edit_user_card(bot, call.message, call.message.chat.id, done_text, back_main_kb("Main Menu"))

    # ---------- Profile, Orders, Payments, ToS ----------
    async def _render_profile(user: Any, edit_msg: Message | None, bot: Bot, chat_id: int) -> None:
        urow, _ = await db.ensure_user(user.id, _full_name(user), user.username)
        rate = await db.get_usd_to_inr()
        bal = float(urow["balance"])
        usd = bal / rate if rate > 0 else 0.0
        dep_sum = float(
            (await db.fetch_one(
                "SELECT COALESCE(SUM(amount),0) s FROM transactions WHERE user_id=? AND type = 'DEPOSIT'",
                (user.id,),
            ))["s"]
        )
        spent_sum = float(
            (await db.fetch_one(
                "SELECT COALESCE(SUM(cost),0) s FROM orders WHERE user_id=? AND status='COMPLETED'",
                (user.id,),
            ))["s"]
        )
        orders_cnt = int(
            (await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE user_id=?", (user.id,)))["c"]
        )
        joined = str(urow["joined"] or "")[:10] or "—"
        text = (
            f"{tg_emoji('sparkle')} <b>VIP ACCOUNT PROFILE</b> {tg_emoji('sparkle')}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} <b>Account Holder:</b> {html.escape(_full_name(user))}\n"
            f"{tg_emoji('uid')} <b>User ID:</b> <code>{user.id}</code>\n"
            f"{tg_emoji('calendar')} <b>Member Since:</b> {joined}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('money')} <b>WALLET OVERVIEW</b>\n"
            f"├ Available Balance: <b>₹{bal:.2f}</b> <i>(${usd:.2f})</i>\n"
            f"├ Total Deposited: <b>₹{dep_sum:.2f}</b>\n"
            f"└ Total Spent: <b>₹{spent_sum:.2f}</b>\n\n"
            f"{tg_emoji('stats')} <b>ACCOUNT ACTIVITY</b>\n"
            f"├ Orders Completed: <b>{orders_cnt}</b>\n"
            f"├ Verification: <b>Verified</b> {tg_emoji('check')}\n"
            f"└ Terms of Service: <b>Accepted</b> {tg_emoji('check')}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━"
        )
        await _edit_user_card(bot, edit_msg, chat_id, text, profile_kb())

    @router.callback_query(F.data == "my_profile")
    async def cb_profile(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message and await guard_access(bot, db, call.from_user.id, call):
            await _render_profile(call.from_user, call.message, bot, call.message.chat.id)

    @router.callback_query(F.data == "my_payments")
    async def cb_my_payments(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if not call.message or not await guard_access(bot, db, call.from_user.id, call):
            return
        txs = await db.fetch_all(
            "SELECT amount, type, note, timestamp FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            (call.from_user.id,),
        )
        if not txs:
            text = (
                f"{tg_emoji('spent')} <b>PAYMENT HISTORY</b>\n"
                f"━━━━━━━━━━━━━━━━━\n\n"
                "<i>No payment or deposit records found yet.</i>\nClick below to add funds to your wallet!"
            )
        else:
            lines = [
                f"{tg_emoji('check') if float(r['amount']) >= 0 else tg_emoji('cross')} <b>{float(r['amount']):+.2f}</b> · {r['type']} · <code>{str(r['timestamp'])[:16]}</code>"
                for r in txs
            ]
            text = (
                f"{tg_emoji('spent')} <b>PAYMENT HISTORY</b>\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"<blockquote expandable>" + "\n".join(lines) + "</blockquote>"
            )
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            text,
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button("Deposit Funds", callback_data="recharge", style="success", emoji_key="card")],
                    [icon_button("Back to Profile", callback_data="my_profile", style="danger", emoji_key="back")],
                ]
            ),
        )

    async def _render_orders(user_id: int, edit_msg: Message | None, bot: Bot, chat_id: int) -> None:
        rows = await db.fetch_all(
            "SELECT order_id, server, service, phone, activation_id, cost, status, otp, timestamp "
            "FROM orders WHERE user_id = ? ORDER BY order_id DESC LIMIT 10",
            (user_id,),
        )
        kb_rows = []
        if not rows:
            text = f"{tg_emoji('empty')} <b>You don't have any orders yet.</b>"
        else:
            lines = []
            for r in rows:
                icon = _status_emoji(str(r["status"]))
                otp_s = f"\n   {tg_emoji('bolt')} OTP: <code>{html.escape(str(r['otp']))}</code>" if r["otp"] else ""
                lines.append(
                    f"{icon} <b>#{r['order_id']}</b> [{str(r['server']).upper()}] · {html.escape(str(r['service']))}\n"
                    f"   <code>+{html.escape(str(r['phone']))}</code> · ₹{float(r['cost']):.2f} · {r['status']}{otp_s}"
                )
                if r["status"] == "PENDING" and r["server"] == "s1":
                    kb_rows.append(
                        [
                            icon_button(f"Check #{r['order_id']}", callback_data=f"chk_{r['order_id']}", style="primary", emoji_key="bolt"),
                            icon_button(f"Cancel #{r['order_id']}", callback_data=f"cxl_{r['order_id']}", style="danger", emoji_key="cross"),
                        ]
                    )
                elif r["server"] == "lzt" and r["activation_id"]:
                    kb_rows.append(
                        [
                            icon_button(f"Get Code #{r['activation_id']}", callback_data=f"lzt_code:{r['activation_id']}", style="success", emoji_key="bolt"),
                            icon_button(f"Reset #{r['activation_id']}", callback_data=f"lzt_reset:{r['activation_id']}", style="danger", emoji_key="shield"),
                        ]
                    )
            text = (
                f"{tg_emoji('box')} <b>YOUR RECENT ORDERS</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"<blockquote expandable>" + "\n\n".join(lines) + "</blockquote>"
            )
        kb_rows.append([icon_button("Back", callback_data="back_main", style="danger", emoji_key="back")])
        await _edit_user_card(bot, edit_msg, chat_id, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))

    @router.callback_query(F.data == "history")
    async def cb_history(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message and await guard_access(bot, db, call.from_user.id, call):
            await _render_orders(call.from_user.id, call.message, bot, call.message.chat.id)

    @router.callback_query(F.data == "view_tos")
    async def cb_view_tos(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message:
            await _edit_user_card(bot, call.message, call.message.chat.id, format_tos(settings), back_main_kb("Back"))

    # ---------- STOREFRONT (Market · Any OTP · Manual) ----------
    async def _render_store_hub(edit_msg: Message | None, bot: Bot, chat_id: int) -> None:
        text = (
            f"{tg_emoji('bag')} <b>{html.escape(settings.bot_name)} Store</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n\n"
            "Select a service below:\n\n"
            f"{tg_emoji('globe')} <b>Telegram Store</b> — Ready-to-use Telegram accounts\n"
            f"{tg_emoji('phone')} <b>WhatsApp Store</b> — Coming soon\n"
            f"{tg_emoji('box')} <b>Manual Server</b> — Verified numbers (manual delivery)\n"
            f"{tg_emoji('bolt')} <b>Any OTP</b> — Live automated OTP numbers"
        )
        await _edit_user_card(bot, edit_msg, chat_id, text, store_servers_kb())

    @router.callback_query(F.data == "wa_soon")
    async def cb_wa_soon(call: CallbackQuery) -> None:
        await call.answer("WhatsApp Store — Coming Soon 🚀", show_alert=True)

    @router.callback_query(F.data == "buy_accounts")
    async def cb_buy_accounts(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message and await guard_access(bot, db, call.from_user.id, call):
            await _render_store_hub(call.message, bot, call.message.chat.id)

    # ---------- SERVER 1: LIVE OTP NUMBERS + CONFIRMATION BEFORE PAY ----------
    @router.callback_query(F.data == "s1_services")
    async def cb_s1_services(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if not call.message:
            return
        svcs = await db.get_services(enabled_only=True)
        rate = await db.get_usd_to_inr()
        rows = []
        btns = [
            icon_button(f"{s['name']}", callback_data=f"s1_svc_{s['code']}_0", style="success", emoji_key="phone")
            for s in svcs
        ]
        for i in range(0, len(btns), 2):
            rows.append(btns[i : i + 2])
        rows.append([icon_button("Back to Store", callback_data="buy_accounts", style="danger", emoji_key="back")])
        body_tail = (
            f"\n{tg_emoji('box')} <i>No stock available at the moment.</i>\n\n"
            if not svcs
            else "\n"
        )
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            f"{tg_emoji('cart')} <b>SELECT PRODUCT (ACCOUNTS)</b>\n"
            f"───────────────────────────────────\n"
            f"{tg_emoji('bolt')} Rate: 1 USDT = ₹{rate:.1f}"
            f"{body_tail}"
            f"<i>Select an item to view details:</i>",
            InlineKeyboardMarkup(inline_keyboard=rows),
        )

    @router.callback_query(F.data.startswith("s1_svc_"))
    async def cb_s1_svc_page(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        parts = call.data.split("_")
        if len(parts) < 4 or not parts[3].lstrip("-").isdigit():
            await call.answer("Invalid page request.", show_alert=True)
            return
        service_code, page = parts[2], int(parts[3])
        svc = await db.get_service(service_code)
        if not svc or not svc["enabled"]:
            await call.answer("Service currently unavailable.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return

        disc = 0.0
        rate = await db.get_usd_to_inr()

        async def _compute_s1_page() -> tuple[str, InlineKeyboardMarkup]:
            ok_c = await sms.load_countries()
            if not ok_c:
                return (
                    f"{tg_emoji('warn')} <b>Server 1 Stock Unavailable</b>\n\n"
                    "Set a valid <code>SMS_API_KEY</code> in <code>.env</code> or try again shortly.",
                    InlineKeyboardMarkup(inline_keyboard=[[icon_button("Back to Services", callback_data="s1_services", emoji_key="phone")]]),
                )
            raw = await sms.fetch_raw_prices(service_code)
            items = []
            for cid, (usd, count) in raw.items():
                if count <= 0 or cid not in sms.country_cache:
                    continue
                info = sms.country_cache[cid]
                price_inr = await sms.calc_price_inr(usd, service_code, disc)
                items.append(
                    {
                        "id": cid,
                        "name": info["name"],
                        "code": info.get("code", ""),
                        "price_inr": price_inr,
                        "count": count,
                    }
                )
            items.sort(key=lambda x: (x["price_inr"], x["name"].lower()))
            per_page = 20
            total_pages = max(1, math.ceil(len(items) / per_page))
            pg = min(max(page, 0), total_pages - 1)
            chunk = items[pg * per_page : (pg + 1) * per_page]
            bal = await db.get_balance(call.from_user.id)
            text = (
                f"{tg_emoji('globe')} <b>{html.escape(svc['name'])} — Page {pg + 1}/{total_pages}</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('money')} Balance: <b>₹{bal:.2f}</b> · Sorted: <b>Low → High</b>\n"
                + ("\nNo stock available right now." if not chunk else "\nTap any country to review order confirmation:")
            )
            return text, build_country_grid_kb(service_code, chunk, pg, total_pages, rate)

        if not sms.prices_fresh(service_code):
            async with premium_loader(
                bot,
                call.message.chat.id,
                f"Loading Live {svc['name']} Prices",
                ("Fetching countries...", "Syncing live provider rates...", "Sorting cheapest first..."),
                source_message=call.message,
                media_cache=media,
                media_key="store_banner",
                media_url=await _store_banner(),
            ) as loader:
                text, kb = await _compute_s1_page()
                await loader.finish(text, reply_markup=kb)
        else:
            text, kb = await _compute_s1_page()
            await _edit_user_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("s1_search_"))
    async def cb_s1_search(call: CallbackQuery, state: FSMContext) -> None:
        service_code = call.data.split("_", 2)[2]
        await state.set_state(UserStates.search_s1_country)
        await state.update_data(search_service=service_code)
        await call.answer()
        if call.message:
            await call.message.answer(
                f"{tg_emoji('globe')} <b>Search Country</b>\nEnter country name or code (e.g. India or 22) or /cancel:"
            )

    @router.message(UserStates.search_s1_country)
    async def fsm_s1_search(message: Message, state: FSMContext, bot: Bot) -> None:
        data = await state.get_data()
        await state.clear()
        service = str(data.get("search_service", "wa"))
        query = (message.text or "").strip().lower()
        if not query or not message.from_user:
            return
        disc = 0.0
        async with premium_loader(
            bot,
            message.chat.id,
            "Searching Country Stock",
            ("Loading country index...", "Checking live price & availability..."),
            media_cache=media,
            media_key="store_banner",
            media_url=await _store_banner(),
        ) as loader:
            if not await sms.load_countries():
                await loader.finish(f"{tg_emoji('warn')} Provider countries unavailable.", reply_markup=back_main_kb("Back"))
                return
            found_id = None
            for cid, info in sms.country_cache.items():
                if query == cid or query in info["name"].lower() or query == info.get("code", "").lower():
                    found_id = cid
                    break
            if not found_id:
                await loader.finish(f"{tg_emoji('cross')} Country not found.", reply_markup=back_main_kb("Main Menu"))
                return
            try:
                entry = await sms.fetch_country_price(service, found_id)
            except Exception as exc:
                await loader.finish(f"{tg_emoji('warn')} Lookup error: {html.escape(str(exc)[:100])}", reply_markup=back_main_kb("Back"))
                return
            if not entry or entry[1] <= 0:
                await loader.finish(f"{tg_emoji('empty')} No stock available for this country right now.", reply_markup=back_main_kb("Main Menu"))
                return
            price_inr = await sms.calc_price_inr(entry[0], service, disc)
            info = sms.country_cache[found_id]
            label = f"{flag_emoji(info.get('code', ''))} Review {info['name']} · ₹{price_inr:.2f}"
            await loader.finish(
                f"{tg_emoji('check')} <b>Search Result</b> ({entry[1]} available)",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [icon_button(label, callback_data=f"s1_cf_{service}_{found_id}_{price_inr:.2f}", style="success", emoji_key="check")],
                        [icon_button("Back to Services", callback_data="s1_services", emoji_key="phone")],
                    ]
                ),
            )

    @router.callback_query(F.data.startswith("s1_cf_"))
    async def cb_s1_confirm(call: CallbackQuery, bot: Bot) -> None:
        uid = call.from_user.id
        if not await guard_access(bot, db, uid, call):
            return
        parts = call.data.split("_")
        if len(parts) < 5:
            await call.answer("Invalid selection.", show_alert=True)
            return
        service_code, country_id = parts[2], parts[3]
        try:
            sell_price = float(parts[4])
        except ValueError:
            await call.answer("Invalid price.", show_alert=True)
            return
        svc = await db.get_service(service_code)
        if not svc or not svc["enabled"]:
            await call.answer("Service unavailable.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return

        urow = await db.get_user(uid)
        bal = float(urow["balance"]) if urow else 0.0
        disc = 0.0
        rate = await db.get_usd_to_inr()
        timeout_min = await db.get_otp_timeout_min()

        await sms.load_countries()
        live_entry = await sms.fetch_country_price(service_code, country_id)
        avail_txt = f"{live_entry[1]:,} live" if live_entry else "Live"
        if live_entry and live_entry[1] > 0:
            sell_price = await sms.calc_price_inr(live_entry[0], service_code, disc)
        usd = sell_price / rate if rate > 0 else 0.0
        label = sms.country_label(country_id)
        after = bal - sell_price

        text = (
            f"{tg_emoji('check')} <b>CONFIRM OTP NUMBER ORDER</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('phone')} Service: <b>{html.escape(svc['name'])}</b>\n"
            f"{tg_emoji('globe')} Country: <b>{html.escape(label)}</b> ({avail_txt})\n"
            f"{tg_emoji('money')} Price: <b>₹{sell_price:.2f}</b> <i>(${usd:.2f})</i>\n"
            f"{tg_emoji('card')} Wallet: <code>₹{bal:.2f}</code> → After Pay: <code>₹{max(0.0, after):.2f}</code>\n"
            f"{tg_emoji('bolt')} Guarantee: No OTP in <b>{timeout_min} min</b> → 100% auto-refund."
        )
        kb_rows = []
        if bal >= sell_price:
            kb_rows.append(
                [icon_button(f"Confirm & Pay ₹{sell_price:.2f}", callback_data=f"buy_s1_{service_code}_{country_id}_{sell_price:.2f}", style="success", emoji_key="check")]
            )
        else:
            kb_rows.append(
                [icon_button(f"Add Funds (Need ₹{sell_price - bal:.2f})", callback_data="recharge", style="danger", emoji_key="card")]
            )
        kb_rows.append(
            [
                icon_button("Change Country", callback_data=f"s1_svc_{service_code}_0", style="primary", emoji_key="globe"),
                icon_button("Services", callback_data="s1_services", emoji_key="phone"),
            ]
        )
        await _edit_user_card(bot, call.message, call.message.chat.id, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))

    @router.callback_query(F.data.startswith("buy_s1_"))
    async def cb_buy_s1(call: CallbackQuery, bot: Bot) -> None:
        uid = call.from_user.id
        if not await guard_access(bot, db, uid, call):
            return
        parts = call.data.split("_")
        if len(parts) < 5:
            await call.answer("Invalid purchase request.", show_alert=True)
            return
        service_code, country_id = parts[2], parts[3]
        try:
            sell_price = float(parts[4])
            if not math.isfinite(sell_price) or sell_price <= 0:
                raise ValueError
        except ValueError:
            await call.answer("Invalid price.", show_alert=True)
            return

        svc = await db.get_service(service_code)
        if not svc or not svc["enabled"]:
            await call.answer("Service unavailable.", show_alert=True)
            return
        if uid in _buying_lock_users:
            await call.answer("Your previous purchase is still processing...", show_alert=True)
            return
        _buying_lock_users.add(uid)
        try:
            label = sms.country_label(country_id)
            if not await db.deduct_balance(uid, sell_price, "PURCHASE", f"{service_code.upper()} · {label}"):
                await call.answer("Insufficient balance! Please add funds first.", show_alert=True)
                return
            await call.answer()
            if not call.message:
                return
            async with premium_loader(
                bot,
                call.message.chat.id,
                "Allocating Live Number",
                ("Reserving activation...", "Confirming phone number...", "Activating auto-OTP watcher..."),
                source_message=call.message,
                media_cache=media,
                media_key="store_banner",
                media_url=await _store_banner(),
            ) as loader:
                try:
                    ok, info, raw = await sms.buy_number(service_code, country_id)
                except Exception as exc:
                    ok, info, raw = False, {}, str(exc)

                if ok:
                    timeout_min = await db.get_otp_timeout_min()
                    cur = await db.execute(
                        "INSERT INTO orders (user_id, server, service, country, phone, activation_id, cost, status, expires_at) "
                        "VALUES (?,?,?,?,?,?,?,'PENDING',?)",
                        (
                            uid,
                            "s1",
                            service_code,
                            country_id,
                            info["phone"],
                            info["activation_id"],
                            sell_price,
                            time.time() + timeout_min * 60,
                        ),
                    )
                    oid = int(cur.lastrowid)
                    await loader.finish(
                        f"{tg_emoji('check')} <b>Number Purchased!</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"{tg_emoji('phone')} Number: <code>+{info['phone']}</code>\n"
                        f"{tg_emoji('spent')} Cost: <b>₹{sell_price:.2f}</b> · Order: <code>#{oid}</code>\n\n"
                        f"Request OTP on <b>{html.escape(svc['name'])}</b> now.\n"
                        f"{tg_emoji('bolt')} No OTP in <b>{timeout_min} min</b> → automatic refund.",
                        reply_markup=order_action_kb(oid),
                    )
                else:
                    await db.update_balance(uid, sell_price, "REFUND", "S1 purchase failed - auto refund")
                    low = raw.upper()
                    if "NO_NUMBERS" in low:
                        msg = "No numbers available for this country right now."
                    elif "NO_BALANCE" in low:
                        msg = "Service temporarily unavailable. Please try later."
                        await notify_admins(bot, db, f"{tg_emoji('warn')} <b>Provider Balance EMPTY!</b> SMS provider returned NO_BALANCE.")
                    else:
                        msg = "Could not allocate a number. Please try again."
                    await loader.finish(
                        f"{tg_emoji('cross')} {msg}\n{tg_emoji('money')} <b>₹{sell_price:.2f}</b> refunded to your wallet.",
                        reply_markup=back_main_kb("Main Menu"),
                    )
        finally:
            _buying_lock_users.discard(uid)

    @router.callback_query(F.data.startswith("chk_"))
    async def cb_check_otp(call: CallbackQuery, bot: Bot) -> None:
        oid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if oid is None:
            await call.answer("Invalid order reference.", show_alert=True)
            return
        order = await db.get_order(oid)
        if not order or int(order["user_id"]) != call.from_user.id:
            await call.answer("Order not found.", show_alert=True)
            return
        if order["status"] == "COMPLETED":
            await call.answer(f"OTP: {order['otp']}", show_alert=True)
            return
        if order["status"] != "PENDING":
            await call.answer(f"Order status: {order['status']}", show_alert=True)
            return
        state, code = await sms.get_status(str(order["activation_id"]))
        if state == "OK" and code:
            await deliver_otp_order(bot, db, sms, order, code)
            await call.answer("OTP received! Sent in chat.", show_alert=True)
            return
        rem = max(0, int((order["expires_at"] or 0) - time.time()))
        await call.answer(f"OTP pending... Auto-refund in {rem // 60}m {rem % 60}s.", show_alert=True)

    @router.callback_query(F.data.startswith("cxl_"))
    async def cb_cancel_order(call: CallbackQuery, bot: Bot) -> None:
        oid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if oid is None:
            await call.answer("Invalid order reference.", show_alert=True)
            return
        order = await db.get_order(oid)
        if not order or int(order["user_id"]) != call.from_user.id:
            await call.answer("Order not found.", show_alert=True)
            return
        res, info = await cancel_and_refund_order(
            bot, db, sms, oid, "CANCELLED", "REFUND", "Cancelled by user"
        )
        if res == "REFUNDED":
            await call.answer("Cancelled & refunded!")
            if call.message:
                await _edit_user_card(
                    bot,
                    call.message,
                    call.message.chat.id,
                    f"{tg_emoji('check')} <b>Order Cancelled</b>\n₹{info['cost']:.2f} refunded to your wallet.",
                    back_main_kb("Main Menu"),
                )
        elif res == "OTP":
            await call.answer("OTP already received! Check your messages.", show_alert=True)
        elif res == "EARLY":
            await call.answer("Provider allows cancel after ~2 min. Auto-refund runs automatically on timeout.", show_alert=True)
        else:
            await call.answer("Could not confirm cancel yet. Try again shortly.", show_alert=True)

    # ---------- SERVER 2 LOCAL STOCK FALLBACK & FILTERS ----------
    async def _render_s2_browse(
        user_id: int, page: int, target: Message, bot: Bot, search_text: str | None = None
    ) -> None:
        filters = await db.get_filters(user_id)
        items = await db.query_inventory(filters, search=search_text or "")
        disc = 0.0
        rate = await db.get_usd_to_inr()

        per_page = 10
        total_pages = max(1, math.ceil(len(items) / per_page))
        pg = min(max(page, 0), total_pages - 1)
        chunk = items[pg * per_page : (pg + 1) * per_page]

        rows = []
        for it in chunk:
            price = round(float(it["price_inr"]) * (1.0 - disc / 100.0), 2)
            usd = price / rate if rate > 0 else 0.0
            lbl = f"{flag_emoji(it['country_code'])} {it['title'][:18]} · ₹{price:.0f} (${usd:.2f})"
            rows.append(
                [
                    icon_button(
                        lbl,
                        callback_data=f"s2_item:{it['item_id']}",
                        style="success",
                        emoji_key="star" if it["is_premium"] else "box",
                    )
                ]
            )

        nav = []
        if pg > 0:
            nav.append(icon_button("Prev", callback_data=f"s2_browse:{pg - 1}", emoji_key="bolt"))
        nav.append(icon_button(f"{pg + 1}/{total_pages}", callback_data="noop", emoji_key="globe"))
        if pg < total_pages - 1:
            nav.append(icon_button("Next", callback_data=f"s2_browse:{pg + 1}", emoji_key="bolt"))
        rows.append(nav)
        rows.append(
            [
                icon_button("Filters", callback_data="s2_filters", style="primary", emoji_key="fire"),
                icon_button("Search", callback_data="s2_search", style="primary", emoji_key="globe"),
                icon_button("Back", callback_data="buy_accounts", emoji_key="bag"),
            ]
        )
        prem_tag = "Premium Only" if filters["premium"] == "prem" else ("Non-Premium" if filters["premium"] == "non_prem" else "All Types")
        text = (
            f"{tg_emoji('box')} <b>Manual Numbers Store — Page {pg + 1}/{total_pages}</b>\n"
            f"Active Filter: <code>{prem_tag}</code> · Stock: <b>{len(items)}</b>\n\n"
            f"{tg_emoji('warn')} <i>Manual OTP delivery: after purchase, contact the admin to receive your OTP code.</i>\n\n"
            + (
                "No manual numbers available right now. Check back soon or contact admin."
                if not chunk
                else "Tap a number/account below to inspect details and order:"
            )
        )
        await _edit_user_card(bot, target, target.chat.id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    @router.callback_query(F.data.startswith("s2_browse:"))
    async def cb_s2_browse(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        page = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if page is None:
            await call.answer("Invalid page.", show_alert=True)
            return
        await call.answer()
        if call.message:
            await _render_s2_browse(call.from_user.id, max(0, page), call.message, bot)

    @router.callback_query(F.data == "s2_filters")
    async def cb_s2_filters(call: CallbackQuery, bot: Bot) -> None:
        await call.answer()
        if not call.message:
            return
        f = await db.get_filters(call.from_user.id)
        spam_disp = f"{tg_emoji('check')} Clean Only" if f["spam"] == "clean" else "• Any"
        tfa_map = {"no_2fa": f"{tg_emoji('trash')} No 2FA", "with_2fa": f"{tg_emoji('shield')} With 2FA", "any": "• Any"}
        prem_map = {"non_prem": "⚪ Non-Premium", "prem": f"{tg_emoji('star')} Premium Only", "any": "• Any"}
        sort_map = {"cheapest": "Cheapest First", "expensive": "Highest First", "newest": "Newest First"}
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            f"{tg_emoji('fire')} <b>Server 2 Account Filters (Market Panel)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>"
            f"{tg_emoji('ban')} <b>Spam Block:</b> {spam_disp}\n"
            f"{tg_emoji('shield')} <b>2FA Password:</b> {tfa_map.get(f['password'], '• Any')}\n"
            f"{tg_emoji('star')} <b>Premium:</b> {prem_map.get(f['premium'], '• Any')}\n"
            f"{tg_emoji('idcard')} <b>Origin:</b> {f['origin'].title() if f['origin'] != 'any' else 'Any Origin'}\n"
            f"<b>Time Breakout:</b> • Any\n"
            f"{tg_emoji('empty')} <b>Mail:</b> Any Mail\n"
            f"<b>Data Center:</b> {f['dc'].upper() if f['dc'] != 'any' else 'Any DC'}\n"
            f"{tg_emoji('gift')} <b>Gifts &amp; Stars:</b> • Any\n"
            f"{tg_emoji('crown')} <b>Admin &amp; Channels:</b> • Any\n"
            f"{tg_emoji('bolt')} <b>Sort Order:</b> {sort_map.get(f['sort_order'], 'Cheapest First')}\n"
            f"{tg_emoji('phone')} <b>Active Profile:</b> Default (Set by Admin)"
            f"</blockquote>\n\n"
            f"<i>Tap buttons below to toggle or customize filters:</i>",
            s2_filters_kb(f),
        )

    @router.callback_query(F.data.startswith("s2_fset:"))
    async def cb_s2_fset(call: CallbackQuery, bot: Bot) -> None:
        field = call.data.split(":", 1)[1]
        cycles = {
            "spam": ["clean", "any"],
            "password": ["no_2fa", "with_2fa", "any"],
            "premium": ["non_prem", "prem", "any"],
            "origin": ["any", "autoreg", "resale", "personal", "stealer", "phishing"],
            "dc": ["any", "dc1", "dc2", "dc3", "dc4", "dc5"],
            "sort_order": ["cheapest", "newest", "expensive"],
        }
        cur_f = await db.get_filters(call.from_user.id)
        opts = cycles.get(field, ["any"])
        nxt = opts[(opts.index(cur_f.get(field, opts[0])) + 1) % len(opts)] if cur_f.get(field) in opts else opts[0]
        await db.update_filter(call.from_user.id, field, nxt)
        await call.answer(f"{field}: {nxt}")
        await cb_s2_filters(call, bot)

    @router.callback_query(F.data == "s2_search")
    async def cb_s2_search(call: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(UserStates.search_s2_query)
        await call.answer()
        if call.message:
            await call.message.answer(f"{tg_emoji('globe')} Enter country or keyword to search Server 2 stock (or /cancel):")

    @router.message(UserStates.search_s2_query)
    async def fsm_s2_search(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not message.from_user:
            return
        sent = await message.answer("Searching...")
        await _render_s2_browse(message.from_user.id, 0, sent, bot, search_text=(message.text or "").strip())

    @router.callback_query(F.data.startswith("s2_item:"))
    async def cb_s2_item(call: CallbackQuery, bot: Bot) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        item = await db.fetch_one("SELECT * FROM inventory_items WHERE item_id = ?", (item_id,))
        if not item or item["status"] != "AVAILABLE":
            await call.answer("Item is no longer available.", show_alert=True)
            return
        disc = 0.0
        final_price = float(item["price_inr"])
        await call.answer()
        if not call.message:
            return
        text = (
            f"{tg_emoji('box')} <b>{html.escape(str(item['title']))}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('globe')} Region: {flag_emoji(str(item['country_code']))} {html.escape(str(item['country_name']))}\n"
            f"{tg_emoji('ban')} Spam Clean: <b>{'Yes' if item['spam_clean'] else 'No'}</b> · 2FA: <b>{'Enabled' if item['has_2fa'] else 'None'}</b>\n"
            f"{tg_emoji('star')} Premium: <b>{'Yes' if item['is_premium'] else 'No'}</b> · Origin: <b>{html.escape(str(item['origin']))}</b> ({html.escape(str(item['dc']))})\n"
            + (f"{tg_emoji('sparkle')} Note: <i>{html.escape(str(item['notes']))}</i>\n" if item["notes"] else "")
            + f"\n{tg_emoji('warn')} <i>Manual OTP: after buying, tap <b>Contact Admin for OTP</b> with your Order ID.</i>\n"
            + f"{tg_emoji('money')} Price: <b>₹{final_price:.2f}</b>"
        )
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            text,
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button(f"Review & Confirm — ₹{final_price:.2f}", callback_data=f"s2_cf:{item_id}", style="success", emoji_key="check")],
                    [icon_button("Back to Manual", callback_data="s2_browse:0", emoji_key="box")],
                ]
            ),
        )

    @router.callback_query(F.data.startswith("s2_cf:"))
    async def cb_s2_confirm(call: CallbackQuery, bot: Bot) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        item = await db.fetch_one("SELECT * FROM inventory_items WHERE item_id = ?", (item_id,))
        if not item or item["status"] != "AVAILABLE":
            await call.answer("Item is no longer available.", show_alert=True)
            return
        urow = await db.get_user(call.from_user.id)
        bal = float(urow["balance"]) if urow else 0.0
        final_price = float(item["price_inr"])
        after = bal - final_price
        await call.answer()
        if not call.message:
            return
        kb_rows = []
        if bal >= final_price:
            kb_rows.append([icon_button(f"Confirm & Pay ₹{final_price:.2f}", callback_data=f"s2_buy:{item_id}", style="success", emoji_key="check")])
        else:
            kb_rows.append([icon_button(f"Add Funds (Need ₹{final_price - bal:.2f})", callback_data="recharge", style="danger", emoji_key="card")])
        kb_rows.append([icon_button("Back to Specs", callback_data=f"s2_item:{item_id}", emoji_key="box")])
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            f"{tg_emoji('check')} <b>CONFIRM MANUAL ORDER</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('box')} Item: <b>{html.escape(str(item['title']))}</b>\n"
            f"{tg_emoji('money')} Total Payable: <b>₹{final_price:.2f}</b>\n"
            f"{tg_emoji('card')} Wallet: <code>₹{bal:.2f}</code> → After Pay: <code>₹{max(0.0, after):.2f}</code>\n"
            f"{tg_emoji('warn')} OTP is delivered manually — you must contact admin after ordering.",
            InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )

    @router.callback_query(F.data.startswith("s2_buy:"))
    async def cb_s2_buy(call: CallbackQuery, bot: Bot) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        uid = call.from_user.id
        if not await guard_access(bot, db, uid, call):
            return
        disc = 0.0
        await call.answer()
        if not call.message:
            return
        async with premium_loader(
            bot,
            call.message.chat.id,
            "Placing Manual Order",
            ("Verifying stock lock...", "Deducting balance...", "Notifying admin for OTP..."),
            source_message=call.message,
            media_cache=media,
            media_key="store_banner",
            media_url=await _store_banner(),
        ) as loader:
            result = await db.purchase_inventory_item(
                uid, item_id, discount_pct=disc, order_status="PENDING"
            )
            if isinstance(result, tuple):
                _, err_msg = result
                await loader.finish(
                    f"{tg_emoji('cross')} {html.escape(err_msg)}",
                    reply_markup=InlineKeyboardMarkup(
                        inline_keyboard=[
                            [icon_button("Deposit Funds", callback_data="recharge", style="success", emoji_key="card")],
                            [icon_button("Back to Manual", callback_data="s2_browse:0", emoji_key="box")],
                        ]
                    ),
                )
                return
            oid = int(result["order_id"])
            buyer_name = html.escape(_full_name(call.from_user))
            buyer_uname = f"@{call.from_user.username}" if call.from_user.username else "no username"
            admin_msg = (
                f"{tg_emoji('warn')} <b>NEW MANUAL OTP ORDER #{oid}</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('user')} Buyer: <b>{buyer_name}</b> ({html.escape(buyer_uname)})\n"
                f"{tg_emoji('uid')} User ID: <code>{uid}</code>\n"
                f"{tg_emoji('box')} Item: <b>{html.escape(result['title'])}</b> ({html.escape(result['country_code'])})\n"
                f"{tg_emoji('money')} Paid: <b>₹{result['price']:.2f}</b>\n"
                f"{tg_emoji('phone')} Number / Details:\n"
                f"<blockquote><code>{html.escape(result['secret_payload'])}</code></blockquote>\n"
                "Tap <b>Send OTP</b> to deliver the code directly in the bot, or coordinate with the buyer in chat."
            )
            admin_kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button(f"Send OTP #{oid}", callback_data=f"mord_otp_{oid}", style="success", emoji_key="bolt"),
                        icon_button("Message Buyer", callback_data=f"udm_{uid}", style="primary", emoji_key="sparkle"),
                    ],
                    [
                        icon_button("Mark Done", callback_data=f"mord_done_{oid}", style="primary", emoji_key="check"),
                        icon_button(f"Refund #{oid}", callback_data=f"mord_refund_{oid}", style="danger", emoji_key="cross"),
                    ],
                ]
            )
            await notify_admins(bot, db, admin_msg, reply_markup=admin_kb)
            await post_account_proof(bot, db, uid, result["title"], result["price"], server_tag="Manual")
            await react_message(bot, call.message.chat.id, call.message.message_id, "🎉")

            owner_url = (settings.owner_url or "").strip()
            if owner_url.startswith("https://t.me/") and "?" not in owner_url and "/" not in owner_url.removeprefix("https://t.me/"):
                prefill = quote(f"Hi, I ordered Manual #{oid} ({result['title']}). Please send my OTP.")
                contact_url = f"{owner_url}?text={prefill}"
            else:
                contact_url = owner_url or "https://t.me/"

            await loader.finish(
                f"{tg_emoji('check')} <b>Manual Order Confirmed!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('idcard')} Order ID: <code>#{oid}</code>\n"
                f"{tg_emoji('box')} Item: <b>{html.escape(result['title'])}</b> · Paid: <b>₹{result['price']:.2f}</b>\n\n"
                f"{tg_emoji('phone')} <b>Number / Details:</b>\n"
                f"<blockquote><code>{html.escape(result['secret_payload'])}</code></blockquote>\n"
                f"{tg_emoji('warn')} <b>Action Required:</b> This is a manual OTP order. "
                "Tap <b>Contact Admin for OTP</b> below and share your Order ID — the admin will also be notified here.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [icon_button("Contact Admin for OTP", url=contact_url, style="success", emoji_key="support")],
                        [icon_button("My Orders", callback_data="history", style="primary", emoji_key="box")],
                        [icon_button("Main Menu", callback_data="back_main", style="danger", emoji_key="back")],
                    ]
                ),
            )

    # ---------- Refer & Earn (from wpigtg bot) ----------
    async def _get_bot_username(bot: Bot) -> str:
        global _cached_bot_username
        if not _cached_bot_username:
            try:
                me = await bot.get_me()
                _cached_bot_username = me.username or ""
            except Exception:
                pass
        return _cached_bot_username

    async def _render_referral(user_id: int, edit_msg: Message | None, bot: Bot, chat_id: int) -> None:
        uname = await _get_bot_username(bot)
        if not uname:
            await _edit_user_card(
                bot,
                edit_msg,
                chat_id,
                f"{tg_emoji('warn')} Could not load invite link right now. Please try again.",
                back_main_kb("Main Menu"),
            )
            return
        pct = await db.get_float_setting("ref_percent", 3.0)
        cnt_row = await db.fetch_one("SELECT COUNT(*) c FROM users WHERE referred_by = ?", (user_id,))
        earn_row = await db.fetch_one(
            "SELECT COALESCE(SUM(amount), 0) s FROM transactions WHERE user_id = ? AND type = 'REFERRAL'",
            (user_id,),
        )
        count = int(cnt_row["c"]) if cnt_row else 0
        earned = float(earn_row["s"]) if earn_row else 0.0
        link = f"https://t.me/{uname}?start=ref_{user_id}"
        intro = (
            f"Invite friends and earn <b>{pct:g}%</b> of every approved UPI deposit they make — forever!"
            if pct > 0
            else "The referral program is currently paused."
        )
        share_url = (
            "https://t.me/share/url?url="
            + quote(link)
            + "&text="
            + quote(f"Instant OTP numbers & Telegram accounts on {settings.bot_name}!")
        )
        text = (
            f"{tg_emoji('gift')} <b>REFER &amp; EARN</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{intro}\n\n"
            f"{tg_emoji('globe')} <b>Your Invite Link:</b>\n<code>{link}</code>\n\n"
            f"{tg_emoji('user')} Friends Joined: <b>{count}</b>\n"
            f"{tg_emoji('money')} Total Earned: <b>₹{earned:.2f}</b>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [icon_button("Copy Invite Link", copy_text=link, style="primary", emoji_key="idcard")],
                [icon_button("Share Invite Link", url=share_url, style="success", emoji_key="bolt")],
                [icon_button("Back to Main Menu", callback_data="back_main", emoji_key="diamond")],
            ]
        )
        await _edit_user_card(bot, edit_msg, chat_id, text, kb)

    @router.message(Command("refer"))
    async def cmd_refer(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not message.from_user:
            return
        await db.ensure_user(message.from_user.id, _full_name(message.from_user), message.from_user.username)
        if not await guard_access(bot, db, message.from_user.id, message):
            return
        await _render_referral(message.from_user.id, None, bot, message.chat.id)

    @router.callback_query(F.data == "referral")
    async def cb_referral(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if call.message and await guard_access(bot, db, call.from_user.id, call):
            await _render_referral(call.from_user.id, call.message, bot, call.message.chat.id)

    # ---------- Promo / Redeem Codes (from wpigtg bot, rate-limited) ----------
    @router.message(Command("redeem"))
    async def cmd_redeem(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not message.from_user:
            return
        await db.ensure_user(message.from_user.id, _full_name(message.from_user), message.from_user.username)
        if not await guard_access(bot, db, message.from_user.id, message):
            return
        await state.set_state(UserStates.redeem_code)
        await _edit_user_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('sparkle')} <b>Redeem Promo Code</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Send your promo code below to credit bonus ₹ to your wallet.\n"
            f"Send /cancel to abort.",
            InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")]]
            ),
        )

    @router.callback_query(F.data == "redeem_menu")
    async def cb_redeem_menu(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await call.answer()
        if not call.message or not await guard_access(bot, db, call.from_user.id, call):
            return
        await state.set_state(UserStates.redeem_code)
        await _edit_user_card(
            bot,
            call.message,
            call.message.chat.id,
            f"{tg_emoji('sparkle')} <b>Redeem Promo Code</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Send your promo code below to credit bonus ₹ to your wallet.\n"
            f"Send /cancel to abort.",
            InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Cancel", callback_data="cancel_task", style="danger", emoji_key="cross")]]
            ),
        )

    @router.message(UserStates.redeem_code)
    async def fsm_redeem_code(message: Message, state: FSMContext, bot: Bot) -> None:
        user = message.from_user
        if not user:
            return
        await state.clear()
        uid = user.id
        now_t = time.time()
        recent = [t for t in _redeem_fails.get(uid, []) if now_t - t < 600]
        if len(recent) >= 5:
            await _edit_user_card(
                bot,
                None,
                message.chat.id,
                f"{tg_emoji('warn')} Too many invalid attempts. Please try again after 10 minutes.",
                back_main_kb("Main Menu"),
            )
            return
        code = (message.text or "").strip().upper()
        status, amount = await db.redeem_promo(uid, code)
        if status == "OK":
            _redeem_fails.pop(uid, None)
            bal = await db.get_balance(uid)
            await react_message(bot, message.chat.id, message.message_id, "🎉")
            await _edit_user_card(
                bot,
                None,
                message.chat.id,
                f"{tg_emoji('check')} <b>Promo Code Redeemed!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('gift')} Added: <b>₹{amount:.2f}</b> (<code>{html.escape(code)}</code>)\n"
                f"{tg_emoji('money')} Wallet Balance: <b>₹{bal:.2f}</b>",
                back_main_kb("Main Menu"),
            )
            return
        _redeem_fails[uid] = recent + [now_t]
        msgs = {
            "INVALID": "Invalid or expired promo code.",
            "USED": "You have already used this promo code.",
            "FULL": "This promo code has reached its usage limit.",
        }
        await _edit_user_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('cross')} {msgs.get(status, 'Invalid promo code.')}",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button("Try Again", callback_data="redeem_menu", style="primary", emoji_key="sparkle")],
                    [icon_button("Main Menu", callback_data="back_main", emoji_key="diamond")],
                ]
            ),
        )

    return router
