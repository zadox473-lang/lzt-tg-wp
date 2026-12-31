"""Inline keyboard builders matching @ToxicStoreApp clean 3x2 layout with Bot API 9.4+ colored buttons & custom emojis."""

from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardMarkup

from bot_api_extensions import icon_button
from config import Settings, flag_emoji, country_emoji_id


def main_menu_kb(settings: Settings, is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            icon_button("Store", callback_data="buy_accounts", style="primary", emoji_key="cart"),
            icon_button("Add Funds", callback_data="recharge", style="success", emoji_key="card"),
        ],
        [
            icon_button("Profile", callback_data="my_profile", style="primary", emoji_key="user"),
            icon_button("Orders History", callback_data="history", style="primary", emoji_key="box"),
        ],
        [
            icon_button("Support", url=settings.owner_url, style="primary", emoji_key="support"),
            icon_button("Updates", url=settings.updates_url, style="primary", emoji_key="channel"),
        ],
    ]
    if is_admin:
        rows.append([icon_button("Admin Panel", callback_data="admin_back", style="primary", emoji_key="crown")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def force_join_kb(links: list[str], titles: list[str] | None = None) -> InlineKeyboardMarkup:
    rows = []
    for idx, link in enumerate(links):
        custom_title = titles[idx].strip() if titles and idx < len(titles) and titles[idx].strip() else ""
        if custom_title:
            label = f"Join • {custom_title} •"
        else:
            label = f"Join Channel {idx + 1}" if len(links) > 1 else "Join Official Channel"
        rows.append([icon_button(label, url=link, emoji_key="channel")])
    rows.append([icon_button("I have joined", callback_data="check_fsub", style="success", emoji_key="check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tos_kb(accept_cb: str = "accept_tos") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [icon_button("I Accept Terms", callback_data=accept_cb, style="success", emoji_key="check")],
        ]
    )


def back_main_kb(label: str = "Back") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [icon_button(label, callback_data="back_main", style="danger", emoji_key="back")],
        ]
    )


def store_servers_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Telegram Store", callback_data="s2_open", style="primary", emoji_key="globe"),
                icon_button("WhatsApp Store", callback_data="s1_svc_wa_0", style="primary", custom_emoji_id="5974439408705740185", emoji_key="whatsapp"),
            ],
            [
                icon_button("Manual Server", callback_data="s2_browse:0", style="primary", emoji_key="box"),
                icon_button("Any OTP", callback_data="s1_services", style="success", emoji_key="phone"),
            ],
            [icon_button("Back to Main", callback_data="back_main", style="danger", emoji_key="back")],
        ]
    )


def deposit_menu_kb() -> InlineKeyboardMarkup:
    rows = [
        [icon_button("I Have Paid", callback_data="dep_paid:QR1", style="success", emoji_key="check")],
        [icon_button("Back", callback_data="back_main", style="danger", emoji_key="back")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [icon_button("Deposit Funds", callback_data="recharge", style="success", emoji_key="card")],
            [
                icon_button("My Orders", callback_data="history", style="primary", emoji_key="box"),
                icon_button("Payments History", callback_data="my_payments", style="primary", emoji_key="spent"),
            ],
            [
                icon_button("Refer & Earn", callback_data="referral", style="primary", emoji_key="gift"),
                icon_button("Redeem Code", callback_data="redeem_menu", style="primary", emoji_key="sparkle"),
            ],
            [icon_button("Back to Main Menu", callback_data="back_main", style="danger", emoji_key="back")],
        ]
    )


def s2_filters_kb(filters: dict[str, str]) -> InlineKeyboardMarkup:
    spam_lbl = "Clean" if filters["spam"] == "clean" else "Any"
    tfa_map = {"no_2fa": "No 2FA", "with_2fa": "With 2FA", "any": "Any"}
    prem_map = {"non_prem": "No", "prem": "Yes", "any": "Any"}
    sort_map = {"cheapest": "Cheapest", "expensive": "Highest", "newest": "Newest"}
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button(f"Spam: {spam_lbl}", callback_data="s2_fset:spam", style="primary", emoji_key="ban"),
                icon_button(f"2FA: {tfa_map.get(filters['password'], 'Any')}", callback_data="s2_fset:password", style="primary", emoji_key="shield"),
            ],
            [
                icon_button(f"Prem: {prem_map.get(filters['premium'], 'Any')}", callback_data="s2_fset:premium", style="primary", emoji_key="star"),
                icon_button(f"Origin: {filters['origin'].title()}", callback_data="s2_fset:origin", style="primary", emoji_key="idcard"),
            ],
            [
                icon_button(f"DC: {filters['dc'].upper()}", callback_data="s2_fset:dc", style="primary", emoji_key="globe"),
                icon_button(f"Sort: {sort_map.get(filters['sort_order'], 'Cheapest')}", callback_data="s2_fset:sort_order", style="primary", emoji_key="bolt"),
            ],
            [
                icon_button("Back to Countries", callback_data="lzt_tg:1", style="danger", emoji_key="back"),
            ],
            [
                icon_button("Local Stock", callback_data="s2_browse:0", style="primary", emoji_key="box"),
            ],
        ]
    )


