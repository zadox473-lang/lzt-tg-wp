"""Owner-only /admin control panel with edit-in-place cached admin banner, Broadcast Wizard (audience filter, media copy, pin, confirm, live progress), Full Name User Inspector, Order Lookup, Lolzteam + Public APIs Diagnostics, Media Cache, S1/S2 CRUD, and GitHub backup."""

from __future__ import annotations

import asyncio
import contextlib
import html
import math
import re
import time
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot_api_extensions import MediaCacheManager, icon_button, premium_loader, safe_edit_message
from config import Settings, tg_emoji
from database import Database, ist_date
from handlers import cancel_and_refund_order
from keyboards import admin_back_kb, admin_main_kb
from providers import GHError, GitHubBackupService, LztMarketClient, TigerSMSClient


class AdminStates(StatesGroup):
    lookup_user = State()
    lookup_order = State()
    dm_user = State()
    credit_amount = State()
    deduct_amount = State()
    broadcast_msg = State()
    add_admin_id = State()
    rm_admin_id = State()
    setting_value = State()
    svc_add = State()
    svc_margin = State()
    inv_add = State()
    inv_price = State()
    madd_custom_svc = State()
    madd_custom_cc = State()
    madd_price = State()
    madd_numbers = State()
    manual_otp = State()
    promo_new = State()
    gh_token = State()
    gh_repo = State()
    sms_key = State()
    fj_add_channel = State()


def _display_user(row: Any) -> str:
    fname = str(row["full_name"] or "").strip()
    uname = str(row["username"] or "").strip().lstrip("@")
    if fname and uname:
        return f"{fname} (@{uname})"
    if fname:
        return fname
    if uname:
        return f"@{uname}"
    return f"User {row['user_id']}"


