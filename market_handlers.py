"""LZT Market API Server 2 router (prod-api.lzt.market /telegram?order_by=price_to_up, fast-buy, login codes, reset)."""

from __future__ import annotations

import html
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot_api_extensions import MediaCacheManager, icon_button, premium_loader, safe_edit_message
from config import Settings, country_emoji_id, country_name_from_iso, flag_emoji, iso_from_name, tg_emoji, tg_flag_emoji
from database import Database
from handlers import guard_access, post_account_proof
from providers import LztMarketClient


class LztMarketStates(StatesGroup):
    search_title = State()
    set_token = State()


_lzt_buying_users: set[int] = set()


def _safe_int(raw: str | None) -> int | None:
    try:
        return int((raw or "").strip())
    except (ValueError, TypeError):
        return None


def _short_country_label(name: str, iso: str) -> str:
    clean = (name or "").strip()
    if not clean:
        return iso or "Global"
    if len(clean) <= 13:
        return clean
    abbrevs = {
        "United Kingdom": "UK",
        "United States": "USA",
        "South Africa": "S. Africa",
        "Saudi Arabia": "Saudi",
        "New Zealand": "N. Zealand",
        "Dominican Republic": "Dominican",
        "Czech Republic": "Czechia",
        "Central African Republic": "C. Africa",
    }
    if clean in abbrevs:
        return abbrevs[clean]
    return clean[:12].rstrip() + "."


def _map_filters_to_lzt(filters: dict[str, str]) -> dict[str, str | None]:
    sort_map = {
        "cheapest": "price_to_up",
        "expensive": "price_to_down",
        "newest": "pdate_to_down",
    }
    spam_val = "no" if filters.get("spam") == "clean" else None
    pwd_val = "no" if filters.get("password") == "no_2fa" else ("yes" if filters.get("password") == "with_2fa" else None)
    prem_val = "no" if filters.get("premium") == "non_prem" else ("yes" if filters.get("premium") == "prem" else None)
    raw_origin = (filters.get("origin") or "any").strip().lower()
    origin_val = raw_origin if raw_origin in ("autoreg", "resale", "personal", "stealer", "phishing", "brute") else None
    raw_dc = (filters.get("dc") or "any").strip().lower()
    dc_val = raw_dc if raw_dc.startswith("dc") and raw_dc[2:].isdigit() else None
    return {
        "order_by": sort_map.get(filters.get("sort_order", "cheapest"), "price_to_up"),
        "spam": spam_val,
        "password": pwd_val,
        "premium": prem_val,
        "origin": origin_val,
        "dc_id": dc_val,
    }