def order_action_kb(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Check OTP", callback_data=f"chk_{order_id}", style="primary", emoji_key="bolt"),
                icon_button("Cancel & Refund", callback_data=f"cxl_{order_id}", style="danger", emoji_key="cross"),
            ],
            [icon_button("My Orders", callback_data="history", emoji_key="box")],
        ]
    )


def build_country_grid_kb(
    service_code: str,
    chunk: list[dict[str, Any]],
    page: int,
    total_pages: int,
    rate: float,
) -> InlineKeyboardMarkup:
    """OTP country grid — premium flag custom emoji (same as Telegram Store)."""
    rows = []
    btns = []
    for item in chunk:
        usd = item["price_inr"] / rate if rate > 0 else 0.0
        iso = (item.get("code") or "").upper().strip()
        name = (item.get("name") or iso or "?")[:12]
        # label: no unicode flag if we have premium custom emoji (icon shows flag)
        cid = country_emoji_id(iso) if iso else None
        if cid:
            label = f"{name} (₹{item['price_inr']:.0f} | ${usd:.2f})"
        else:
            label = f"{flag_emoji(iso)} {name} (₹{item['price_inr']:.0f} | ${usd:.2f})"
        btns.append(
            icon_button(
                label,
                callback_data=f"s1_cf_{service_code}_{item['id']}_{item['price_inr']:.2f}",
                style="success",
                custom_emoji_id=cid,
                emoji_key=None if cid else "phone",
            )
        )
    for i in range(0, len(btns), 2):
        rows.append(btns[i : i + 2])

    # numbered-style nav
    nav = []
    if page > 0:
        nav.append(icon_button("«", callback_data=f"s1_svc_{service_code}_{page - 1}", style="primary"))
    nav.append(icon_button(f"·{page + 1}/{total_pages}·", callback_data="noop", style="success"))
    if page < total_pages - 1:
        nav.append(icon_button("»", callback_data=f"s1_svc_{service_code}_{page + 1}", style="primary"))
    rows.append(nav)

    # Search always visible
    rows.append(
        [
            icon_button("Search", callback_data=f"s1_search_{service_code}", style="primary", emoji_key="search"),
            icon_button("Services", callback_data="s1_services", style="primary", emoji_key="phone"),
            icon_button("Home", callback_data="back_main", style="danger", emoji_key="diamond"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_main_kb(maint_on: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Pending Orders", callback_data="admin_pending", style="success", emoji_key="bolt"),
                icon_button("Pending Deposits", callback_data="admin_deposits", style="success", emoji_key="money"),
            ],
            [
                icon_button("Users", callback_data="admin_users", style="primary", emoji_key="user"),
                icon_button("Lookup User", callback_data="admin_lookup", style="primary", emoji_key="uid"),
            ],
            [
                icon_button("Order Lookup", callback_data="admin_order_lookup", style="primary", emoji_key="idcard"),
                icon_button("Recent Orders", callback_data="admin_orders", style="primary", emoji_key="box"),
            ],
            [
                icon_button("Any OTP Svcs", callback_data="svc_list", style="primary", emoji_key="phone"),
                icon_button("Manual Stock", callback_data="inv_list", style="primary", emoji_key="bag"),
            ],
            [
                icon_button("Add Manual #", callback_data="inv_add", style="success", emoji_key="sparkle"),
                icon_button("Market (LZT)", callback_data="admin_lzt_api", style="primary", emoji_key="globe"),
            ],
            [
                icon_button("Rates & Margin", callback_data="admin_rates", style="primary", emoji_key="fx"),
                icon_button("Broadcast", callback_data="admin_broadcast", style="primary", emoji_key="fire"),
            ],
            [
                icon_button("Stats & Report", callback_data="admin_stats", style="primary", emoji_key="stats"),
                icon_button("Force Join", callback_data="admin_fj", style="primary", emoji_key="shield"),
            ],
            [
                icon_button("Settings", callback_data="admin_settings", style="primary", emoji_key="diamond"),
                icon_button("GitHub Backup", callback_data="admin_backup", style="success", emoji_key="box"),
            ],
            [
                icon_button("Admins", callback_data="admin_admins", emoji_key="crown"),
                icon_button(
                    f"Maintenance: {'ON' if maint_on else 'OFF'}",
                    callback_data="admin_maint",
                    style="danger" if maint_on else "success",
                    emoji_key="ban" if maint_on else "check",
                ),
            ],
        ]
    )


def admin_back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [icon_button("Admin Menu", callback_data="admin_back", style="primary", emoji_key="crown")],
        ]
    )