def build_admin_router(
    db: Database,
    sms: TigerSMSClient,
    gh: GitHubBackupService,
    lzt: LztMarketClient,
    media: MediaCacheManager,
    settings: Settings,
) -> Router:
    router = Router(name="admin_panel_router")

    async def _is_adm(uid: int) -> bool:
        return await db.is_admin(uid)

    async def _admin_banner() -> str:
        return (await db.get_setting("admin_banner_url", settings.admin_banner_url)).strip()

    async def _edit_admin_card(
        bot: Bot,
        target: Message | None,
        chat_id: int,
        text: str,
        kb: InlineKeyboardMarkup | None = None,
    ) -> Message:
        return await safe_edit_message(
            bot,
            target,
            text,
            reply_markup=kb,
            chat_id=chat_id,
            media_cache=media,
            media_key="admin_banner",
            media_url=await _admin_banner(),
        )

    async def _render_home(bot: Bot, chat_id: int, edit_msg: Message | None = None) -> None:
        users_c = int((await db.fetch_one("SELECT COUNT(*) c FROM users"))["c"])
        pend_otp = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE status='PENDING' AND server='s1'"))["c"])
        pend_man = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE status='PENDING' AND server='s2'"))["c"])
        pend_d = int((await db.fetch_one("SELECT COUNT(*) c FROM deposits WHERE status='PENDING'"))["c"])
        man_avail = int((await db.fetch_one("SELECT COUNT(*) c FROM inventory_items WHERE status='AVAILABLE'"))["c"])
        margin = await db.get_margin()
        usd_rate = await db.get_usd_to_inr()
        rub_rate = await db.get_rub_to_inr()
        lzt_pct = await db.get_lzt_margin_pct()
        fj_on = (await db.get_setting("fj_enabled", "0")) == "1"
        maint = (await db.get_setting("maintenance", "0")) == "1"
        gh_ok = await gh.is_configured()
        last_bk = await db.get_setting("bk_last_ok", "never")
        bk_str = (
            f"{tg_emoji('check')} {html.escape(last_bk)}"
            if gh_ok
            else f"{tg_emoji('cross')} not set"
        )
        text = (
            f"{tg_emoji('crown')} <b>{html.escape(settings.bot_name)} — ADMIN PANEL</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} Users: <b>{users_c}</b>   {tg_emoji('money')} Deposits: <b>{pend_d}</b>\n"
            f"{tg_emoji('bolt')} Pending: <b>{pend_otp}</b> Any OTP · <b>{pend_man}</b> Manual\n"
            f"{tg_emoji('box')} Manual Stock: <b>{man_avail}</b> avail\n"
            f"{tg_emoji('fx')} Market: <b>RUB ₹{rub_rate:g}</b> (+{lzt_pct:g}%) · Any OTP: <b>+₹{margin:g}</b> · USD: <b>₹{usd_rate:g}</b>\n"
            f"{tg_emoji('shield')} Force Join: <b>{'ON' if fj_on else 'OFF'}</b> · Backup: <b>{bk_str}</b>\n"
            f"{tg_emoji('diamond')} Maintenance: <b>{'ON' if maint else 'OFF'}</b>"
        )
        await _edit_admin_card(bot, edit_msg, chat_id, text, admin_main_kb(maint_on=maint))

    @router.message(Command("cancel"), StateFilter(AdminStates))
    async def cmd_admin_cancel(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('cross')} Admin action cancelled.", admin_back_kb())

    @router.message(Command("admin"))
    async def cmd_admin(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            await message.answer(f"{tg_emoji('ban')} Access Denied.")
            return
        await state.clear()
        await _render_home(bot, message.chat.id)

    # ---------- User Inspector ----------
    async def _users_list_view(page: int) -> tuple[str, InlineKeyboardMarkup]:
        per = 8
        total = int((await db.fetch_one("SELECT COUNT(*) c FROM users"))["c"])
        pages = max(1, math.ceil(total / per))
        pg = min(max(page, 0), pages - 1)
        rows = await db.fetch_all(
            "SELECT user_id, full_name, username, balance, banned, plan_key, plan_expires_at "
            "FROM users ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (per, pg * per),
        )
        lines = [f"{tg_emoji('user')} <b>ALL USERS</b> ({total}) — Page {pg + 1}/{pages}\n"]
        kb_rows = []
        for r in rows:
            label = _display_user(r)
            badge = tg_emoji("ban") if r["banned"] else tg_emoji("check")
            ekey = "ban" if r["banned"] else "user"
            lines.append(f"{badge} <b>{html.escape(label[:26])}</b> · ₹{float(r['balance']):.2f} · <code>{r['user_id']}</code>")
            kb_rows.append(
                [
                    icon_button(
                        f"{label[:28]} (₹{float(r['balance']):.0f})",
                        callback_data=f"uview_{r['user_id']}",
                        style="danger" if r["banned"] else "primary",
                        emoji_key=ekey,
                    )
                ]
            )
        nav = []
        if pg > 0:
            nav.append(icon_button("Prev", callback_data=f"ulist_{pg - 1}", emoji_key="bolt"))
        if pg < pages - 1:
            nav.append(icon_button("Next", callback_data=f"ulist_{pg + 1}", emoji_key="bolt"))
        if nav:
            kb_rows.append(nav)
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    async def _user_profile_view(uid: int) -> tuple[str | None, InlineKeyboardMarkup | None]:
        u = await db.get_user(uid)
        if not u:
            return None, None
        st = await db.fetch_one(
            "SELECT COUNT(*) total, "
            "COALESCE(SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END),0) done, "
            "COALESCE(SUM(CASE WHEN status='PENDING' THEN 1 ELSE 0 END),0) pend, "
            "COALESCE(SUM(CASE WHEN status IN ('COMPLETED','PENDING') THEN cost ELSE 0 END),0) spent "
            "FROM orders WHERE user_id = ?",
            (uid,),
        )
        dep_sum = float((await db.fetch_one("SELECT COALESCE(SUM(amount),0) s FROM transactions WHERE user_id=? AND type = 'DEPOSIT'", (uid,)))["s"])
        recent_orders = await db.fetch_all(
            "SELECT order_id, server, service, cost, status FROM orders WHERE user_id = ? ORDER BY order_id DESC LIMIT 3",
            (uid,),
        )
        recent_txs = await db.fetch_all(
            "SELECT amount, type, note FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 3",
            (uid,),
        )
        uname = f"@{u['username']}" if u["username"] else "—"
        status_str = f"{tg_emoji('ban')} BANNED" if u["banned"] else f"{tg_emoji('check')} Active"
        hist_lines = []
        for o in recent_orders:
            hist_lines.append(f"Order #{o['order_id']} [{o['server']}] {html.escape(str(o['service']))} · ₹{float(o['cost']):.2f} ({o['status']})")
        for t in recent_txs:
            hist_lines.append(f"Tx {float(t['amount']):+.2f} · {t['type']} · {html.escape(str(t['note'])[:24])}")
        hist_block = f"\n<blockquote expandable>{chr(10).join(hist_lines)}</blockquote>" if hist_lines else ""
        text = (
            f"{tg_emoji('user')} <b>USER INSPECTOR</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Name: <b>{html.escape(str(u['full_name'] or f'User {uid}'))}</b> ({html.escape(uname)})\n"
            f"UID: <code>{uid}</code> · Status: <b>{status_str}</b> · Bal: <b>₹{float(u['balance']):.2f}</b>\n"
            f"Orders: <b>{st['total']}</b> ({tg_emoji('check')} {st['done']} · {tg_emoji('bolt')} {st['pend']}) · "
            f"Spent: <b>₹{float(st['spent']):.2f}</b> · Dep: <b>₹{dep_sum:.2f}</b>"
            f"{hist_block}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    icon_button("Credit ₹", callback_data=f"quickcredit_{uid}", style="success", emoji_key="money"),
                    icon_button("Deduct ₹", callback_data=f"quickdeduct_{uid}", style="danger", emoji_key="spent"),
                ],
                [
                    icon_button("Message User", callback_data=f"udm_{uid}", style="primary", emoji_key="sparkle"),
                    icon_button(
                        "Unban User" if u["banned"] else "Ban User",
                        callback_data=f"uub_{uid}" if u["banned"] else f"ubn_{uid}",
                        style="success" if u["banned"] else "danger",
                        emoji_key="check" if u["banned"] else "ban",
                    ),
                ],
                [
                    icon_button("All Orders", callback_data=f"uh_o_{uid}_0", style="primary", emoji_key="box"),
                    icon_button("All Transactions", callback_data=f"uh_t_{uid}_0", style="primary", emoji_key="spent"),
                ],
                [
                    icon_button("All Users", callback_data="admin_users", emoji_key="user"),
                    icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown"),
                ],
            ]
        )
        return text, kb

    def _safe_int(raw: str | None) -> int | None:
        try:
            return int((raw or "").strip())
        except (ValueError, TypeError):
            return None

    @router.callback_query(F.data.startswith("ulist_"))
    async def cb_ulist(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        pg = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if pg is None:
            await call.answer("Invalid page.", show_alert=True)
            return
        await call.answer()
        text, kb = await _users_list_view(max(0, pg))
        if call.message:
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("uview_"))
    async def cb_uview(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        uid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if uid is None:
            await call.answer("Invalid user ID.", show_alert=True)
            return
        await call.answer()
        text, kb = await _user_profile_view(uid)
        if text and call.message:
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("uh_"))
    async def cb_user_history(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        parts = call.data.split("_")
        if len(parts) < 4:
            return
        kind, uid, page = parts[1], int(parts[2]), max(0, int(parts[3]))
        await call.answer()
        per = 8
        if kind == "o":
            total = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE user_id = ?", (uid,)))["c"])
            pages = max(1, math.ceil(total / per))
            pg = min(page, pages - 1)
            rows = await db.fetch_all(
                "SELECT order_id, server, service, phone, cost, status, otp FROM orders "
                "WHERE user_id = ? ORDER BY order_id DESC LIMIT ? OFFSET ?",
                (uid, per, pg * per),
            )
            lines = [f"{tg_emoji('box')} <b>ORDERS FOR {uid}</b> ({total}) — Page {pg + 1}/{pages}\n"]
            if not rows:
                lines.append("No orders yet.")
            for r in rows:
                otp_s = f" · OTP <code>{html.escape(str(r['otp']))}</code>" if r["otp"] else ""
                lines.append(
                    f"<b>#{r['order_id']}</b> [{str(r['server']).upper()}] · {html.escape(str(r['service'])[:20])} · "
                    f"₹{float(r['cost']):.2f} · <b>{r['status']}</b>{otp_s}"
                )
        else:
            total = int((await db.fetch_one("SELECT COUNT(*) c FROM transactions WHERE user_id = ?", (uid,)))["c"])
            pages = max(1, math.ceil(total / per))
            pg = min(page, pages - 1)
            rows = await db.fetch_all(
                "SELECT amount, type, note, timestamp FROM transactions "
                "WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                (uid, per, pg * per),
            )
            lines = [f"{tg_emoji('spent')} <b>TRANSACTIONS FOR {uid}</b> ({total}) — Page {pg + 1}/{pages}\n"]
            if not rows:
                lines.append("No transactions yet.")
            for r in rows:
                lines.append(
                    f"{tg_emoji('check') if float(r['amount']) >= 0 else tg_emoji('cross')} "
                    f"<b>{float(r['amount']):+.2f}</b> · {r['type']} · {html.escape(str(r['note'])[:28])} · <code>{str(r['timestamp'])[:16]}</code>"
                )
        kb_rows = []
        nav = []
        if pg > 0:
            nav.append(icon_button("Prev", callback_data=f"uh_{kind}_{uid}_{pg - 1}", emoji_key="bolt"))
        if pg < pages - 1:
            nav.append(icon_button("Next", callback_data=f"uh_{kind}_{uid}_{pg + 1}", emoji_key="bolt"))
        if nav:
            kb_rows.append(nav)
        kb_rows.append(
            [
                icon_button("User Profile", callback_data=f"uview_{uid}", style="success", emoji_key="user"),
                icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown"),
            ]
        )
        if call.message:
            await _edit_admin_card(bot, call.message, call.message.chat.id, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows))

    @router.callback_query(F.data.startswith("udm_"))
    async def cb_user_dm(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        uid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if uid is None:
            await call.answer("Invalid user ID.", show_alert=True)
            return
        await state.set_state(AdminStates.dm_user)
        await state.update_data(target_uid=uid)
        await call.answer()
        if call.message:
            await call.message.answer(
                f"{tg_emoji('sparkle')} Send the message to deliver directly to user <code>{uid}</code> (or /cancel):"
            )

    @router.message(AdminStates.dm_user)
    async def fsm_dm_user(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        data = await state.get_data()
        await state.clear()
        uid = int(data["target_uid"])
        body = (message.text or "").strip()
        if not body:
            await message.answer(f"{tg_emoji('cross')} Text message required.")
            return
        try:
            await bot.send_message(
                uid,
                f"{tg_emoji('crown')} <b>Message from Support / Owner</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n{html.escape(body)}",
            )
            await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Delivered message to <code>{uid}</code>.", admin_back_kb())
        except Exception as exc:
            await _edit_admin_card(
                bot,
                None,
                message.chat.id,
                f"{tg_emoji('cross')} Could not reach <code>{uid}</code>: <code>{html.escape(str(exc)[:120])}</code>",
                admin_back_kb(),
            )

    @router.callback_query(F.data.startswith(("ubn_", "uub_")))
    async def cb_ban_toggle(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        flag = 1 if call.data.startswith("ubn_") else 0
        uid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if uid is None:
            await call.answer("Invalid user ID.", show_alert=True)
            return
        await db.execute("UPDATE users SET banned = ? WHERE user_id = ?", (flag, uid))
        await db.log_event("WARN", "admin", f"{'Banned' if flag else 'Unbanned'} user {uid}")
        await call.answer("Banned" if flag else "Unbanned")
        try:
            await bot.send_message(
                uid,
                f"{tg_emoji('ban')} You have been banned." if flag else f"{tg_emoji('check')} You have been unbanned. Send /start",
            )
        except Exception:
            pass
        text, kb = await _user_profile_view(uid)
        if text and call.message:
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("quickcredit_"))
    async def cb_quick_credit(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        uid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if uid is None:
            await call.answer("Invalid user ID.", show_alert=True)
            return
        await state.set_state(AdminStates.credit_amount)
        await state.update_data(target_uid=uid)
        await call.answer()
        if call.message:
            await call.message.answer(f"{tg_emoji('money')} Enter amount (₹) to CREDIT to <code>{uid}</code> (or /cancel):")

    @router.callback_query(F.data.startswith("quickdeduct_"))
    async def cb_quick_deduct(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        uid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if uid is None:
            await call.answer("Invalid user ID.", show_alert=True)
            return
        await state.set_state(AdminStates.deduct_amount)
        await state.update_data(target_uid=uid)
        await call.answer()
        if call.message:
            await call.message.answer(f"{tg_emoji('spent')} Enter amount (₹) to DEDUCT from <code>{uid}</code> (or /cancel):")

    @router.message(AdminStates.credit_amount)
    async def fsm_credit(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        data = await state.get_data()
        await state.clear()
        uid = int(data["target_uid"])
        try:
            amt = float((message.text or "").strip().replace("₹", "").replace(",", ""))
            if not math.isfinite(amt) or amt <= 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid amount.")
            return
        new_bal = await db.update_balance(uid, amt, "ADMIN_CREDIT", "Credited by owner")
        await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Credited <b>₹{amt:.2f}</b> to <code>{uid}</code>. New balance: ₹{new_bal:.2f}", admin_back_kb())
        try:
            await bot.send_message(uid, f"{tg_emoji('gift')} Owner credited <b>₹{amt:.2f}</b> to your wallet!\nBalance: <b>₹{new_bal:.2f}</b>")
        except Exception:
            pass

    @router.message(AdminStates.deduct_amount)
    async def fsm_deduct(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        data = await state.get_data()
        await state.clear()
        uid = int(data["target_uid"])
        try:
            amt = float((message.text or "").strip().replace("₹", "").replace(",", ""))
            if not math.isfinite(amt) or amt <= 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid amount.")
            return
        new_bal = await db.update_balance(uid, -amt, "ADMIN_DEDUCT", "Deducted by owner")
        await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Deducted <b>₹{amt:.2f}</b> from <code>{uid}</code>. New balance: ₹{new_bal:.2f}", admin_back_kb())

    # ---------- Deposit approvals & history ----------
    async def _deposits_view() -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.fetch_all(
            "SELECT d.id, d.user_id, d.amount, d.method, d.reference, d.screenshot_file_id, d.screenshot_kind, "
            "d.timestamp, u.full_name, u.username "
            "FROM deposits d LEFT JOIN users u ON u.user_id = d.user_id "
            "WHERE d.status = 'PENDING' ORDER BY d.id DESC LIMIT 6"
        )
        lines = [f"{tg_emoji('money')} <b>PENDING DEPOSITS</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb_rows = []
        if not rows:
            lines.append(f"{tg_emoji('check')} No pending deposits right now.")
        for r in rows:
            label = _display_user(r)
            ref_txt = str(r["reference"] or "—")
            lines.append(
                f"<b>#{r['id']}</b> · {html.escape(label[:24])} · ₹{float(r['amount']):.2f} ({html.escape(str(r['method']))})\n"
                f"   Note/UTR: <code>{html.escape(ref_txt)}</code>"
            )
            action_row = [
                icon_button(f"Approve #{r['id']}", callback_data=f"apprv_{r['id']}", style="success", emoji_key="check"),
                icon_button(f"Reject #{r['id']}", callback_data=f"rej_{r['id']}", style="danger", emoji_key="cross"),
            ]
            kb_rows.append(action_row)
            if r["screenshot_file_id"]:
                kb_rows.append(
                    [icon_button(f"View Proof #{r['id']}", callback_data=f"dproof_{r['id']}", style="primary", emoji_key="idcard")]
                )
        kb_rows.append(
            [
                icon_button("Reload", callback_data="admin_deposits", emoji_key="bolt"),
                icon_button("History", callback_data="admin_dep_history", emoji_key="spent"),
            ]
        )
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.callback_query(F.data.startswith("dproof_"))
    async def cb_deposit_proof(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        raw_id = call.data.split("_", 1)[1] if "_" in (call.data or "") else ""
        if not raw_id.isdigit():
            await call.answer("Invalid deposit ID.", show_alert=True)
            return
        dep_id = int(raw_id)
        r = await db.fetch_one(
            "SELECT d.id, d.user_id, d.amount, d.method, d.reference, d.status, d.screenshot_file_id, d.screenshot_kind, "
            "u.full_name, u.username "
            "FROM deposits d LEFT JOIN users u ON u.user_id = d.user_id WHERE d.id = ?",
            (dep_id,),
        )
        if not r or not r["screenshot_file_id"]:
            await call.answer("No screenshot stored for this deposit.", show_alert=True)
            return
        await call.answer("Opening payment proof...")
        caption = (
            f"{tg_emoji('idcard')} <b>PAYMENT PROOF</b> <code>#{dep_id}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} User: <b>{html.escape(_display_user(r))}</b> (<code>{r['user_id']}</code>)\n"
            f"{tg_emoji('money')} Amount: <b>₹{float(r['amount']):.2f}</b> ({html.escape(str(r['method']))})\n"
            + (f"{tg_emoji('idcard')} Note/UTR: <code>{html.escape(str(r['reference']))}</code>\n" if r["reference"] else "")
            + f"Status: <b>{r['status']}</b>"
        )
        kb = None
        if r["status"] == "PENDING":
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button("Approve", callback_data=f"apprv_{dep_id}", style="success", emoji_key="check"),
                        icon_button("Reject", callback_data=f"rej_{dep_id}", style="danger", emoji_key="cross"),
                    ]
                ]
            )
        chat_id = call.message.chat.id if call.message else call.from_user.id
        fid = str(r["screenshot_file_id"])
        kind = str(r["screenshot_kind"] or "photo")
        try:
            if kind == "document":
                await bot.send_document(chat_id, fid, caption=caption, reply_markup=kb)
            else:
                await bot.send_photo(chat_id, fid, caption=caption, reply_markup=kb)
        except Exception:
            await bot.send_message(chat_id, caption + "\n\n<i>(Screenshot file could not be loaded.)</i>", reply_markup=kb)

    async def _deposit_history_view() -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.fetch_all(
            "SELECT d.id, d.user_id, d.amount, d.method, d.status, d.reference, d.timestamp, u.full_name, u.username "
            "FROM deposits d LEFT JOIN users u ON u.user_id = d.user_id "
            "ORDER BY d.id DESC LIMIT 10"
        )
        lines = [f"{tg_emoji('spent')} <b>DEPOSIT HISTORY (Last 10)</b>\n━━━━━━━━━━━━━━━━━━━━"]
        if not rows:
            lines.append(f"{tg_emoji('empty')} No deposit records yet.")
        else:
            lines.append("<blockquote expandable>")
            for r in rows:
                icon = tg_emoji("check") if r["status"] == "APPROVED" else (tg_emoji("cross") if r["status"] == "REJECTED" else tg_emoji("bolt"))
                lines.append(
                    f"{icon} <b>#{r['id']}</b> · {html.escape(_display_user(r)[:20])} · ₹{float(r['amount']):.2f} "
                    f"[{html.escape(str(r['method']))}] · <b>{r['status']}</b>"
                )
            lines.append("</blockquote>")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [icon_button("Pending Deposits", callback_data="admin_deposits", style="success", emoji_key="money")],
                [icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")],
            ]
        )
        return "\n".join(lines), kb

    @router.callback_query(F.data.startswith(("apprv_", "rej_")))
    async def cb_deposit_settle(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        approve = call.data.startswith("apprv_")
        raw_id = call.data.split("_", 1)[1] if "_" in (call.data or "") else ""
        if not raw_id.isdigit():
            await call.answer("Invalid deposit ID.", show_alert=True)
            return
        dep_id = int(raw_id)
        status = "APPROVED" if approve else "REJECTED"
        res = await db.settle_deposit(dep_id, status)
        if not res:
            await call.answer("Deposit already processed.", show_alert=True)
            return
        if approve:
            await call.answer(f"Approved ₹{res['amount']:.2f}")
            try:
                await bot.send_message(
                    res["user_id"],
                    f"{tg_emoji('check')} <b>Deposit Approved!</b>\n"
                    f"₹{res['amount']:.2f} credited via {html.escape(res['method'])}.\n"
                    f"Wallet Balance: <b>₹{res['balance']:.2f}</b>",
                )
            except Exception:
                pass
            if res["ref_id"]:
                try:
                    await bot.send_message(
                        res["ref_id"],
                        f"{tg_emoji('gift')} <b>Referral Bonus!</b>\nYou earned <b>₹{res['bonus']:.2f}</b>!",
                    )
                except Exception:
                    pass
        else:
            await call.answer("Rejected")
            try:
                await bot.send_message(res["user_id"], f"{tg_emoji('cross')} Deposit #{dep_id} was rejected. Contact {settings.support_contact}.")
            except Exception:
                pass
        if call.message:
            if call.message.photo or call.message.document:
                badge = f"{tg_emoji('check')} <b>APPROVED</b>" if approve else f"{tg_emoji('cross')} <b>REJECTED</b>"
                admin_name = html.escape(call.from_user.first_name or str(call.from_user.id))
                stamped_caption = (
                    f"{badge} — Deposit <code>#{dep_id}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"User ID: <code>{res['user_id']}</code>\n"
                    f"Amount: <b>₹{res['amount']:.2f}</b> ({html.escape(res['method'])})\n"
                    f"Reviewed by: <b>{admin_name}</b>"
                )
                with contextlib.suppress(Exception):
                    await bot.edit_message_caption(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        caption=stamped_caption,
                        reply_markup=None,
                    )
                return
            text, kb = await _deposits_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    # ---------- Pending orders & Order Inspector ----------
    async def _pending_orders_view() -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.fetch_all(
            "SELECT order_id, user_id, server, service, phone, cost, expires_at FROM orders "
            "WHERE status='PENDING' AND server IN ('s1','s2') ORDER BY order_id DESC LIMIT 8"
        )
        lines = [f"{tg_emoji('bolt')} <b>PENDING ORDERS (ANY OTP & MANUAL)</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb_rows = []
        if not rows:
            lines.append(f"{tg_emoji('check')} No pending orders right now.")
        for r in rows:
            oid = int(r["order_id"])
            if r["server"] == "s2":
                lines.append(
                    f"{tg_emoji('box')} <b>#{oid} [MANUAL]</b> · <code>{r['user_id']}</code> · "
                    f"{html.escape(str(r['service']))} · ₹{float(r['cost']):.2f}"
                )
                kb_rows.append(
                    [
                        icon_button(f"Send OTP #{oid}", callback_data=f"mord_otp_{oid}", style="success", emoji_key="bolt"),
                        icon_button(f"Done #{oid}", callback_data=f"mord_done_{oid}", style="primary", emoji_key="check"),
                        icon_button(f"Refund #{oid}", callback_data=f"mord_refund_{oid}", style="danger", emoji_key="cross"),
                    ]
                )
            else:
                rem = max(0, int((r["expires_at"] or 0) - time.time()))
                lines.append(f"<b>#{oid}</b> · <code>{r['user_id']}</code> · <code>+{r['phone']}</code> · ₹{float(r['cost']):.2f} · {rem // 60}m left")
                kb_rows.append(
                    [
                        icon_button(f"Check #{oid}", callback_data=f"achk_{oid}", style="primary", emoji_key="bolt"),
                        icon_button(f"Refund #{oid}", callback_data=f"arefund_{oid}", style="danger", emoji_key="cross"),
                    ]
                )
        kb_rows.append(
            [
                icon_button("Reload", callback_data="admin_pending", emoji_key="bolt"),
                icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown"),
            ]
        )
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    async def _order_detail_view(oid: int) -> tuple[str | None, InlineKeyboardMarkup]:
        o = await db.get_order(oid)
        if not o:
            return None, admin_back_kb()
        u = await db.get_user(int(o["user_id"]))
        u_lbl = _display_user(u) if u else f"User {o['user_id']}"
        payload_dec = ""
        if o["payload_enc"]:
            payload_dec = db.secret_box.decrypt(str(o["payload_enc"]))
        srv_lbl = "MANUAL" if o["server"] == "s2" else ("MARKET (LZT)" if o["server"] == "lzt" else "ANY OTP")
        lines = [
            f"{tg_emoji('idcard')} <b>ORDER #{o['order_id']}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"User: <b>{html.escape(u_lbl)}</b> (<code>{o['user_id']}</code>)",
            f"Server: <b>{srv_lbl}</b> · Service: <b>{html.escape(str(o['service']))}</b>",
            f"Target/Phone: <code>{html.escape(str(o['phone']))}</code>",
            f"Cost: <b>₹{float(o['cost']):.2f}</b> · Status: <b>{o['status']}</b>",
            f"Time: <code>{o['timestamp']}</code>",
        ]
        if o["otp"]:
            lines.append(f"OTP: <code>{html.escape(str(o['otp']))}</code>")
        if payload_dec:
            lines.append(f"\n<b>Payload:</b>\n<blockquote><code>{html.escape(payload_dec[:220])}</code></blockquote>")

        kb_rows = [[icon_button("Inspect Buyer", callback_data=f"uview_{o['user_id']}", style="primary", emoji_key="user")]]
        if o["status"] == "PENDING" and o["server"] == "s1":
            kb_rows.append(
                [
                    icon_button("Check Provider OTP", callback_data=f"achk_{o['order_id']}", style="primary", emoji_key="bolt"),
                    icon_button("Force Refund", callback_data=f"arefund_{o['order_id']}", style="danger", emoji_key="cross"),
                ]
            )
        elif o["status"] == "PENDING" and o["server"] == "s2":
            kb_rows.append(
                [
                    icon_button("Send OTP", callback_data=f"mord_otp_{o['order_id']}", style="success", emoji_key="bolt"),
                    icon_button("Message Buyer", callback_data=f"udm_{o['user_id']}", style="primary", emoji_key="sparkle"),
                ]
            )
            kb_rows.append(
                [
                    icon_button("Mark Done", callback_data=f"mord_done_{o['order_id']}", style="primary", emoji_key="check"),
                    icon_button("Refund Buyer", callback_data=f"mord_refund_{o['order_id']}", style="danger", emoji_key="cross"),
                ]
            )
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.message(AdminStates.lookup_order)
    async def fsm_lookup_order(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        raw = (message.text or "").strip().lstrip("#")
        if not raw.isdigit():
            await message.answer(f"{tg_emoji('cross')} Enter a valid numeric Order ID.", reply_markup=admin_back_kb())
            return
        text, kb = await _order_detail_view(int(raw))
        if not text:
            await message.answer(f"{tg_emoji('cross')} Order #{raw} not found.", reply_markup=admin_back_kb())
            return
        await _edit_admin_card(bot, None, message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("achk_"))
    async def cb_achk(call: CallbackQuery) -> None:
        if not await _is_adm(call.from_user.id):
            return
        oid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if oid is None:
            await call.answer("Invalid order ID.", show_alert=True)
            return
        o = await db.get_order(oid)
        if not o:
            await call.answer("Order not found.", show_alert=True)
            return
        state, code = await sms.get_status(str(o["activation_id"]))
        await call.answer(f"Provider: {state}" + (f" | OTP: {code}" if code else ""), show_alert=True)

    @router.callback_query(F.data.startswith("arefund_"))
    async def cb_arefund(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        oid = _safe_int(call.data.split("_", 1)[1] if "_" in (call.data or "") else None)
        if oid is None:
            await call.answer("Invalid order ID.", show_alert=True)
            return
        res, info = await cancel_and_refund_order(bot, db, sms, oid, "CANCELLED", "ADMIN_REFUND", "Refunded by admin", force=True)
        await call.answer(f"Result: {res}", show_alert=True)
        if res == "REFUNDED":
            try:
                await bot.send_message(info["user_id"], f"{tg_emoji('money')} Refund processed: ₹{info['cost']:.2f} for +{info['phone']}.")
            except Exception:
                pass
        if call.message:
            text, kb = await _pending_orders_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    # ---------- Manual OTP Order Actions ----------
    @router.callback_query(F.data.startswith("mord_otp_"))
    async def cb_manual_otp(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        oid = _safe_int(call.data.removeprefix("mord_otp_"))
        if oid is None:
            await call.answer("Invalid order ID.", show_alert=True)
            return
        o = await db.get_order(oid)
        if not o or o["server"] != "s2" or o["status"] != "PENDING":
            await call.answer("Manual order is no longer pending.", show_alert=True)
            return
        await state.set_state(AdminStates.manual_otp)
        await state.update_data(manual_oid=oid)
        await call.answer()
        if call.message:
            await call.message.answer(
                f"{tg_emoji('bolt')} Send the OTP / code to deliver for Manual Order <code>#{oid}</code> (or /cancel):"
            )

    @router.message(AdminStates.manual_otp)
    async def fsm_manual_otp(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        data = await state.get_data()
        await state.clear()
        oid = _safe_int(str(data.get("manual_oid", "")))
        code = (message.text or "").strip()[:120]
        if oid is None or not code:
            await message.answer(f"{tg_emoji('cross')} Valid OTP code required.")
            return
        o = await db.get_order(oid)
        if not o or o["server"] != "s2" or o["status"] != "PENDING":
            await message.answer(f"{tg_emoji('warn')} Order #{oid} is no longer pending.", reply_markup=admin_back_kb())
            return
        ok = await db.settle_complete(oid, code)
        if not ok:
            await message.answer(f"{tg_emoji('warn')} Order #{oid} was already settled.", reply_markup=admin_back_kb())
            return
        uid = int(o["user_id"])
        try:
            await bot.send_message(
                uid,
                f"{tg_emoji('check')} <b>Manual OTP Delivered!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('idcard')} Order ID: <code>#{oid}</code>\n"
                f"{tg_emoji('box')} Item: <b>{html.escape(str(o['service']))}</b>\n"
                f"{tg_emoji('bolt')} OTP / Code: <code>{html.escape(code)}</code>",
            )
            note = f"{tg_emoji('check')} OTP delivered to <code>{uid}</code> and order <code>#{oid}</code> marked completed."
        except Exception as exc:
            note = f"{tg_emoji('warn')} Order <code>#{oid}</code> marked completed, but DM failed: {html.escape(str(exc)[:100])}"
        await _edit_admin_card(bot, None, message.chat.id, note, admin_back_kb())

    @router.callback_query(F.data.startswith("mord_done_"))
    async def cb_manual_done(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        oid = _safe_int(call.data.removeprefix("mord_done_"))
        if oid is None:
            await call.answer("Invalid order ID.", show_alert=True)
            return
        o = await db.get_order(oid)
        if not o or o["server"] != "s2" or o["status"] != "PENDING":
            await call.answer("Order is no longer pending.", show_alert=True)
            return
        ok = await db.settle_complete(oid, "Delivered via admin chat")
        if not ok:
            await call.answer("Order already settled.", show_alert=True)
            return
        try:
            await bot.send_message(
                int(o["user_id"]),
                f"{tg_emoji('check')} Your manual order <b>#{oid}</b> ({html.escape(str(o['service']))}) has been marked completed.",
            )
        except Exception:
            pass
        await call.answer(f"Order #{oid} completed!", show_alert=True)
        if call.message:
            if call.message.text and "NEW MANUAL OTP ORDER" in call.message.text:
                await safe_edit_message(
                    bot,
                    call.message,
                    f"{call.message.html_text}\n\n{tg_emoji('check')} <b>MARKED COMPLETED</b>",
                    reply_markup=None,
                )
            else:
                text, kb = await _pending_orders_view()
                await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("mord_refund_"))
    async def cb_manual_refund(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        oid = _safe_int(call.data.removeprefix("mord_refund_"))
        if oid is None:
            await call.answer("Invalid order ID.", show_alert=True)
            return
        o = await db.get_order(oid)
        if not o or o["server"] != "s2" or o["status"] != "PENDING":
            await call.answer("Manual order is no longer pending.", show_alert=True)
            return
        info = await db.settle_refund(oid, "CANCELLED", "MANUAL_REFUND", f"Manual #{oid} refunded by admin")
        if not info:
            await call.answer("Order already settled.", show_alert=True)
            return
        try:
            await bot.send_message(
                int(info["user_id"]),
                f"{tg_emoji('money')} Refund processed: <b>₹{info['cost']:.2f}</b> for Manual Order <code>#{oid}</code>.",
            )
        except Exception:
            pass
        await call.answer(f"Refunded ₹{info['cost']:.2f}", show_alert=True)
        if call.message:
            if call.message.text and "NEW MANUAL OTP ORDER" in call.message.text:
                await safe_edit_message(
                    bot,
                    call.message,
                    f"{call.message.html_text}\n\n{tg_emoji('cross')} <b>REFUNDED ₹{info['cost']:.2f}</b>",
                    reply_markup=None,
                )
            else:
                text, kb = await _pending_orders_view()
                await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    # ---------- Any OTP Services CRUD ----------
    async def _services_view() -> tuple[str, InlineKeyboardMarkup]:
        svcs = await db.get_services(enabled_only=False)
        margin = await db.get_margin()
        lines = [f"{tg_emoji('phone')} <b>ANY OTP SERVICES</b>\nGlobal margin: <b>+₹{margin:g}</b>\n"]
        kb_rows = []
        for s in svcs:
            mg = f"₹{s['margin']:g}" if s["margin"] is not None else "global"
            st_em = f"{tg_emoji('check')} ON" if s["enabled"] else f"{tg_emoji('cross')} OFF"
            lines.append(f"<b>{html.escape(s['name'])}</b> (<code>{s['code']}</code>) · {st_em} · margin {mg}")
            c = s["code"]
            kb_rows.append(
                [
                    icon_button(
                        f"{'Disable' if s['enabled'] else 'Enable'} {c.upper()}",
                        callback_data=f"svc_tgl_{c}",
                        style="danger" if s["enabled"] else "success",
                        emoji_key="ban" if s["enabled"] else "check",
                    ),
                    icon_button(f"Margin {c.upper()}", callback_data=f"svc_mrg_{c}", style="primary", emoji_key="money"),
                    icon_button("Delete", callback_data=f"svc_del_{c}", style="danger", emoji_key="trash"),
                ]
            )
        kb_rows.append([icon_button("Add Service", callback_data="svc_add", style="success", emoji_key="sparkle")])
        kb_rows.append(
            [
                icon_button("Provider Balance", callback_data="admin_provider", style="primary", emoji_key="coin"),
                icon_button("Clear Cache", callback_data="admin_clear_sms_cache", style="primary", emoji_key="bolt"),
            ]
        )
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.callback_query(F.data.startswith("svc_"))
    async def cb_svc(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        parts = call.data.split("_", 2)
        act, code = parts[1], parts[2] if len(parts) > 2 else ""
        await call.answer()
        if act == "tgl":
            await db.execute("UPDATE services SET enabled = 1 - enabled WHERE code = ?", (code,))
        elif act == "del":
            await db.execute("DELETE FROM services WHERE code = ?", (code,))
        elif act == "mrg":
            await state.set_state(AdminStates.svc_margin)
            await state.update_data(svc_code=code)
            if call.message:
                await call.message.answer(f"Send margin (₹) for <code>{code}</code>, or <code>default</code>:")
            return
        elif act == "add":
            await state.set_state(AdminStates.svc_add)
            if call.message:
                await call.message.answer("Send: <code>code | Name | tag</code> (e.g. <code>fb | Facebook | FB</code>)")
            return
        if call.message:
            text, kb = await _services_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.message(AdminStates.svc_margin)
    async def fsm_svc_margin(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        await state.clear()
        code = str(data["svc_code"])
        val = (message.text or "").strip().lower()
        if val == "default":
            await db.execute("UPDATE services SET margin = NULL WHERE code = ?", (code,))
            await message.answer(f"{tg_emoji('check')} {code.upper()} now uses global margin.")
            return
        try:
            mg = float(val)
            if not math.isfinite(mg) or mg < 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid number.")
            return
        await db.execute("UPDATE services SET margin = ? WHERE code = ?", (mg, code))
        await message.answer(f"{tg_emoji('check')} {code.upper()} margin updated to ₹{mg:g}")

    @router.message(AdminStates.svc_add)
    async def fsm_svc_add(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = [p.strip() for p in (message.text or "").split("|")]
        if len(parts) < 2 or not re.fullmatch(r"[a-z0-9]{1,8}", parts[0].lower()):
            await message.answer("Format: <code>code | Name | tag</code>")
            return
        code, name = parts[0].lower(), parts[1][:30]
        emoji = parts[2][:4] if len(parts) > 2 and parts[2] else "S1"
        nxt = int((await db.fetch_one("SELECT COALESCE(MAX(sort),0)+1 n FROM services"))["n"])
        await db.execute(
            "INSERT OR REPLACE INTO services (code, name, emoji, enabled, margin, sort) VALUES (?,?,?,1,NULL,?)",
            (code, name, emoji, nxt),
        )
        await message.answer(f"{tg_emoji('check')} Added service <b>{html.escape(name)}</b> (<code>{code}</code>)")

    # ---------- Server 2 Inventory CRUD ----------
    async def _inv_view(page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
        per = 6
        total = int((await db.fetch_one("SELECT COUNT(*) c FROM inventory_items"))["c"])
        avail = int((await db.fetch_one("SELECT COUNT(*) c FROM inventory_items WHERE status='AVAILABLE'"))["c"])
        pages = max(1, math.ceil(total / per))
        pg = min(max(page, 0), pages - 1)
        rows = await db.fetch_all(
            "SELECT item_id, title, country_code, price_inr, status FROM inventory_items "
            "ORDER BY item_id DESC LIMIT ? OFFSET ?",
            (per, pg * per),
        )
        lines = [f"{tg_emoji('bag')} <b>MANUAL STOCK</b> (Avail: <b>{avail}</b> / Total: <b>{total}</b>) · Page {pg + 1}/{pages}\n"]
        kb_rows = []
        if not rows:
            lines.append("No manual numbers yet. Tap <b>Add Item</b> below.")
        for r in rows:
            st_em = tg_emoji("check") if r["status"] == "AVAILABLE" else (tg_emoji("warn") if r["status"] == "HOLD" else tg_emoji("box"))
            lines.append(f"{st_em} #{r['item_id']} · {html.escape(str(r['title']))} ({r['country_code']}) · ₹{float(r['price_inr']):.0f} · {r['status']}")
            if r["status"] in ("AVAILABLE", "HOLD"):
                iid = int(r["item_id"])
                kb_rows.append(
                    [
                        icon_button(f"₹ #{iid}", callback_data=f"inv_price_{iid}", style="primary", emoji_key="money"),
                        icon_button(
                            "Hold" if r["status"] == "AVAILABLE" else "Unhold",
                            callback_data=f"inv_tgl_{iid}_{pg}",
                            style="danger" if r["status"] == "AVAILABLE" else "success",
                            emoji_key="ban" if r["status"] == "AVAILABLE" else "check",
                        ),
                        icon_button(f"Del #{iid}", callback_data=f"inv_del_{iid}_{pg}", style="danger", emoji_key="trash"),
                    ]
                )
        nav = []
        if pg > 0:
            nav.append(icon_button("Prev", callback_data=f"inv_page_{pg - 1}", emoji_key="bolt"))
        if pg < pages - 1:
            nav.append(icon_button("Next", callback_data=f"inv_page_{pg + 1}", emoji_key="bolt"))
        if nav:
            kb_rows.append(nav)
        kb_rows.append([icon_button("Add Number", callback_data="inv_add", style="success", emoji_key="sparkle")])
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    async def _madd_service_panel(bot: Bot, target: Message | None, chat_id: int) -> None:
        svcs = await db.get_services(enabled_only=False)
        btns = [
            icon_button(str(s["name"]), callback_data=f"madd_svc:{str(s['code'])[:16]}", style="primary", emoji_key="phone")
            for s in svcs
        ]
        kb_rows: list[list[Any]] = [btns[i : i + 2] for i in range(0, len(btns), 2)]
        kb_rows.append([icon_button("Custom Service (Any App)", callback_data="madd_svc:__custom__", style="success", emoji_key="sparkle")])
        kb_rows.append(
            [
                icon_button("Quick Paste (|)", callback_data="inv_quick_add", style="primary", emoji_key="idcard"),
                icon_button("Manual Stock", callback_data="inv_list", style="primary", emoji_key="bag"),
            ]
        )
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", style="danger", emoji_key="back")])
        text = (
            f"{tg_emoji('sparkle')} <b>ADD MANUAL NUMBER — STEP 1/4</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Select the service for this number, or tap <b>Custom Service</b> for any app (Gmail, Discord, Amazon, etc.):"
        )
        await _edit_admin_card(bot, target, chat_id, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))

    async def _madd_country_panel(bot: Bot, target: Message | None, chat_id: int, service_name: str) -> None:
        from config import flag_emoji

        presets = [
            ("IN", "India"),
            ("US", "USA"),
            ("GB", "UK"),
            ("ID", "Indonesia"),
            ("PH", "Philippines"),
            ("BD", "Bangladesh"),
            ("BR", "Brazil"),
            ("PK", "Pakistan"),
            ("NG", "Nigeria"),
        ]
        btns = [
            icon_button(f"{flag_emoji(iso)} {name}", callback_data=f"madd_cc:{iso}", style="primary", emoji_key="globe")
            for iso, name in presets
        ]
        kb_rows: list[list[Any]] = [btns[i : i + 3] for i in range(0, len(btns), 3)]
        kb_rows.append([icon_button("Other Country", callback_data="madd_cc:__custom__", style="success", emoji_key="search")])
        kb_rows.append(
            [
                icon_button("Change Service", callback_data="inv_add", style="primary", emoji_key="back"),
                icon_button("Cancel", callback_data="inv_list", style="danger", emoji_key="cross"),
            ]
        )
        text = (
            f"{tg_emoji('globe')} <b>ADD MANUAL NUMBER — STEP 2/4</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Service: <b>{html.escape(service_name)}</b>\n\n"
            "Pick a country below or tap <b>Other Country</b> to enter any code/name:"
        )
        await _edit_admin_card(bot, target, chat_id, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))

    @router.callback_query(F.data.startswith("madd_svc:"))
    async def cb_madd_svc(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        code = call.data.split(":", 1)[1]
        await call.answer()
        if not call.message:
            return
        if code == "__custom__":
            await state.set_state(AdminStates.madd_custom_svc)
            await call.message.answer(
                f"{tg_emoji('sparkle')} Send the service/app name (e.g. <code>WhatsApp</code>, <code>Telegram</code>, <code>Gmail</code>, <code>Discord</code>) or /cancel:"
            )
            return
        svc = await db.get_service(code)
        svc_name = str(svc["name"]) if svc else code.upper()
        await state.update_data(madd_service=svc_name)
        await _madd_country_panel(bot, call.message, call.message.chat.id, svc_name)

    @router.message(AdminStates.madd_custom_svc)
    async def fsm_madd_custom_svc(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        svc_name = (message.text or "").strip()[:40]
        if not svc_name:
            await message.answer(f"{tg_emoji('cross')} Send a valid service name.")
            return
        await state.update_data(madd_service=svc_name)
        await state.set_state(None)
        await _madd_country_panel(bot, None, message.chat.id, svc_name)

    @router.callback_query(F.data.startswith("madd_cc:"))
    async def cb_madd_cc(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        from config import country_name_from_iso

        iso = call.data.split(":", 1)[1].upper().strip()
        await call.answer()
        if not call.message:
            return
        if iso == "__CUSTOM__":
            await state.set_state(AdminStates.madd_custom_cc)
            await call.message.answer(
                f"{tg_emoji('globe')} Send country ISO code or name (e.g. <code>AE</code>, <code>MY</code>, <code>Canada</code>) or /cancel:"
            )
            return
        data = await state.get_data()
        svc_name = str(data.get("madd_service") or "Manual Service")
        cname = country_name_from_iso(iso, fallback=iso)
        await state.update_data(madd_cc=iso, madd_cname=cname)
        await state.set_state(AdminStates.madd_price)
        await call.message.answer(
            f"{tg_emoji('money')} <b>STEP 3/4 — Price</b>\n"
            f"Service: <b>{html.escape(svc_name)}</b> · Country: <b>{html.escape(cname)}</b> ({iso})\n\n"
            "Send the price in ₹ (e.g. <code>45</code>) or /cancel:"
        )

    @router.message(AdminStates.madd_custom_cc)
    async def fsm_madd_custom_cc(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        from config import country_name_from_iso, iso_from_name

        raw = (message.text or "").strip()[:32]
        if not raw:
            await message.answer(f"{tg_emoji('cross')} Send a valid country code or name.")
            return
        if len(raw) == 2 and raw.isalpha():
            iso = raw.upper()
            cname = country_name_from_iso(iso, fallback=iso)
        else:
            iso = iso_from_name(raw) or raw[:2].upper()
            cname = country_name_from_iso(iso, fallback=raw.title()) if iso_from_name(raw) else raw.title()
        data = await state.get_data()
        svc_name = str(data.get("madd_service") or "Manual Service")
        await state.update_data(madd_cc=iso, madd_cname=cname)
        await state.set_state(AdminStates.madd_price)
        await message.answer(
            f"{tg_emoji('money')} <b>STEP 3/4 — Price</b>\n"
            f"Service: <b>{html.escape(svc_name)}</b> · Country: <b>{html.escape(cname)}</b> ({iso})\n\n"
            "Send the price in ₹ (e.g. <code>45</code>) or /cancel:"
        )

    @router.message(AdminStates.madd_price)
    async def fsm_madd_price(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        try:
            price = float((message.text or "").strip().replace("₹", "").replace(",", ""))
            if not math.isfinite(price) or price <= 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Send a valid positive price in ₹ (e.g. <code>45</code>).")
            return
        data = await state.get_data()
        svc_name = str(data.get("madd_service") or "Manual Service")
        cname = str(data.get("madd_cname") or "Global")
        iso = str(data.get("madd_cc") or "GL")
        await state.update_data(madd_price=round(price, 2))
        await state.set_state(AdminStates.madd_numbers)
        await message.answer(
            f"{tg_emoji('phone')} <b>STEP 4/4 — Number(s) / Details</b>\n"
            f"Service: <b>{html.escape(svc_name)}</b> · {html.escape(cname)} ({iso}) · <b>₹{price:.2f}</b>\n\n"
            "Send <b>1 number</b> or <b>multiple numbers (one per line)</b>.\n"
            "<i>Example:</i>\n<code>+919876543210\n+919876543211</code>\n\n"
            "Or send /cancel to abort."
        )

    @router.message(AdminStates.madd_numbers)
    async def fsm_madd_numbers(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        data = await state.get_data()
        await state.clear()
        lines = [ln.strip() for ln in (message.text or "").splitlines() if ln.strip()]
        if not lines:
            await message.answer(f"{tg_emoji('cross')} Send at least one phone number or account detail.")
            return
        svc_name = str(data.get("madd_service") or "Manual Service")
        iso = str(data.get("madd_cc") or "GL")
        cname = str(data.get("madd_cname") or "Global")
        price = float(data.get("madd_price") or 0)
        if price <= 0:
            await message.answer(f"{tg_emoji('cross')} Session expired. Open Manual Stock → Add Number again.")
            return
        added_ids: list[int] = []
        for entry in lines[:50]:
            iid = await db.add_inventory_item(
                title=svc_name,
                country_code=iso,
                country_name=cname,
                price_inr=price,
                spam_clean=1,
                has_2fa=0,
                is_premium=0,
                secret_payload=entry,
            )
            added_ids.append(iid)
        id_range = f"#{added_ids[0]}" if len(added_ids) == 1 else f"#{added_ids[0]}–#{added_ids[-1]}"
        await _edit_admin_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('check')} <b>Added {len(added_ids)} Manual Number(s)!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"Service: <b>{html.escape(svc_name)}</b>\n"
            f"Country: <b>{html.escape(cname)}</b> ({iso})\n"
            f"Price each: <b>₹{price:.2f}</b> · IDs: <code>{id_range}</code>",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button("Add More", callback_data="inv_add", style="success", emoji_key="sparkle"),
                        icon_button("Manual Stock", callback_data="inv_list", style="primary", emoji_key="bag"),
                    ],
                    [icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")],
                ]
            ),
        )

    @router.callback_query(F.data.startswith("inv_"))
    async def cb_inv(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        await call.answer()
        pg = 0
        if call.data == "inv_add":
            await state.clear()
            if call.message:
                await _madd_service_panel(bot, call.message, call.message.chat.id)
            return
        if call.data == "inv_quick_add":
            await state.set_state(AdminStates.inv_add)
            if call.message:
                await call.message.answer(
                    f"{tg_emoji('sparkle')} Quick paste a manual number/account:\n\n"
                    "<b>Quick (4 fields):</b>\n"
                    "<code>Service | CC | PriceINR | NumberOrDetails</code>\n"
                    "<i>Example:</i> <code>WhatsApp | IN | 45 | +919876543210</code>\n\n"
                    "<b>Full (8 fields):</b>\n"
                    "<code>Service | CC | Country | PriceINR | clean(1/0) | 2fa(1/0) | prem(1/0) | NumberOrDetails</code>"
                )
            return
        if call.data.startswith("inv_price_"):
            iid = _safe_int(call.data.split("_")[2] if len(call.data.split("_")) > 2 else None)
            if iid is None:
                await call.answer("Invalid item ID.", show_alert=True)
                return
            await state.set_state(AdminStates.inv_price)
            await state.update_data(inv_id=iid)
            if call.message:
                await call.message.answer(f"{tg_emoji('money')} Send new price (₹) for inventory item <code>#{iid}</code> (or /cancel):")
            return
        if call.data.startswith("inv_tgl_"):
            parts = call.data.split("_")
            iid = _safe_int(parts[2] if len(parts) > 2 else None)
            pg = _safe_int(parts[3] if len(parts) > 3 else None) or 0
            if iid is not None:
                row = await db.fetch_one("SELECT status FROM inventory_items WHERE item_id = ?", (iid,))
                if row and row["status"] in ("AVAILABLE", "HOLD"):
                    nxt = "HOLD" if row["status"] == "AVAILABLE" else "AVAILABLE"
                    await db.execute("UPDATE inventory_items SET status = ? WHERE item_id = ?", (nxt, iid))
        elif call.data.startswith("inv_del_"):
            parts = call.data.split("_")
            iid = _safe_int(parts[2] if len(parts) > 2 else None)
            pg = _safe_int(parts[3] if len(parts) > 3 else None) or 0
            if iid is not None:
                await db.execute("DELETE FROM inventory_items WHERE item_id = ?", (iid,))
        elif call.data.startswith("inv_page_"):
            pg = max(0, _safe_int(call.data.split("_")[2] if len(call.data.split("_")) > 2 else None) or 0)
        if call.message:
            text, kb = await _inv_view(pg)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.message(AdminStates.inv_price)
    async def fsm_inv_price(message: Message, state: FSMContext, bot: Bot) -> None:
        data = await state.get_data()
        await state.clear()
        iid = int(data["inv_id"])
        try:
            price = float((message.text or "").strip().replace("₹", "").replace(",", ""))
            if not math.isfinite(price) or price <= 0:
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid price.")
            return
        await db.execute("UPDATE inventory_items SET price_inr = ? WHERE item_id = ?", (round(price, 2), iid))
        await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Updated item <code>#{iid}</code> price to <b>₹{price:.2f}</b>", admin_back_kb())

    @router.message(AdminStates.inv_add)
    async def fsm_inv_add(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        raw_text = (message.text or "").strip()
        parts = [p.strip() for p in raw_text.split("|")]
        try:
            if len(parts) == 4:
                from config import country_name_from_iso

                title, cc, price_raw, secret = parts
                country_name = country_name_from_iso(cc, fallback=cc.upper())
                price = float(price_raw.replace("₹", "").replace(",", ""))
                spam_clean, has_2fa, is_premium = 1, 0, 0
            elif len(parts) >= 8:
                parts8 = [p.strip() for p in raw_text.split("|", 7)]
                title, cc, country_name, price_raw = parts8[0], parts8[1], parts8[2], parts8[3]
                price = float(price_raw.replace("₹", "").replace(",", ""))
                spam_clean, has_2fa, is_premium = int(parts8[4]), int(parts8[5]), int(parts8[6])
                secret = parts8[7]
            else:
                await message.answer("Need 4 fields (quick) or 8 fields (full) separated by `|`. Send /admin and retry.")
                return
            if not math.isfinite(price) or price <= 0 or not title or not secret:
                raise ValueError("Title, positive price, and number/details are required.")
            iid = await db.add_inventory_item(
                title=title,
                country_code=cc,
                country_name=country_name,
                price_inr=price,
                spam_clean=spam_clean,
                has_2fa=has_2fa,
                is_premium=is_premium,
                secret_payload=secret,
            )
            await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Added manual item <code>#{iid}</code> — ₹{price:.2f}", admin_back_kb())
        except Exception as exc:
            await message.answer(f"{tg_emoji('cross')} Invalid item data: {html.escape(str(exc)[:120])}")

    # ---------- Promo codes ----------
    async def _promo_view() -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.fetch_all("SELECT code, amount, max_uses, used, active FROM promo_codes ORDER BY rowid DESC LIMIT 8")
        lines = [f"{tg_emoji('gift')} <b>PROMO CODES</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb_rows = []
        if not rows:
            lines.append("No codes yet.")
        for r in rows:
            st_em = tg_emoji("check") if r["active"] else tg_emoji("cross")
            lines.append(f"{st_em} <code>{r['code']}</code> · ₹{float(r['amount']):g} · {r['used']}/{r['max_uses'] or '∞'}")
            kb_rows.append(
                [
                    icon_button(
                        f"{'Disable' if r['active'] else 'Enable'} {r['code']}",
                        callback_data=f"promo_tgl_{r['code']}",
                        style="danger" if r["active"] else "success",
                        emoji_key="ban" if r["active"] else "check",
                    )
                ]
            )
        kb_rows.append([icon_button("Create Code", callback_data="promo_new", style="success", emoji_key="gift")])
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.callback_query(F.data.startswith("promo_"))
    async def cb_promo(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        await call.answer()
        if call.data == "promo_new":
            await state.set_state(AdminStates.promo_new)
            if call.message:
                await call.message.answer("Send: <code>CODE amount max_uses</code> (use <code>AUTO</code> for random code, <code>0</code> for unlimited):")
            return
        if call.data.startswith("promo_tgl_"):
            code = call.data.split("_", 2)[2]
            await db.execute("UPDATE promo_codes SET active = 1 - active WHERE code = ?", (code,))
        if call.message:
            text, kb = await _promo_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.message(AdminStates.promo_new)
    async def fsm_promo_new(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        p = (message.text or "").split()
        if len(p) != 3:
            await message.answer("Format: <code>CODE amount max_uses</code>")
            return
        code = (await db.generate_promo_code()) if p[0].upper() == "AUTO" else p[0].upper()
        try:
            amt, mx = float(p[1]), int(p[2])
            if amt <= 0 or mx < 0 or not re.fullmatch(r"[A-Z0-9]{3,20}", code):
                raise ValueError
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid promo code arguments.")
            return
        await db.execute("INSERT INTO promo_codes (code, amount, max_uses) VALUES (?,?,?)", (code, amt, mx))
        await _edit_admin_card(bot, None, message.chat.id, f"{tg_emoji('check')} Created promo code <code>{code}</code> · ₹{amt:g} · uses {mx or '∞'}", admin_back_kb())

    # ---------- GitHub Backup ----------
    async def _backup_view() -> tuple[str, InlineKeyboardMarkup]:
        tok, repo = await gh.get_cfg()
        auto = (await db.get_setting("backup_auto", "1")) != "0"
        masked = f"{tok[:4]}…{tok[-4:]}" if len(tok) > 10 else ("set" if tok else "—")
        cfg_ok = await gh.is_configured()
        status_str = f"{tg_emoji('check')} Configured" if cfg_ok else f"{tg_emoji('cross')} Not set"
        text = (
            f"{tg_emoji('shield')} <b>GITHUB PRIVATE BACKUP</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"Status: <b>{status_str}</b>\n"
            f"Repo: <code>{html.escape(repo or '—')}</code>\n"
            f"Token: <code>{html.escape(masked)}</code>\n"
            f"Auto: <b>{'ON' if auto else 'OFF'}</b>\n"
            f"Last OK: <code>{html.escape(await db.get_setting('bk_last_ok', '—'))}</code>\n"
            f"Result: {html.escape(await db.get_setting('bk_last_msg', '—'))}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    icon_button("Backup Now", callback_data="bk_now", style="success", emoji_key="shield"),
                    icon_button("Restore", callback_data="bk_restore", style="danger", emoji_key="bolt"),
                ],
                [
                    icon_button("Set Token", callback_data="bk_token", style="primary", emoji_key="idcard"),
                    icon_button("Set Repo", callback_data="bk_repo", style="primary", emoji_key="globe"),
                ],
                [
                    icon_button("Test", callback_data="bk_test", emoji_key="check"),
                    icon_button(f"Auto: {'ON' if auto else 'OFF'}", callback_data="bk_toggle", emoji_key="bolt"),
                ],
                [icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")],
            ]
        )
        return text, kb

    @router.callback_query(F.data.startswith("bk_"))
    async def cb_backup(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        act = call.data[3:]
        await call.answer()
        if not call.message:
            return
        if act == "now":
            async with premium_loader(
                bot,
                call.message.chat.id,
                "Running GitHub Backup",
                ("Hashing records...", "Committing encrypted snapshot..."),
                source_message=call.message,
                media_cache=media,
                media_key="admin_banner",
                media_url=await _admin_banner(),
            ) as loader:
                ok, msg = await gh.run_backup()
                await loader.finish(f"{tg_emoji('check') if ok else tg_emoji('cross')} {html.escape(msg)}", reply_markup=admin_back_kb())
        elif act == "test":
            try:
                br = await gh.test_connection()
                await call.message.answer(f"{tg_emoji('check')} Connected! Private branch: <code>{html.escape(br)}</code>")
            except GHError as exc:
                await call.message.answer(f"{tg_emoji('cross')} {html.escape(str(exc))}")
        elif act == "restore":
            async with premium_loader(
                bot,
                call.message.chat.id,
                "Restoring from GitHub",
                ("Downloading snapshot...", "Merging database tables..."),
                source_message=call.message,
                media_cache=media,
                media_key="admin_banner",
                media_url=await _admin_banner(),
            ) as loader:
                try:
                    st = await gh.restore()
                    await loader.finish(f"{tg_emoji('check')} Restored: {st['users']} users, {st['orders']} orders, {st['inventory']} manual items.", reply_markup=admin_back_kb())
                except Exception as exc:
                    await loader.finish(f"{tg_emoji('cross')} Restore failed: {html.escape(str(exc)[:180])}", reply_markup=admin_back_kb())
        elif act == "toggle":
            cur = await db.get_setting("backup_auto", "1")
            await db.set_setting("backup_auto", "0" if cur != "0" else "1")
            text, kb = await _backup_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "token":
            await state.set_state(AdminStates.gh_token)
            await call.message.answer("Send your GitHub fine-grained token (encrypted with Fernet, message deleted):")
        elif act == "repo":
            await state.set_state(AdminStates.gh_repo)
            await call.message.answer("Send PRIVATE repo as <code>username/repo</code>:")

    @router.message(AdminStates.gh_token)
    async def fsm_gh_token(message: Message, state: FSMContext) -> None:
        await state.clear()
        tok = (message.text or "").strip()
        with contextlib.suppress(Exception):
            await message.delete()
        if len(tok) < 16 or " " in tok:
            await message.answer(f"{tg_emoji('cross')} Invalid token format.")
            return
        await db.set_secret_setting("gh_token", tok)
        await message.answer(f"{tg_emoji('check')} GitHub token encrypted and saved.")

    @router.message(AdminStates.gh_repo)
    async def fsm_gh_repo(message: Message, state: FSMContext) -> None:
        await state.clear()
        repo = re.sub(r"^https?://github\.com/", "", (message.text or "").strip()).removesuffix(".git").strip("/")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            await message.answer("Format must be <code>username/repo</code>")
            return
        await db.set_setting("gh_repo", repo)
        await message.answer(f"{tg_emoji('check')} Saved repo: <code>{html.escape(repo)}</code>")

    # ---------- Media Cache Inspector ----------
    async def _media_cache_view() -> tuple[str, InlineKeyboardMarkup]:
        rows = await db.fetch_all("SELECT cache_key, source_url, file_id, updated_at FROM media_cache ORDER BY cache_key")
        lines = [f"{tg_emoji('sparkle')} <b>MEDIA CACHE INSPECTOR</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb_rows = []
        if not rows:
            lines.append("No cached Telegram file_ids yet.")
        else:
            for r in rows:
                k = str(r["cache_key"])
                lines.append(
                    f"{tg_emoji('check')} <b>{html.escape(k)}</b> · <code>{html.escape(str(r['source_url'])[:32])}</code>"
                )
                kb_rows.append(
                    [icon_button(f"Clear {k}", callback_data=f"mcache_del_{k}", style="danger", emoji_key="trash")]
                )
        kb_rows.append(
            [
                icon_button("Clear All Cache", callback_data="admin_clear_media", style="danger", emoji_key="trash"),
                icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown"),
            ]
        )
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.callback_query(F.data.startswith("mcache_del_"))
    async def cb_mcache_del(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        key = call.data[len("mcache_del_") :]
        await media.invalidate(key)
        await call.answer(f"Cleared {key} cache")
        if call.message:
            text, kb = await _media_cache_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    # ---------- LZT Market & Provider API Diagnostics ----------
    async def _lzt_api_view(bot: Bot, target: Message) -> None:
        async with premium_loader(
            bot,
            target.chat.id,
            "Testing LZT Market & Provider APIs",
            ("Probing status.lolz.live...", "Querying prod-api.lzt.market/me & /telegram..."),
            source_message=target,
            media_cache=media,
            media_key="admin_banner",
            media_url=await _admin_banner(),
        ) as loader:
            lzt_up_task = lzt.get_uptime_status(force=True)
            lzt_me_task = lzt.get_me()
            lzt_tg_task = lzt.search_telegram(order_by="price_to_up", page=1, force=True)
            s1_bal_txt = "Not configured"
            if sms.configured:
                try:
                    bal = await sms.get_balance()
                    s1_bal_txt = f"${bal:.2f}"
                except Exception as exc:
                    s1_bal_txt = f"Err: {str(exc)[:28]}"

            lzt_up, lzt_me, lzt_tg = await asyncio.gather(lzt_up_task, lzt_me_task, lzt_tg_task)
            lzt_status_txt = f"{len(lzt_up.get('monitors', []))} monitors OK" if lzt_up.get("ok") else "Unreachable"
            lzt_auth_txt = "OK" if lzt_me.get("ok") else f"HTTP {lzt_me.get('status')} ({str(lzt_me.get('error', ''))[:26]})"
            tg_cnt = int((lzt_tg.get("data") or {}).get("totalItems") or 0) if lzt_tg.get("ok") else 0
            lzt_tg_txt = f"{tg_cnt:,} listings" if lzt_tg.get("ok") else f"HTTP {lzt_tg.get('status')}"

            lines = [
                f"{tg_emoji('globe')} <b>MARKET (LZT) API DIAGNOSTICS</b>",
                "━━━━━━━━━━━━━━━━━━━━",
                f"{tg_emoji('check')} <b>Uptime Page:</b> <code>{html.escape(lzt_status_txt)}</code>",
                f"{tg_emoji('shield')} <b>LZT Auth (/me):</b> <code>{html.escape(lzt_auth_txt)}</code>",
                f"{tg_emoji('fire')} <b>TG Catalog (price_to_up):</b> <code>{html.escape(lzt_tg_txt)}</code>",
                f"{tg_emoji('phone')} <b>Any OTP Balance:</b> <code>{html.escape(s1_bal_txt)}</code>\n\n"
                f"<i>Get a Market API token at: https://lolz.team/account/api</i>",
            ]
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button("Update LZT Token", callback_data="lzt_set_token", style="danger", emoji_key="idcard"),
                        icon_button("Toggle SSL", callback_data="lzt_tgl_ssl", style="primary", emoji_key="shield"),
                    ],
                    [
                        icon_button("Update Tiger SMS Key", callback_data="sms_set_key", style="danger", emoji_key="phone"),
                    ],
                    [icon_button("Open API Keys Page", url="https://lolz.team/account/api", style="primary", emoji_key="globe")],
                    [
                        icon_button("Re-Test API", callback_data="admin_lzt_api", style="success", emoji_key="check"),
                        icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown"),
                    ],
                ]
            )
            await loader.finish("\n".join(lines), reply_markup=kb)

    async def _render_rates_view(bot: Bot, target: Message) -> None:
        usd_rate = await db.get_usd_to_inr()
        rub_rate = await db.get_rub_to_inr()
        lzt_pct = await db.get_lzt_margin_pct()
        s1_margin = await db.get_margin()
        lines = [
            f"{tg_emoji('fx')} <b>RATES & PRICING MARGINS</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"{tg_emoji('card')} <b>USD → INR:</b> <code>₹{usd_rate:g}</code>",
            f"{tg_emoji('fire')} <b>RUB → INR (LZT):</b> <code>₹{rub_rate:g}</code>",
            f"{tg_emoji('stats')} <b>Market (LZT) Markup:</b> <code>+{lzt_pct:g}%</code>",
            f"{tg_emoji('phone')} <b>Any OTP Margin:</b> <code>+₹{s1_margin:g}</code>\n",
            "<i>Tap any button below to update conversion or markup values live.</i>",
        ]
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [icon_button("Edit USD→INR", callback_data="set_usd_to_inr", style="primary", emoji_key="fx"), icon_button("Edit RUB→INR", callback_data="set_rub_to_inr", style="primary", emoji_key="fire")],
                [icon_button("Edit Market %", callback_data="set_lzt_margin_pct", style="success", emoji_key="stats"), icon_button("Edit Any OTP ₹", callback_data="set_margin", style="success", emoji_key="money")],
                [icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")],
            ]
        )
        await _edit_admin_card(bot, target, target.chat.id, "\n".join(lines), kb)

    # ---------- Upgraded Broadcast Wizard ----------
    async def _audience_count(aud: str) -> tuple[str, list[int]]:
        if aud == "funded":
            rows = await db.fetch_all(
                "SELECT user_id FROM users WHERE (banned = 0 OR banned IS NULL) AND balance > 0"
            )
            return "Funded Wallets (>₹0)", [int(r["user_id"]) for r in rows]
        if aud == "recent7d":
            rows = await db.fetch_all(
                "SELECT user_id FROM users WHERE (banned = 0 OR banned IS NULL) AND last_seen >= datetime('now', '-7 days')"
            )
            return "Active Last 7 Days", [int(r["user_id"]) for r in rows]
        rows = await db.fetch_all("SELECT user_id FROM users WHERE banned = 0 OR banned IS NULL")
        return "All Active Users", [int(r["user_id"]) for r in rows]

    async def _render_broadcast_wizard(
        bot: Bot, target: Message | None, chat_id: int, aud: str, pin_msg: bool
    ) -> None:
        aud_label, ids = await _audience_count(aud)
        text = (
            f"{tg_emoji('fire')} <b>BROADCAST WIZARD</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} Audience: <b>{aud_label}</b> (<code>{len(ids)}</code> users)\n"
            f"{tg_emoji('bolt')} Pin Sent Message: <b>{'ON' if pin_msg else 'OFF'}</b>\n\n"
            f"Select audience below, then tap <b>Compose Message</b> (supports Text, Photo, Video, Files, or Forward):"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    icon_button("All Active", callback_data="bcast_aud:all", style="success" if aud == "all" else "primary", emoji_key="user"),
                    icon_button("Balance > ₹0", callback_data="bcast_aud:funded", style="success" if aud == "funded" else "primary", emoji_key="money"),
                    icon_button("Active 7d", callback_data="bcast_aud:recent7d", style="success" if aud == "recent7d" else "primary", emoji_key="bolt"),
                ],
                [
                    icon_button(f"Pin: {'ON' if pin_msg else 'OFF'}", callback_data="bcast_pin", style="success" if pin_msg else "primary", emoji_key="sparkle"),
                    icon_button("Compose Message", callback_data="bcast_compose", style="success", emoji_key="fire"),
                ],
                [icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")],
            ]
        )
        await _edit_admin_card(bot, target, chat_id, text, kb)

    @router.callback_query(F.data.startswith("bcast_"))
    async def cb_broadcast_wizard(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        data = await state.get_data()
        aud = str(data.get("bcast_aud", "all"))
        pin_msg = bool(data.get("bcast_pin", False))
        act = call.data[6:]
        if act.startswith("aud:"):
            aud = act.split(":", 1)[1]
            await state.update_data(bcast_aud=aud)
            await call.answer(f"Audience set: {aud}")
            if call.message:
                await _render_broadcast_wizard(bot, call.message, call.message.chat.id, aud, pin_msg)
            return
        if act == "pin":
            pin_msg = not pin_msg
            await state.update_data(bcast_pin=pin_msg)
            await call.answer(f"Pin: {'ON' if pin_msg else 'OFF'}")
            if call.message:
                await _render_broadcast_wizard(bot, call.message, call.message.chat.id, aud, pin_msg)
            return
        if act == "compose":
            await state.set_state(AdminStates.broadcast_msg)
            await state.update_data(bcast_aud=aud, bcast_pin=pin_msg)
            await call.answer()
            if call.message:
                await call.message.answer(
                    f"{tg_emoji('fire')} Send the message, photo, video, or forwarded post to preview before broadcasting (or /cancel):"
                )
            return
        if act == "go":
            from_chat = data.get("bcast_from_chat")
            msg_id = data.get("bcast_msg_id")
            if not from_chat or not msg_id:
                await call.answer("No message composed yet.", show_alert=True)
                return
            await state.clear()
            await call.answer("Broadcast started!")
            aud_label, ids = await _audience_count(aud)
            total = len(ids)
            status_msg = call.message
            ok = fail = 0
            for idx, uid in enumerate(ids, start=1):
                try:
                    sent = await bot.copy_message(chat_id=uid, from_chat_id=int(from_chat), message_id=int(msg_id))
                    ok += 1
                    if pin_msg:
                        with contextlib.suppress(Exception):
                            await bot.pin_chat_message(chat_id=uid, message_id=sent.message_id, disable_notification=True)
                except Exception:
                    fail += 1
                if status_msg and (idx % 10 == 0 or idx == total):
                    pct = int((idx / max(1, total)) * 100)
                    await _edit_admin_card(
                        bot,
                        status_msg,
                        status_msg.chat.id,
                        f"{tg_emoji('fire')} <b>BROADCAST IN PROGRESS</b>\n"
                        f"Audience: <b>{aud_label}</b>\n"
                        f"Progress: <b>{idx}/{total}</b> (<code>{pct}%</code>)\n"
                        f"{tg_emoji('check')} Delivered: <b>{ok}</b> · {tg_emoji('cross')} Failed: <b>{fail}</b>",
                    )
                await asyncio.sleep(0.05)
            await _edit_admin_card(
                bot,
                status_msg,
                call.message.chat.id if call.message else call.from_user.id,
                f"{tg_emoji('check')} <b>BROADCAST COMPLETE</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"Audience: <b>{aud_label}</b> ({total} users)\n"
                f"Pinned: <b>{'Yes' if pin_msg else 'No'}</b>\n"
                f"{tg_emoji('check')} Delivered: <b>{ok}</b> · {tg_emoji('cross')} Failed: <b>{fail}</b>",
                admin_back_kb(),
            )

    @router.message(AdminStates.broadcast_msg)
    async def fsm_broadcast_preview(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        if (message.text or "").strip().lower() == "/cancel":
            await state.clear()
            await message.answer("Broadcast cancelled.")
            return
        data = await state.get_data()
        aud = str(data.get("bcast_aud", "all"))
        pin_msg = bool(data.get("bcast_pin", False))
        aud_label, ids = await _audience_count(aud)
        await state.update_data(
            bcast_from_chat=message.chat.id,
            bcast_msg_id=message.message_id,
            bcast_aud=aud,
            bcast_pin=pin_msg,
        )
        await state.set_state(None)
        preview = (message.text or message.caption or "[Media / Attachment]")[:180]
        await _edit_admin_card(
            bot,
            None,
            message.chat.id,
            f"{tg_emoji('sparkle')} <b>BROADCAST PREVIEW & CONFIRM</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} Audience: <b>{aud_label}</b> (<b>{len(ids)}</b> recipients)\n"
            f"{tg_emoji('bolt')} Pin: <b>{'ON' if pin_msg else 'OFF'}</b>\n"
            f"<blockquote>{html.escape(preview)}</blockquote>\n"
            f"Tap <b>Confirm & Send Now</b> to start delivery:",
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button(f"Confirm & Send ({len(ids)} users)", callback_data="bcast_go", style="success", emoji_key="fire")],
                    [icon_button("Edit Settings", callback_data="admin_broadcast", style="primary", emoji_key="bolt")],
                    [icon_button("Cancel", callback_data="admin_back", style="danger", emoji_key="cross")],
                ]
            ),
        )

    # ---------- Main admin dispatcher ----------
    @router.callback_query(F.data.startswith("admin_"))
    async def cb_admin(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            await call.answer("Access Denied", show_alert=True)
            return
        act = call.data.split("_", 1)[1]
        if act != "broadcast":
            await state.clear()
        await call.answer()
        if not call.message:
            return
        if act == "back":
            await _render_home(bot, call.message.chat.id, edit_msg=call.message)
        elif act == "maint":
            cur = await db.get_setting("maintenance", "0")
            await db.set_setting("maintenance", "0" if cur == "1" else "1")
            await _render_home(bot, call.message.chat.id, edit_msg=call.message)
        elif act == "users":
            text, kb = await _users_list_view(0)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "lookup":
            await state.set_state(AdminStates.lookup_user)
            await call.message.answer(f"{tg_emoji('uid')} Send User ID, @username, or part of Full Name (or /cancel):")
        elif act == "order_lookup":
            await state.set_state(AdminStates.lookup_order)
            await call.message.answer(f"{tg_emoji('idcard')} Send numeric Order ID to inspect / decrypt / refund (or /cancel):")
        elif act == "deposits":
            text, kb = await _deposits_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "dep_history":
            text, kb = await _deposit_history_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "pending":
            text, kb = await _pending_orders_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "backup":
            text, kb = await _backup_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "rates":
            await _render_rates_view(bot, call.message)
        elif act == "lzt_api":
            await _lzt_api_view(bot, call.message)
        elif act == "clear_sms_cache":
            sms.clear_cache()
            await _lzt_api_view(bot, call.message)
        elif act == "media_cache":
            text, kb = await _media_cache_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "report":
            await _edit_admin_card(bot, call.message, call.message.chat.id, await db.build_daily_report(ist_date()), admin_back_kb())
        elif act == "logs":
            rows = await db.fetch_all("SELECT level, source, detail, timestamp FROM safety_logs ORDER BY id DESC LIMIT 12")
            body = "\n".join(f"[{r['level']}] {r['source']}: {html.escape(str(r['detail'])[:60])}" for r in rows) or "No events logged."
            await _edit_admin_card(bot, call.message, call.message.chat.id, f"{tg_emoji('warn')} <b>SAFETY LOGS</b>\n<blockquote expandable>{body}</blockquote>", admin_back_kb())
        elif act == "orders":
            rows = await db.fetch_all("SELECT order_id, user_id, server, phone, cost, status FROM orders ORDER BY order_id DESC LIMIT 12")
            srv_map = {"lzt": "MARKET", "s1": "ANY OTP", "s2": "MANUAL"}
            order_lines = []
            for r in rows:
                stag = srv_map.get(str(r["server"]), str(r["server"]).upper())
                target_str = f"+{r['phone']}" if r["server"] == "s1" else str(r["phone"])
                order_lines.append(
                    f"#{r['order_id']} [{stag}] · <code>{r['user_id']}</code> · {html.escape(target_str)} · ₹{float(r['cost']):.2f} · {r['status']}"
                )
            body = "\n".join(order_lines) or "No orders yet."
            await _edit_admin_card(
                bot,
                call.message,
                call.message.chat.id,
                f"{tg_emoji('box')} <b>RECENT ORDERS</b>\n<blockquote expandable>{body}</blockquote>",
                admin_back_kb(),
            )
        elif act == "stats":
            users = int((await db.fetch_one("SELECT COUNT(*) c FROM users"))["c"])
            banned = int((await db.fetch_one("SELECT COUNT(*) c FROM users WHERE banned=1"))["c"])
            cnt_lzt = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE server='lzt'"))["c"])
            cnt_s1 = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE server='s1'"))["c"])
            cnt_s2 = int((await db.fetch_one("SELECT COUNT(*) c FROM orders WHERE server='s2'"))["c"])
            man_avail = int((await db.fetch_one("SELECT COUNT(*) c FROM inventory_items WHERE status='AVAILABLE'"))["c"])
            rev = float((await db.fetch_one("SELECT COALESCE(SUM(cost),0) s FROM orders WHERE status='COMPLETED'"))["s"])
            deps = float((await db.fetch_one("SELECT COALESCE(SUM(amount),0) s FROM transactions WHERE type = 'DEPOSIT'"))["s"])
            bals = float((await db.fetch_one("SELECT COALESCE(SUM(balance),0) s FROM users"))["s"])
            text = (
                f"{tg_emoji('stats')} <b>STORE STATISTICS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                f"{tg_emoji('user')} Users: <b>{users}</b> ({tg_emoji('ban')} {banned} banned)\n"
                f"{tg_emoji('box')} Orders: <b>{cnt_lzt}</b> Market · <b>{cnt_s1}</b> Any OTP · <b>{cnt_s2}</b> Manual\n"
                f"{tg_emoji('bag')} Manual Stock Avail: <b>{man_avail}</b>\n"
                f"{tg_emoji('money')} Completed Revenue: <b>₹{rev:.2f}</b>\n"
                f"{tg_emoji('card')} Total Deposits: <b>₹{deps:.2f}</b>\n"
                f"{tg_emoji('coin')} User Wallet Liability: <b>₹{bals:.2f}</b>"
            )
            stats_kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button("Today's Report", callback_data="admin_report", style="success", emoji_key="calendar"),
                        icon_button("Recent Orders", callback_data="admin_orders", style="primary", emoji_key="box"),
                    ],
                    [icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")],
                ]
            )
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, stats_kb)
        elif act == "provider":
            async with premium_loader(
                bot,
                call.message.chat.id,
                "Checking SMS Provider Balance",
                ("Querying Tiger-SMS API...",),
                source_message=call.message,
                media_cache=media,
                media_key="admin_banner",
                media_url=await _admin_banner(),
            ) as loader:
                try:
                    bal = await sms.get_balance()
                    rate = await db.get_usd_to_inr()
                    await loader.finish(
                        f"{tg_emoji('bolt')} <b>PROVIDER BALANCE</b>\n━━━━━━━━━━━━━━━━━━━━\n"
                        f"{tg_emoji('coin')} <b>${bal:.2f}</b> ≈ <b>₹{bal * rate:.2f}</b>",
                        reply_markup=admin_back_kb(),
                    )
                except Exception as exc:
                    await loader.finish(f"{tg_emoji('cross')} {html.escape(str(exc)[:180])}", reply_markup=admin_back_kb())
        elif act == "broadcast":
            data = await state.get_data()
            await _render_broadcast_wizard(
                bot,
                call.message,
                call.message.chat.id,
                str(data.get("bcast_aud", "all")),
                bool(data.get("bcast_pin", False)),
            )
        elif act == "admins":
            ids = sorted(await db.admin_ids())
            text = f"{tg_emoji('crown')} <b>ADMINS</b>\n" + "\n".join(f"• <code>{i}</code>" for i in ids)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        icon_button("Add Admin", callback_data="admin_addadmin", style="success", emoji_key="check"),
                        icon_button("Remove Admin", callback_data="admin_rmadmin", style="danger", emoji_key="ban"),
                    ],
                    [icon_button("Admin Menu", callback_data="admin_back", emoji_key="crown")],
                ]
            )
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "addadmin":
            await state.set_state(AdminStates.add_admin_id)
            await call.message.answer("Enter numeric Telegram User ID to grant admin access:")
        elif act == "rmadmin":
            await state.set_state(AdminStates.rm_admin_id)
            await call.message.answer("Enter numeric Admin ID to revoke:")
        elif act == "fj":
            text, kb = await _fj_view(bot)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "settings":
            await _render_settings_view(bot, call.message)

    # ---------- Dedicated Force Join Manager ----------
    async def _fj_lists() -> tuple[bool, list[str], list[str]]:
        enabled = (await db.get_setting("fj_enabled", "0")) == "1"
        raw_ch = await db.get_setting("fj_channels", "")
        raw_lk = await db.get_setting("fj_links", "")
        chats = [c.strip() for c in raw_ch.split(",") if c.strip()]
        links = [l.strip() for l in raw_lk.split(",") if l.strip()]
        return enabled, chats, links

    async def _fj_view(bot: Bot, test_bot_admin: bool = False) -> tuple[str, InlineKeyboardMarkup]:
        enabled, chats, links = await _fj_lists()
        me_id = None
        if test_bot_admin:
            with contextlib.suppress(Exception):
                me_id = (await bot.get_me()).id
        lines = [
            f"{tg_emoji('shield')} <b>FORCE JOIN MANAGER</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Status: <b>{'ON' if (enabled and chats) else ('ON (no channels)' if enabled else 'OFF')}</b> · Channels: <b>{len(chats)}</b>\n",
        ]
        kb_rows = []
        if not chats:
            lines.append("<i>No force-join channels added yet. Tap <b>Add Channel</b> below.</i>")
        else:
            for idx, ch in enumerate(chats):
                lk = links[idx] if idx < len(links) else (f"https://t.me/{ch.lstrip('@')}" if ch.startswith("@") else "https://t.me/")
                status_tag = ""
                if test_bot_admin and me_id is not None:
                    try:
                        m = await bot.get_chat_member(chat_id=ch, user_id=me_id)
                        status_tag = f" · {tg_emoji('check')} Bot {m.status}" if m.status in ("administrator", "creator") else f" · {tg_emoji('warn')} Bot NOT admin ({m.status})"
                    except Exception as exc:
                        status_tag = f" · {tg_emoji('cross')} {html.escape(str(exc)[:36])}"
                lines.append(f"{idx + 1}. <code>{html.escape(ch)}</code>\n   {html.escape(lk)}{status_tag}")
                kb_rows.append([icon_button(f"Remove {ch[:24]}", callback_data=f"fj_rm_{idx}", style="danger", emoji_key="trash")])
        kb_rows.append(
            [
                icon_button("Add Channel", callback_data="fj_add", style="success", emoji_key="sparkle"),
                icon_button(
                    f"Turn {'OFF' if enabled else 'ON'}",
                    callback_data="fj_toggle",
                    style="danger" if enabled else "success",
                    emoji_key="ban" if enabled else "check",
                ),
            ]
        )
        if chats:
            kb_rows.append(
                [
                    icon_button("Test Bot Admin", callback_data="fj_test", style="primary", emoji_key="check"),
                    icon_button("Clear All", callback_data="fj_clear", style="danger", emoji_key="trash"),
                ]
            )
        kb_rows.append([icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)

    @router.callback_query(F.data.startswith("fj_"))
    async def cb_fj_manager(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        act = call.data[3:]
        await call.answer()
        if not call.message:
            return
        enabled, chats, links = await _fj_lists()
        if act == "toggle":
            await db.set_setting("fj_enabled", "0" if enabled else "1")
            text, kb = await _fj_view(bot)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "test":
            text, kb = await _fj_view(bot, test_bot_admin=True)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "clear":
            await db.set_setting("fj_channels", "")
            await db.set_setting("fj_links", "")
            await db.set_setting("fj_enabled", "0")
            text, kb = await _fj_view(bot)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act.startswith("rm_"):
            idx = _safe_int(act[3:])
            if idx is not None and 0 <= idx < len(chats):
                chats.pop(idx)
                if idx < len(links):
                    links.pop(idx)
                await db.set_setting("fj_channels", ",".join(chats))
                await db.set_setting("fj_links", ",".join(links))
                if not chats:
                    await db.set_setting("fj_enabled", "0")
            text, kb = await _fj_view(bot)
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)
        elif act == "add":
            await state.set_state(AdminStates.fj_add_channel)
            await call.message.answer(
                f"{tg_emoji('shield')} <b>Add Force Join Channel</b>\n"
                "Make sure the bot is an <b>Admin</b> in the channel first.\n\n"
                "Send: <code>@channel</code>\n"
                "or private: <code>-1001234567890 | https://t.me/+InviteLink</code>\n"
                "Send /cancel to abort."
            )

    @router.message(AdminStates.fj_add_channel)
    async def fsm_fj_add_channel(message: Message, state: FSMContext, bot: Bot) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        await state.clear()
        raw = (message.text or "").strip()
        if not raw:
            await message.answer(f"{tg_emoji('cross')} Empty input.")
            return
        if "|" in raw:
            ch_part, lk_part = [p.strip() for p in raw.split("|", 1)]
        else:
            ch_part = raw.split()[0].strip()
            lk_part = f"https://t.me/{ch_part.lstrip('@')}" if ch_part.startswith("@") else ""
        if not (ch_part.startswith("@") or ch_part.lstrip("-").isdigit()):
            await message.answer(f"{tg_emoji('cross')} Channel must be <code>@username</code> or numeric <code>-100...</code> ID.")
            return
        if not lk_part:
            await message.answer(f"{tg_emoji('cross')} For numeric IDs, include invite link: <code>-100... | https://t.me/+...</code>")
            return
        _, chats, links = await _fj_lists()
        while len(links) < len(chats):
            c = chats[len(links)]
            links.append(f"https://t.me/{c.lstrip('@')}" if c.startswith("@") else "https://t.me/")
        chats.append(ch_part)
        links.append(lk_part)
        await db.set_setting("fj_channels", ",".join(chats))
        await db.set_setting("fj_links", ",".join(links))
        await db.set_setting("fj_enabled", "1")
        text, kb = await _fj_view(bot, test_bot_admin=True)
        await _edit_admin_card(bot, None, message.chat.id, text, kb)

    async def _render_settings_view(bot: Bot, target: Message) -> None:
        dr_on = (await db.get_setting("daily_report", "1")) != "0"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [icon_button("QR 1 Photo/URL", callback_data="set_qr1", style="success", emoji_key="card"), icon_button("OTP Timeout", callback_data="set_otp_timeout", emoji_key="bolt")],
                [icon_button("Store Banner", callback_data="set_store_banner_url", emoji_key="sparkle"), icon_button("Admin Banner", callback_data="set_admin_banner_url", emoji_key="crown")],
                [icon_button("Min Deposit", callback_data="set_min_deposit", emoji_key="spent"), icon_button("Referral %", callback_data="set_ref_percent", emoji_key="gift")],
                [icon_button("Proof Channel", callback_data="set_proof_channel", emoji_key="check"), icon_button("Low Bal $", callback_data="set_low_balance_usd", emoji_key="warn")],
                [
                    icon_button(f"Daily Rep: {'ON' if dr_on else 'OFF'}", callback_data="tgl_daily_report", style="success" if dr_on else "danger", emoji_key="calendar"),
                    icon_button("LZT API URL", callback_data="set_lzt_api_url", emoji_key="globe"),
                ],
                [
                    icon_button("Media Cache", callback_data="admin_media_cache", style="primary", emoji_key="trash"),
                    icon_button("Safety Logs", callback_data="admin_logs", style="primary", emoji_key="warn"),
                ],
                [icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")],
            ]
        )
        await _edit_admin_card(
            bot,
            target,
            target.chat.id,
            f"{tg_emoji('diamond')} <b>STORE SETTINGS (QR 1 Only)</b>\n"
            "<i>Pricing rates live in <b>Rates & Margin</b>. Force Join and Market (LZT) have dedicated panels.</i>\n"
            "Tap any setting to update:",
            kb,
        )

    @router.callback_query(F.data == "admin_clear_media")
    async def cb_clear_media(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        await media.invalidate()
        await call.answer("Cached Telegram file_ids cleared! Next image send will re-sync once.", show_alert=True)
        if call.message:
            text, kb = await _media_cache_view()
            await _edit_admin_card(bot, call.message, call.message.chat.id, text, kb)

    @router.callback_query(F.data.startswith("tgl_"))
    async def cb_toggle_setting(call: CallbackQuery, bot: Bot) -> None:
        if not await _is_adm(call.from_user.id):
            return
        key = call.data[4:]
        default_v = "1" if key in ("daily_report", "lzt_ssl_verify") else "0"
        cur = await db.get_setting(key, default_v)
        await db.set_setting(key, "0" if cur == "1" else "1")
        await call.answer(f"{key} toggled")
        if call.message:
            await _render_settings_view(bot, call.message)

    @router.callback_query(F.data.startswith("set_"))
    async def cb_set_setting(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            return
        key = call.data[4:]
        await state.set_state(AdminStates.setting_value)
        await state.update_data(setting_key=key)
        await call.answer()
        if call.message:
            cur = await db.get_setting(key, "")
            if key == "qr1":
                disp = "Telegram photo file_id saved" if (cur and not cur.startswith(("http://", "https://"))) else (cur or "—")
                await call.message.answer(
                    f"Upload a new <b>QR 1 Photo</b> or send a direct image URL (<code>https://...</code>).\n"
                    f"Current: <code>{html.escape(disp)}</code>\n"
                    f"(Send <code>clear</code> to empty, or /cancel.)"
                )
            else:
                await call.message.answer(f"Send new value for <code>{key}</code>\nCurrent: <code>{html.escape(cur or '—')}</code>\n(Send <code>clear</code> to empty, or /cancel.)")

    @router.message(AdminStates.setting_value)
    async def fsm_setting_value(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        await state.clear()
        key = str(data["setting_key"])
        # Support uploading QR 1 photo directly as Telegram media
        if key == "qr1" and message.photo:
            val = message.photo[-1].file_id
            await db.set_setting("qr1", val)
            await media.invalidate("qr1")
            await message.answer(f"{tg_emoji('check')} Updated <code>qr1</code> using your uploaded QR photo!")
            return
        val = (message.text or "").strip()
        if val.lower() in ("clear", "none"):
            val = ""
        elif key == "qr1" and val and not val.startswith(("http://", "https://")):
            await message.answer(f"{tg_emoji('cross')} Send a QR 1 photo, a valid <code>https://</code> image URL, or <code>clear</code>.")
            return
        elif key in ("margin", "usd_to_inr", "rub_to_inr", "lzt_margin_pct", "ref_percent", "min_deposit", "low_balance_usd"):
            try:
                num = float(val.replace(",", ""))
                if not math.isfinite(num) or num < 0:
                    raise ValueError
                if key == "ref_percent" and num > 50:
                    raise ValueError
                if key in ("usd_to_inr", "rub_to_inr") and num <= 0:
                    raise ValueError
            except ValueError:
                await message.answer(f"{tg_emoji('cross')} Invalid number for <code>{key}</code>.")
                return
        elif key == "otp_timeout":
            try:
                iv = int(val)
                if not (2 <= iv <= 60):
                    raise ValueError
            except ValueError:
                await message.answer(f"{tg_emoji('cross')} OTP timeout must be a whole number between 2 and 60 minutes.")
                return
        await db.set_setting(key, val)
        media_map = {
            "qr1": "qr1",
            "store_banner_url": "store_banner",
            "admin_banner_url": "admin_banner",
        }
        if key in media_map:
            await media.invalidate(media_map[key], url=val or None)
        await message.answer(f"{tg_emoji('check')} Updated <code>{key}</code> → <code>{html.escape(val or '—')}</code>")

    @router.message(AdminStates.lookup_user)
    async def fsm_lookup(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        q = (message.text or "").strip()
        if q.lstrip("-").isdigit():
            row = await db.get_user(int(q))
        else:
            row = await db.fetch_one(
                "SELECT * FROM users WHERE LOWER(username) = ? OR LOWER(full_name) LIKE ? LIMIT 1",
                (q.lstrip("@").lower(), f"%{q.lower()}%"),
            )
        if not row:
            await message.answer(f"{tg_emoji('cross')} User not found.")
            return
        text, kb = await _user_profile_view(int(row["user_id"]))
        if text:
            await _edit_admin_card(bot, None, message.chat.id, text, kb)

    @router.message(AdminStates.add_admin_id)
    async def fsm_add_admin(message: Message, state: FSMContext) -> None:
        await state.clear()
        try:
            uid = int((message.text or "").strip())
            await db.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (uid,))
            await message.answer(f"{tg_emoji('check')} Added admin <code>{uid}</code>")
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid numeric ID.")

    @router.message(AdminStates.rm_admin_id)
    async def fsm_rm_admin(message: Message, state: FSMContext) -> None:
        await state.clear()
        try:
            uid = int((message.text or "").strip())
            if uid in settings.admin_ids:
                await message.answer(f"{tg_emoji('warn')} Cannot remove root env ADMIN_IDS owner.")
                return
            await db.execute("DELETE FROM admins WHERE user_id = ?", (uid,))
            await message.answer(f"{tg_emoji('check')} Removed admin <code>{uid}</code>")
        except ValueError:
            await message.answer(f"{tg_emoji('cross')} Invalid numeric ID.")


    @router.callback_query(F.data == "sms_set_key")
    async def cb_sms_set_key(call: CallbackQuery, state: FSMContext) -> None:
        if not await _is_adm(call.from_user.id):
            await call.answer("Admins only.", show_alert=True)
            return
        await state.set_state(AdminStates.sms_key)
        await call.answer()
        if call.message:
            # show masked current key status
            cur = (await db.get_sms_api_key()).strip()
            status = f"set ({cur[:4]}…{cur[-4:]})" if len(cur) >= 8 else ("set" if cur else "not set")
            await call.message.answer(
                f"{tg_emoji('phone')} <b>Update Tiger SMS API Key</b>\n"
                f"Current: <code>{status}</code>\n\n"
                f"Get key from: https://tiger-sms.com\n"
                f"Send the API key below (encrypted, message auto-deleted, or /cancel):"
            )

    @router.message(AdminStates.sms_key)
    async def fsm_sms_set_key(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await _is_adm(message.from_user.id):
            return
        await state.clear()
        key = (message.text or "").strip()
        try:
            await message.delete()
        except Exception:
            pass
        if len(key) < 10 or " " in key:
            await message.answer(
                f"{tg_emoji('cross')} Invalid API key format.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")]]
                ),
            )
            return
        await db.set_secret_setting("sms_api_key", key)
        sms.api_key = key
        sms.price_cache.clear()
        sms.country_cache.clear()
        # quick balance test
        bal_txt = "—"
        try:
            bal = await sms.get_balance()
            bal_txt = f"${bal:.2f}"
        except Exception as exc:
            bal_txt = f"Err: {str(exc)[:40]}"
        await message.answer(
            f"{tg_emoji('check')} <b>Tiger SMS Key Updated!</b>\n"
            f"Balance check: <code>{html.escape(bal_txt)}</code>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button("Re-Test API", callback_data="admin_lzt_api", style="success", emoji_key="check")],
                    [icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")],
                ]
            ),
        )


    return router