def build_market_router(
    db: Database,
    lzt: LztMarketClient,
    media: MediaCacheManager,
    settings: Settings,
) -> Router:
    router = Router(name="lzt_market_router")

    async def _banner() -> str:
        return (await db.get_setting("store_banner_url", settings.store_banner_url)).strip()

    async def _edit_card(
        bot: Bot,
        target: Message | None,
        chat_id: int,
        text: str,
        kb: InlineKeyboardMarkup,
    ) -> Message:
        return await safe_edit_message(
            bot,
            target,
            text,
            reply_markup=kb,
            chat_id=chat_id,
            media_cache=media,
            media_key="store_banner",
            media_url=await _banner(),
        )

    def _back_kb(is_adm: bool = False) -> InlineKeyboardMarkup:
        rows = []
        if is_adm:
            rows.append([icon_button("Update LZT Token", callback_data="lzt_set_token", style="primary", emoji_key="idcard")])
        rows.append(
            [
                icon_button("Retry TG Catalog", callback_data="lzt_tg:1", style="success", emoji_key="fire"),
                icon_button("Local Stock", callback_data="s2_browse:0", style="primary", emoji_key="box"),
            ]
        )
        rows.append(
            [
                icon_button("Store", callback_data="buy_accounts", emoji_key="bag"),
                icon_button("Main Menu", callback_data="back_main", emoji_key="diamond"),
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _format_api_error(res: dict[str, Any], action: str, is_adm: bool) -> tuple[str, InlineKeyboardMarkup]:
        status = res.get("status", 0)
        err = html.escape(str(res.get("error") or "Unknown API error")[:160])
        hint = ""
        if status == 401:
            hint = (
                "\n\n<i>LZT Market returned HTTP 401 (Invalid or expired token). "
                "Generate a Market-scoped token at https://lolz.team/account/api "
                "and update it in Admin → LZT Market API.</i>"
            )
        elif status == 403:
            hint = "\n\n<i>Service temporarily unavailable. Please try again later.</i>"
        elif status == 429:
            hint = "\n\n<i>High demand right now. Please retry in a few seconds.</i>"
        text = (
            f"{tg_emoji('warn')} <b>Telegram Store — {html.escape(action)}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Status: <code>HTTP {status}</code>\n"
            f"Response: <code>{err}</code>{hint}"
        )
        return text, _back_kb(is_adm)

    async def _pricing_params(uid: int) -> tuple[float, float, float, float]:
        rub_rate = await db.get_rub_to_inr()
        usd_rate = await db.get_usd_to_inr()
        margin_pct = await db.get_lzt_margin_pct()
        u = await db.get_user(uid)
        bal = float(u["balance"]) if u else 0.0
        return rub_rate, usd_rate, margin_pct, bal

    async def _render_tg_catalog(
        bot: Bot,
        chat_id: int,
        uid: int,
        page: int = 1,
        *,
        edit_msg: Message | None = None,
        title_query: str = "",
        country_iso: str = "",
        force_refresh: bool = False,
    ) -> None:
        is_adm = await db.is_admin(uid)
        filters = await db.get_filters(uid)
        lzt_params = _map_filters_to_lzt(filters)

        country_filter = (country_iso or "").upper().strip()
        title_filter = title_query
        if title_query and not country_filter:
            maybe_iso = title_query.upper() if len(title_query) == 2 and title_query.isalpha() else iso_from_name(title_query)
            if maybe_iso:
                country_filter = maybe_iso
                title_filter = ""

        is_multi_country = not country_filter and not title_filter
        page = max(1, page)

        async with premium_loader(
            bot,
            chat_id,
            "Loading Telegram Store",
            ("Fetching multi-country stock..." if is_multi_country else f"Fetching {country_name_from_iso(country_filter) if country_filter else 'search'} listings...", "Sorting live prices..."),
            source_message=edit_msg,
            media_cache=media,
            media_key="store_banner",
            media_url=await _banner(),
        ) as loader:
            if is_multi_country:
                res = await lzt.search_telegram_countries(
                    order_by=str(lzt_params["order_by"] or "price_to_up"),
                    spam=lzt_params["spam"],
                    password=lzt_params["password"],
                    premium=lzt_params["premium"],
                    origin=lzt_params["origin"],
                    dc_id=lzt_params["dc_id"],
                    force=force_refresh,
                    page=page,
                    per_page=20,
                    prefetch_next=True,
                )
            else:
                res = await lzt.search_telegram(
                    order_by=str(lzt_params["order_by"] or "price_to_up"),
                    page=page,
                    spam=lzt_params["spam"],
                    password=lzt_params["password"],
                    premium=lzt_params["premium"],
                    origin=lzt_params["origin"],
                    dc_id=lzt_params["dc_id"],
                    title=title_filter,
                    country=country_filter,
                    force=force_refresh,
                )
            if not res["ok"]:
                t, k = _format_api_error(res, "GET /telegram", is_adm)
                await loader.finish(t, reply_markup=k)
                return

            raw_items = res["data"].get("items") or []
            total = int(res["data"].get("totalItems") or len(raw_items))
            rub_r, usd_r, m_pct, _ = await _pricing_params(uid)

            prem_cur = filters.get("premium", "non_prem")
            prem_badge = (
                "Premium Only"
                if prem_cur == "prem"
                else ("⚪ Non-Premium Only" if prem_cur == "non_prem" else "All Accounts")
            )
            prem_toggle_lbl = (
                "Non-Premium: ON (Tap to Show All)"
                if prem_cur == "non_prem"
                else ("Premium Only: ON (Tap to Show All)" if prem_cur == "prem" else "All Types: ON (Tap for Non-Prem)")
            )

            active_filter_cnt = sum(
                1 for k in ("spam", "password", "premium", "origin", "dc") if filters.get(k, "any") != "any"
            )
            filter_lbl = f"Filters ({active_filter_cnt})" if active_filter_cnt else "Filters"

            per_page = 20
            if is_multi_country:
                total_pages = int(res["data"].get("totalPages") or max(1, (int(res["data"].get("totalItems") or len(raw_items)) + per_page - 1) // per_page))
                page = min(page, total_pages)
                display_items = raw_items  # already page-sliced by API helper
                header_line = f"{tg_emoji('globe')} <b>Telegram Accounts Store</b> — <b>Page {page}/{total_pages}</b> [{prem_badge}]"
            else:
                display_items = raw_items[:10]
                c_title = f"{tg_flag_emoji(country_filter)} {html.escape(country_name_from_iso(country_filter))}" if country_filter else html.escape(title_query[:24])
                header_line = f"{tg_emoji('globe')} <b>{c_title} Listings</b> — <b>Page {page}</b> [{prem_badge}]"

            lines = [
                header_line,
                "",
                "<i>Select a region from the available inventory below. Live prices updated automatically.</i>"
                if is_multi_country
                else "<i>Select any listing below to review specs and purchase. Live prices updated automatically.</i>",
                "",
                f"<blockquote>{tg_emoji('sparkle')} <b>Pro Tip:</b> Tap {tg_emoji('star')}<b> Premium</b> to toggle Telegram Premium accounts only. Use Search to quickly find any country.</blockquote>",
            ]
            if title_query and not country_filter:
                lines.append(f"\n{tg_emoji('search')} Search: <code>{html.escape(title_query[:24])}</code>")

            rows: list[list[Any]] = []
            item_btns: list[Any] = []
            for raw in display_items:
                no_stock = bool(isinstance(raw, dict) and raw.get("_no_stock"))
                forced_iso = (raw.get("_forced_iso") or "") if isinstance(raw, dict) else ""
                it = LztMarketClient.normalize_telegram_item(raw if isinstance(raw, dict) else {})
                iso = (it.get("iso") or forced_iso or "").upper()
                if forced_iso:
                    iso = forced_iso.upper()
                    it["iso"] = iso
                    if not it.get("country_raw") or it["country_raw"] in ("Unknown", ""):
                        it["country_raw"] = iso
                inr = 0.0
                usd = 0.0
                if not no_stock and it.get("item_id"):
                    inr = LztMarketClient.convert_to_inr(it["price"], it["currency"], rub_r, usd_r, m_pct)
                    usd = inr / usd_r if usd_r > 0 else 0.0
                if is_multi_country:
                    name = _short_country_label(it.get("country_raw") or iso, iso)
                    if no_stock or not it.get("item_id"):
                        lbl = f"{name} ⏳ No stock"
                        cb = "noop"
                    else:
                        lbl = f"{name} (₹{inr:.0f} | ${usd:.2f})"
                        cb = f"lzt_c:{iso}:1"   # ← country → account list
                else:
                    tag = "Prem" if it.get("is_premium") else ("2FA" if it.get("has_2fa") else iso)
                    name = _short_country_label(it.get("country_raw") or iso, iso)
                    lbl = f"{name} {tag} (₹{inr:.0f})"
                    cb = f"lzt_item:{it['item_id']}"
                cid = country_emoji_id(iso)
                item_btns.append(
                    icon_button(
                        lbl,
                        callback_data=cb,
                        style="primary",
                        custom_emoji_id=cid,
                        emoji_key=None if cid else "globe",
                    )
                )
            for i in range(0, len(item_btns), 2):
                rows.append(item_btns[i : i + 2])

            if not display_items:
                lines.append(f"\n{tg_emoji('empty')} <b>No accounts available matching current filters.</b>")
                rows.append([icon_button("Reset Filters", callback_data="lzt_reset_filters", style="success", emoji_key="refresh")])

            nav = []
            if is_multi_country:
                total_pages = int(res["data"].get("totalPages") or max(1, (int(res["data"].get("totalItems") or len(raw_items)) + per_page - 1) // per_page))
                # Toxic-style numbered pages 1..11
                max_btns = 11
                if total_pages <= max_btns:
                    start_p, end_p = 1, total_pages
                else:
                    start_p = max(1, page - 4)
                    end_p = min(total_pages, start_p + max_btns - 1)
                    if end_p - start_p + 1 < max_btns:
                        start_p = max(1, end_p - max_btns + 1)
                if page > 1:
                    nav.append(icon_button("«", callback_data=f"lzt_tg:{page - 1}", style="primary"))
                for p in range(start_p, end_p + 1):
                    if p == page:
                        nav.append(icon_button(f"·{p}·", callback_data="noop", style="success"))
                    else:
                        nav.append(icon_button(str(p), callback_data=f"lzt_tg:{p}", style="primary"))
                if page < total_pages:
                    nav.append(icon_button("»", callback_data=f"lzt_tg:{page + 1}", style="primary"))
                refresh_cb = f"lzt_rf:{page}"
            elif country_filter:
                if page > 1:
                    nav.append(icon_button("Prev", callback_data=f"lzt_c:{country_filter}:{page - 1}", style="primary", emoji_key="back"))
                nav.append(icon_button(f"• {page} •", callback_data="noop", style="success", emoji_key="page_dot"))
                if len(raw_items) >= per_page or page * 40 < total:
                    nav.append(icon_button("Next", callback_data=f"lzt_c:{country_filter}:{page + 1}", style="primary", emoji_key="next"))
                refresh_cb = f"lzt_c:{country_filter}:{page}"
            else:
                nav.append(icon_button(f"• {page} •", callback_data="noop", style="success", emoji_key="page_dot"))
                refresh_cb = "lzt_rf:1"

            rows.append(nav)
            rows.append([icon_button(prem_toggle_lbl, callback_data="lzt_toggle_prem", style="primary", emoji_key="star")])
            rows.append(
                [
                    icon_button("Refresh", callback_data=refresh_cb, style="primary", emoji_key="refresh"),
                    icon_button("Search", callback_data="lzt_search", style="primary", emoji_key="search"),
                    icon_button(filter_lbl, callback_data="s2_filters", style="primary", emoji_key="filter"),
                ]
            )
            if not is_multi_country:
                rows.append([icon_button("All Countries", callback_data="lzt_tg:1", style="success", emoji_key="globe")])
            rows.append([icon_button("My Orders", callback_data="lzt_my_orders", style="primary", emoji_key="orders_s2")])
            rows.append([icon_button("Return to Dashboard", callback_data="buy_accounts", style="danger", emoji_key="back")])
            await loader.finish("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

    @router.callback_query(F.data == "s2_open")
    async def cb_s2_open(call: CallbackQuery, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        await call.answer()
        if not call.message:
            return
        urow = await db.get_user(call.from_user.id)
        if urow and urow["s2_risk_accepted"]:
            await _render_tg_catalog(bot, call.message.chat.id, call.from_user.id, 1, edit_msg=call.message)
            return
        text = (
            f"{tg_emoji('warn')} <b>High-Risk Accounts</b>\n\n"
            "<blockquote>These accounts are offered at extremely low prices and carry a higher risk of unexpected logouts or loss of access. "
            "In most cases, the original account owner's device is still active.</blockquote>\n\n"
            f"{tg_emoji('warn')} <b>Please read carefully before proceeding:</b>\n"
            "├ Accounts may stop working or become unavailable at any time.\n"
            "├ Only purchase if you fully understand and accept this risk.\n"
            "└ <b>No refunds or support</b> will be provided for account logouts or access loss.\n\n"
            "<i>By continuing, you acknowledge these risks and agree to the terms of purchase.</i>"
        )
        await _edit_card(
            bot,
            call.message,
            call.message.chat.id,
            text,
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [icon_button("I Understand the Risks", callback_data="s2_agree", style="success", emoji_key="check")],
                    [icon_button("Cancel & Return", callback_data="back_main", style="primary", emoji_key="back")],
                ]
            ),
        )

    @router.callback_query(F.data == "s2_agree")
    async def cb_s2_agree(call: CallbackQuery, bot: Bot) -> None:
        await db.execute("UPDATE users SET s2_risk_accepted = 1 WHERE user_id = ?", (call.from_user.id,))
        await call.answer("Acknowledged")
        if call.message:
            await _render_tg_catalog(bot, call.message.chat.id, call.from_user.id, 1, edit_msg=call.message)

    @router.callback_query(F.data.startswith("lzt_tg:"))
    async def cb_lzt_tg(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        page = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if page is None:
            await call.answer("Invalid page.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return
        await _render_tg_catalog(bot, call.message.chat.id, call.from_user.id, max(1, page), edit_msg=call.message)

    @router.callback_query(F.data.startswith("lzt_rf:"))
    async def cb_lzt_refresh(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        page = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None) or 1
        await call.answer("Refreshing prices...")
        if not call.message:
            return
        await _render_tg_catalog(
            bot, call.message.chat.id, call.from_user.id, max(1, page), edit_msg=call.message, force_refresh=True
        )

    @router.callback_query(F.data.startswith("lzt_c:"))
    async def cb_lzt_country(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        parts = (call.data or "").split(":")
        if len(parts) < 3 or not parts[1]:
            await call.answer("Invalid country.", show_alert=True)
            return
        iso = parts[1].upper()[:2]
        page = _safe_int(parts[2])
        if page is None:
            await call.answer("Invalid page.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return
        await _render_tg_catalog(
            bot, call.message.chat.id, call.from_user.id, max(1, page), edit_msg=call.message, country_iso=iso
        )

    @router.callback_query(F.data == "lzt_reset_filters")
    async def cb_lzt_reset_filters(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        for field_k, default_v in (
            ("spam", "clean"),
            ("password", "no_2fa"),
            ("premium", "any"),
            ("origin", "any"),
            ("dc", "any"),
            ("sort_order", "cheapest"),
        ):
            await db.update_filter(call.from_user.id, field_k, default_v)
        await call.answer("Filters reset!")
        if call.message:
            await _render_tg_catalog(bot, call.message.chat.id, call.from_user.id, 1, edit_msg=call.message)

    @router.callback_query(F.data.startswith("lzt_item:"))
    async def cb_lzt_item(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return
        is_adm = await db.is_admin(call.from_user.id)
        async with premium_loader(
            bot,
            call.message.chat.id,
            f"Loading Account #{item_id}",
            ("Fetching account details...",),
            source_message=call.message,
            media_cache=media,
            media_key="store_banner",
            media_url=await _banner(),
        ) as loader:
            res = await lzt.get_item(item_id)
            if not res["ok"]:
                t, k = _format_api_error(res, f"GET /{item_id}", is_adm)
                await loader.finish(t, reply_markup=k)
                return
            raw = res["data"].get("item") or res["data"]
            it = LztMarketClient.normalize_telegram_item(raw)
            rub_r, usd_r, m_pct, bal = await _pricing_params(call.from_user.id)
            inr = LztMarketClient.convert_to_inr(it["price"], it["currency"], rub_r, usd_r, m_pct)

            fl = tg_flag_emoji(it["iso"])
            tfa_str = f"{tg_emoji('shield')} 2FA Enabled" if it["has_2fa"] else f"{tg_emoji('trash')} No 2FA"
            prem_str = f"{tg_emoji('star')} Premium" if it["is_premium"] else "⚪ Non-Premium"
            spam_str = f"{tg_emoji('ban')} Spam Block" if it["spam_block"] else f"{tg_emoji('check')} Clean"
            text = (
                f"{tg_emoji('sparkle')} <b>Account Preview: {fl} {html.escape(it['country_raw'])}</b> {tg_emoji('sparkle')}\n\n"
                f"{tg_emoji('money')} Price: ₹{inr:.0f}│  {tg_emoji('diamond')} Your Balance: ₹{bal:.2f}\n\n"
                f"{tg_emoji('upi_manual')} <b>Account Information</b>\n"
                f"├ <b>Country:</b> {fl} {html.escape(it['country_raw'])} ({html.escape(it['iso'] or '—')})\n"
                f"├ <b>Origin:</b> {html.escape(it['origin'][:24] or 'Standard')}\n"
                f"├ <b>Password Set:</b> {tfa_str}\n"
                f"├ <b>Telegram Premium:</b> {prem_str}\n"
                f"└ <b>Contacts:</b> {it['contacts_count']} | <b>Chats:</b> {it['chats_count']}\n\n"
                f"{tg_emoji('shield')} <b>Security &amp; Policy</b>\n"
                f"├ <b>Data Center:</b> DC {html.escape(it['dc'] or '—')}\n"
                f"└ <b>Spam Status:</b> {spam_str}\n\n"
                f"{tg_emoji('note')} <b>Seller Description:</b>\n"
                f"<i>{html.escape((it.get('description') or it['title'])[:180])}</i>\n\n"
                f"{tg_emoji('warn')} <b>Note:</b> These are cheap accounts. No refunds after the OTP is delivered. Please review details before purchasing."
            )
            kb_rows = [
                [icon_button("Accept & Buy", callback_data=f"lzt_cf:{it['item_id']}", style="success", emoji_key="check")],
                [icon_button("Verify Live Status", callback_data=f"lzt_chk:{it['item_id']}", style="primary", emoji_key="shield")],
            ]
            if it["iso"]:
                kb_rows.append([icon_button(f"More {it['country_raw']} Listings", callback_data=f"lzt_c:{it['iso']}:1", style="primary", emoji_key="globe")])
            kb_rows.append([icon_button("Back to Countries", callback_data="lzt_tg:1", style="danger", emoji_key="back")])
            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
            await loader.finish(text, reply_markup=kb)

    @router.callback_query(F.data.startswith("lzt_chk:"))
    async def cb_lzt_check(call: CallbackQuery) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        await call.answer("Validating account...")
        res = await lzt.check_account(item_id)
        if res["ok"]:
            await call.answer("Account verified LIVE & ready!", show_alert=True)
        else:
            await call.answer(f"Check failed ({res['status']}): {str(res['error'])[:110]}", show_alert=True)

    @router.callback_query(F.data.startswith("lzt_cf:"))
    async def cb_lzt_confirm(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return
        is_adm = await db.is_admin(call.from_user.id)
        res = await lzt.get_item(item_id)
        if not res["ok"]:
            t, k = _format_api_error(res, f"Confirm #{item_id}", is_adm)
            await _edit_card(bot, call.message, call.message.chat.id, t, k)
            return
        raw = res["data"].get("item") or res["data"]
        it = LztMarketClient.normalize_telegram_item(raw)
        rub_r, usd_r, m_pct, bal = await _pricing_params(call.from_user.id)
        inr = LztMarketClient.convert_to_inr(it["price"], it["currency"], rub_r, usd_r, m_pct)

        short = max(0.0, round(inr - bal, 2))
        text = (
            f"{tg_emoji('cart')} <b>CONFIRM ACCOUNT PURCHASE</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Item: <b>#{it['item_id']}</b> — {html.escape(it['title'][:45])}\n"
            f"Country: {flag_emoji(it['iso'])} <b>{html.escape(it['country_raw'])}</b>\n"
            f"Security: <code>{'Clean' if not it['spam_block'] else 'Spam'} / {'No 2FA' if not it['has_2fa'] else '2FA'}</code>\n"
            f"{tg_emoji('money')} Final Cost: <b>₹{inr:.2f}</b>\n"
            f"{tg_emoji('card')} Wallet Balance: <b>₹{bal:.2f}</b>\n"
            + (
                f"\n{tg_emoji('warn')} Short by <b>₹{short:.2f}</b>. Add funds below."
                if short > 0
                else "\n<i>Tap Confirm & Buy to complete purchase and receive credentials.</i>"
            )
        )
        rows = []
        if short <= 0:
            rows.append([icon_button(f"Confirm & Buy (₹{inr:.2f})", callback_data=f"lzt_buy:{it['item_id']}", style="success", emoji_key="check")])
        else:
            rows.append([icon_button("Add Funds Now", callback_data="recharge", style="success", emoji_key="card")])
        rows.append([icon_button("Back to Listing", callback_data=f"lzt_item:{it['item_id']}", style="primary", emoji_key="box")])
        await _edit_card(bot, call.message, call.message.chat.id, text, InlineKeyboardMarkup(inline_keyboard=rows))

    @router.callback_query(F.data.startswith("lzt_buy:"))
    async def cb_lzt_buy(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        uid = call.from_user.id
        if uid in _lzt_buying_users:
            await call.answer("Your previous purchase is still processing...", show_alert=True)
            return
        await call.answer()
        if not call.message:
            return
        _lzt_buying_users.add(uid)
        is_adm = await db.is_admin(uid)

        try:
            async with premium_loader(
                bot,
                call.message.chat.id,
                f"Purchasing #{item_id}",
                ("Fetching price lock...", "Completing purchase...", "Encrypting credentials..."),
                source_message=call.message,
                media_cache=media,
                media_key="store_banner",
                media_url=await _banner(),
            ) as loader:
                item_res = await lzt.get_item(item_id)
                if not item_res["ok"]:
                    t, k = _format_api_error(item_res, f"Fetch #{item_id}", is_adm)
                    await loader.finish(t, reply_markup=k)
                    return
                raw = item_res["data"].get("item") or item_res["data"]
                it = LztMarketClient.normalize_telegram_item(raw)
                rub_r, usd_r, m_pct, _ = await _pricing_params(uid)
                inr = LztMarketClient.convert_to_inr(it["price"], it["currency"], rub_r, usd_r, m_pct)

                if not await db.deduct_balance(uid, inr, "PURCHASE", f"LZT TG #{item_id}"):
                    await loader.finish(
                        f"{tg_emoji('cross')} <b>Insufficient Balance</b>\nNeed <b>₹{inr:.2f}</b>.",
                        reply_markup=InlineKeyboardMarkup(
                            inline_keyboard=[
                                [icon_button("Add Funds", callback_data="recharge", style="success", emoji_key="card")],
                                [icon_button("Back to Catalog", callback_data="lzt_tg:1", emoji_key="fire")],
                            ]
                        ),
                    )
                    return

                buy_res = await lzt.fast_buy(item_id, price=it["price"])
                if not buy_res["ok"]:
                    await db.update_balance(uid, inr, "REFUND", f"LZT fast-buy failed #{item_id}")
                    await loader.finish(
                        f"{tg_emoji('cross')} <b>Purchase Failed — Auto-Refunded</b>\n"
                        f"Reason: <code>{html.escape(str(buy_res.get('error', ''))[:160])}</code>\n"
                        f"{tg_emoji('money')} <b>₹{inr:.2f}</b> returned to your wallet.",
                        reply_markup=_back_kb(is_adm),
                    )
                    return

                payload = LztMarketClient.format_delivery_payload(buy_res["data"])
                oid = await db.create_lzt_order(
                    uid, item_id, it["title"], it["iso"] or it["country_raw"], it["phone"], inr, payload
                )
                await post_account_proof(bot, db, uid, it["title"], inr, server_tag="LZT")
                text = (
                    f"{tg_emoji('check')} <b>TELEGRAM ACCOUNT DELIVERED!</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Order: <code>#{oid}</code> · Item: <code>#{item_id}</code>\n"
                    f"Country: {flag_emoji(it['iso'])} <b>{html.escape(it['country_raw'])}</b> · Paid: <b>₹{inr:.2f}</b>\n\n"
                    f"<blockquote expandable>{html.escape(payload[:720])}</blockquote>"
                )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            icon_button("Get Login Code", callback_data=f"lzt_code:{item_id}", style="success", emoji_key="bolt"),
                            icon_button("Reset Sessions", callback_data=f"lzt_reset:{item_id}", style="danger", emoji_key="shield"),
                        ],
                        [
                            icon_button("My Orders", callback_data="history", emoji_key="box"),
                            icon_button("Back to Catalog", callback_data="lzt_tg:1", emoji_key="fire"),
                        ],
                    ]
                )
                await loader.finish(text, reply_markup=kb)
        finally:
            _lzt_buying_users.discard(uid)

    @router.callback_query(F.data.startswith("lzt_code:"))
    async def cb_lzt_code(call: CallbackQuery) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        await call.answer("Checking Telegram login code...")
        res = await lzt.get_telegram_code(item_id)
        if not res["ok"]:
            await call.answer(f"Code fetch ({res['status']}): {str(res['error'])[:110]}", show_alert=True)
            return
        codes = res["data"].get("codes") or res["data"].get("code") or res["data"]
        await call.answer(f"Telegram Code: {str(codes)[:140]}", show_alert=True)

    @router.callback_query(F.data.startswith("lzt_reset:"))
    async def cb_lzt_reset(call: CallbackQuery) -> None:
        item_id = _safe_int(call.data.split(":", 1)[1] if ":" in (call.data or "") else None)
        if item_id is None:
            await call.answer("Invalid item.", show_alert=True)
            return
        await call.answer("Resetting Telegram authorizations...")
        res = await lzt.reset_telegram_sessions(item_id)
        if res["ok"]:
            await call.answer("Old Telegram sessions reset!", show_alert=True)
        else:
            await call.answer(f"Reset failed ({res['status']}): {str(res['error'])[:110]}", show_alert=True)

    @router.callback_query(F.data == "lzt_toggle_prem")
    async def cb_lzt_toggle_prem(call: CallbackQuery, bot: Bot) -> None:
        """Cycle: non_prem → prem → any → non_prem"""
        await call.answer()
        if not call.message:
            return
        filters = await db.get_filters(call.from_user.id)
        cur = filters.get("premium", "non_prem")
        # Toxic style: Non-Premium ON ↔ Premium Only ↔ All
        cycle = {"non_prem": "prem", "prem": "any", "any": "non_prem"}
        new_val = cycle.get(cur, "non_prem")
        await db.update_filter(call.from_user.id, "premium", new_val)
        # clear country price order cache so next load respects new filter
        if hasattr(lzt, "_ordered_iso_cache"):
            lzt._ordered_iso_cache.clear()
        if hasattr(lzt, "_iso_price_cache"):
            lzt._iso_price_cache.clear()
        await _render_tg_catalog(
            bot, call.message.chat.id, call.from_user.id, 1,
            edit_msg=call.message, force_refresh=True,
        )


    @router.callback_query(F.data == "lzt_my_orders")
    async def cb_lzt_my_orders(call: CallbackQuery, bot: Bot) -> None:
        if not await guard_access(bot, db, call.from_user.id, call):
            return
        await call.answer("⏳ Loading history...")
        if not call.message:
            return
        rows = await db.fetch_all(
            "SELECT order_id, service, phone, activation_id, cost, status FROM orders "
            "WHERE user_id = ? AND server IN ('lzt', 's2') ORDER BY order_id DESC LIMIT 10",
            (call.from_user.id,),
        )
        if not rows:
            await _edit_card(
                bot,
                call.message,
                call.message.chat.id,
                f"{tg_emoji('empty')} <b>You don't have any recent Telegram orders.</b>",
                InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Back", callback_data="back_main", style="danger", emoji_key="back")]]
                ),
            )
            return
        lines = [
            f"{tg_emoji('check')} <b>#{r['order_id']}</b> · {html.escape(str(r['service']))} · ₹{float(r['cost']):.2f} ({r['status']})"
            for r in rows
        ]
        kb_rows = []
        for r in rows[:5]:
            if r["activation_id"]:
                kb_rows.append(
                    [
                        icon_button(f"Get Code #{r['activation_id']}", callback_data=f"lzt_code:{r['activation_id']}", style="success", emoji_key="bolt"),
                        icon_button(f"Reset #{r['activation_id']}", callback_data=f"lzt_reset:{r['activation_id']}", style="danger", emoji_key="shield"),
                    ]
                )
        kb_rows.append([icon_button("Back", callback_data="back_main", style="danger", emoji_key="back")])
        await _edit_card(
            bot,
            call.message,
            call.message.chat.id,
            f"{tg_emoji('orders_s2')} <b>Recent Telegram Orders</b>\n\n" + "\n".join(lines),
            InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )

    @router.callback_query(F.data == "lzt_search")
    async def cb_lzt_search(call: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(LztMarketStates.search_title)
        await call.answer()
        if call.message:
            await call.message.answer(f"{tg_emoji('search')} <b>Type a country name to search:</b>")

    @router.message(LztMarketStates.search_title)
    async def fsm_lzt_search(message: Message, state: FSMContext, bot: Bot) -> None:
        await state.clear()
        q = (message.text or "").strip()
        if not q or not message.from_user:
            return
        await _render_tg_catalog(bot, message.chat.id, message.from_user.id, 1, title_query=q)

    @router.callback_query(F.data == "lzt_tgl_ssl")
    async def cb_lzt_tgl_ssl(call: CallbackQuery) -> None:
        if not await db.is_admin(call.from_user.id):
            await call.answer("Admins only.", show_alert=True)
            return
        cur = await db.get_setting("lzt_ssl_verify", "1")
        nxt = "0" if cur != "0" else "1"
        await db.set_setting("lzt_ssl_verify", nxt)
        await call.answer(f"LZT SSL Verify: {'ON' if nxt == '1' else 'OFF'}", show_alert=True)

    @router.callback_query(F.data == "lzt_set_token")
    async def cb_lzt_set_token(call: CallbackQuery, state: FSMContext) -> None:
        if not await db.is_admin(call.from_user.id):
            await call.answer("Admins only.", show_alert=True)
            return
        await state.set_state(LztMarketStates.set_token)
        await call.answer()
        if call.message:
            await call.message.answer(
                f"{tg_emoji('idcard')} <b>Update LZT Market Token</b>\n"
                f"Create a token with Market access at: https://lolz.team/account/api\n\n"
                f"Send the Bearer Token below (encrypted & message auto-deleted, or /cancel):"
            )

    @router.message(LztMarketStates.set_token)
    async def fsm_lzt_set_token(message: Message, state: FSMContext) -> None:
        if not message.from_user or not await db.is_admin(message.from_user.id):
            return
        await state.clear()
        tok = (message.text or "").strip()
        try:
            await message.delete()
        except Exception:
            pass
        if len(tok) < 20 or " " in tok:
            await message.answer(
                f"{tg_emoji('cross')} Invalid token format.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")]]
                ),
            )
            return
        await db.set_secret_setting("lzt_token", tok)
        lzt._catalog_cache.clear()
        lzt._countries_cache.clear()
        claims = LztMarketClient.decode_jwt_claims(tok)
        scope = claims.get("scope", "custom")
        await message.answer(
            f"{tg_emoji('check')} <b>LZT Market Token Updated!</b>\n"
            f"Decoded Scope: <code>{html.escape(str(scope))}</code>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")]]
            ),
        )

    return router
