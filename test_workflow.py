"""Automated tests for Revulet Digital Store & LZT Market API Edition (4th Package)."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

BOT_DIR = Path(__file__).resolve().parent
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))


def _ensure_optional_stubs() -> None:
    """Allow pure logic tests to execute even in minimal environments missing pip packages."""
    import types

    if "dotenv" not in sys.modules:
        try:
            import dotenv  # noqa: F401
        except ModuleNotFoundError:
            mod = types.ModuleType("dotenv")
            mod.load_dotenv = lambda *a, **kw: None
            sys.modules["dotenv"] = mod

    if "cryptography" not in sys.modules:
        try:
            import cryptography.fernet  # noqa: F401
        except ModuleNotFoundError:
            crypto_mod = types.ModuleType("cryptography")
            fernet_mod = types.ModuleType("cryptography.fernet")

            class _InvalidToken(Exception):
                pass

            class _MockFernet:
                def __init__(self, key: bytes) -> None:
                    self._key = key

                @staticmethod
                def generate_key() -> bytes:
                    return base64.urlsafe_b64encode(os.urandom(32))

                def encrypt(self, data: bytes) -> bytes:
                    return b"mockenc:" + base64.urlsafe_b64encode(data)

                def decrypt(self, token: bytes) -> bytes:
                    if not token.startswith(b"mockenc:"):
                        raise _InvalidToken()
                    return base64.urlsafe_b64decode(token[8:])

            fernet_mod.Fernet = _MockFernet
            fernet_mod.InvalidToken = _InvalidToken
            crypto_mod.fernet = fernet_mod
            sys.modules["cryptography"] = crypto_mod
            sys.modules["cryptography.fernet"] = fernet_mod

    if "aiosqlite" not in sys.modules:
        try:
            import aiosqlite  # noqa: F401
        except ModuleNotFoundError:
            import sqlite3

            aio_mod = types.ModuleType("aiosqlite")
            aio_mod.IntegrityError = sqlite3.IntegrityError
            aio_mod.Row = sqlite3.Row

            class _AsyncCursor:
                def __init__(self, cur: sqlite3.Cursor) -> None:
                    self._cur = cur

                @property
                def rowcount(self) -> int:
                    return self._cur.rowcount

                @property
                def lastrowid(self) -> int:
                    return self._cur.lastrowid

                async def fetchone(self):
                    return self._cur.fetchone()

                async def fetchall(self):
                    return self._cur.fetchall()

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    self._cur.close()

            class _AsyncConn:
                def __init__(self, conn: sqlite3.Connection) -> None:
                    self._conn = conn

                @property
                def row_factory(self):
                    return self._conn.row_factory

                @row_factory.setter
                def row_factory(self, val):
                    self._conn.row_factory = val

                def execute(self, sql: str, params=()):
                    cur = self._conn.execute(sql, params)
                    return _AwaitableCursor(cur)

                async def executemany(self, sql: str, seq):
                    cur = self._conn.executemany(sql, seq)
                    return _AsyncCursor(cur)

                async def executescript(self, sql: str):
                    self._conn.executescript(sql)

                async def close(self):
                    self._conn.close()

            class _AwaitableCursor(_AsyncCursor):
                def __await__(self):
                    async def _ret():
                        return self

                    return _ret().__await__()

            async def _connect(path: str, timeout: int = 30, isolation_level=None):
                return _AsyncConn(sqlite3.connect(path, timeout=timeout, isolation_level=isolation_level))

            aio_mod.connect = _connect
            sys.modules["aiosqlite"] = aio_mod

    if "aiohttp" not in sys.modules:
        try:
            import aiohttp  # noqa: F401
        except ModuleNotFoundError:
            aiohttp_mod = types.ModuleType("aiohttp")
            aiohttp_mod.ClientSession = object
            aiohttp_mod.ClientError = Exception
            aiohttp_mod.ClientTimeout = lambda total=20: total
            sys.modules["aiohttp"] = aiohttp_mod


_ensure_optional_stubs()

from bot_api_extensions import MediaCacheManager, PremiumLoader, safe_edit_message
from config import PLAN_TIERS, Settings, flag_emoji, format_tos, iso_from_name, tg_emoji
from database import Database
from keyboards import admin_main_kb, build_country_grid_kb, deposit_menu_kb, main_menu_kb, store_servers_kb
from market_handlers import _map_filters_to_lzt
from providers import LztMarketClient


class _FakeResponse:
    def __init__(self, status: int, body: dict, headers: dict | None = None) -> None:
        self.status = status
        self._body = json.dumps(body)
        self.headers = headers or {"X-RateLimit-Remaining": "299", "X-RateLimit-Limit": "300"}

    async def text(self) -> str:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []
        self.closed = False

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url))
        return self._responses.pop(0)

    async def close(self) -> None:
        self.closed = True


class TestLztMarketBotWorkflow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            bot_token="test:token",
            bot_name="Revulet Digital Store",
            owner_url="https://t.me/REVULET",
            support_contact="@REVULET",
            admin_ids={9110188137},
            db_path=str(Path(self.tmp.name) / "test.db"),
            key_file=str(Path(self.tmp.name) / ".secret.key"),
            default_usd_to_inr=100.0,
            default_rub_to_inr=1.2,
            default_lzt_margin_pct=15.0,
            lzt_token="header.payload.sig",
        )
        self.db = Database(self.settings)
        await self.db.connect()
        self.lzt = LztMarketClient(self.db)
        self.media = MediaCacheManager(self.db)

    async def asyncTearDown(self) -> None:
        await self.lzt.close()
        await self.media.close()
        await self.db.close()
        self.tmp.cleanup()

    async def test_zero_public_apis_present_in_source(self) -> None:
        forbidden = (
            "PublicAPIClient",
            "5sim.net",
            "coingecko.com",
            "open.er-api.com",
            "api.qrserver.com",
            "pubmkt",
            "live_rates",
            "auto_fx",
            "create_stars_invoice_link",
            "STARS_DEPOSIT",
        )
        for py_file in BOT_DIR.glob("*.py"):
            if py_file.name == "test_workflow.py":
                continue
            content = py_file.read_text(encoding="utf-8")
            for term in forbidden:
                self.assertNotIn(term, content, f"Forbidden reference {term!r} found in {py_file.name}")

    async def test_white_label_and_custom_emojis(self) -> None:
        self.assertIn('emoji-id="6325717349257187998"', tg_emoji("diamond"))
        self.assertEqual(iso_from_name("United Kingdom"), "GB")
        self.assertEqual(flag_emoji("IN"), "🇮🇳")
        tos = format_tos(self.settings)
        self.assertIn("@REVULET", tos)
        self.assertNotIn("Toxic Store", tos)
        self.assertNotIn("GARA WP", tos)
        self.assertLess(len(tos), 950)

    async def test_lzt_market_parsers_pricing_and_filters(self) -> None:
        self.assertEqual(LztMarketClient.convert_to_inr(100.0, "rub", 1.2, 100.0, 15.0), 138.0)
        self.assertEqual(LztMarketClient.convert_to_inr(10.0, "usd", 1.2, 90.0, 10.0), 990.0)
        self.assertEqual(LztMarketClient.convert_to_inr(50.0, "inr", 1.2, 90.0, 0.0), 50.0)

        norm = LztMarketClient.normalize_telegram_item(
            {
                "item_id": 154321000,
                "title": "[B]Fresh India Telegram[/B] &amp; Clean",
                "price": 120,
                "price_currency": "rub",
                "telegram_country": "IN",
                "telegram_spam_block": -1,
                "telegram_password": 1,
                "telegram_premium": 0,
                "telegram_dc_id": 5,
                "item_origin": "autoreg",
                "telegram_phone": "919876543210",
            }
        )
        self.assertEqual(norm["item_id"], 154321000)
        self.assertEqual(norm["title"], "Fresh India Telegram & Clean")
        self.assertEqual(norm["country_raw"], "India")
        self.assertEqual(norm["iso"], "IN")
        self.assertFalse(norm["spam_block"])
        self.assertTrue(norm["has_2fa"])
        self.assertEqual(norm["dc"], "5")

        spam_norm = LztMarketClient.normalize_telegram_item(
            {
                "item_id": 154321001,
                "title_en": "Spam Blocked TG",
                "price": 0.11,
                "price_currency": "usd",
                "telegram_country": "IN",
                "telegram_spam_block": -3,
                "telegram_password": 0,
            }
        )
        self.assertTrue(spam_norm["spam_block"])
        self.assertEqual(spam_norm["title"], "Spam Blocked TG")

        payload = LztMarketClient.format_delivery_payload(
            {
                "item": {
                    "telegram_phone": "919876543210",
                    "telegram_password": "secret2fa",
                    "telegram_session": "1BVtsOHIBu...",
                }
            }
        )
        self.assertIn("Phone: +919876543210", payload)
        self.assertIn("2FA Password: secret2fa", payload)
        self.assertIn("Session String:\n1BVtsOHIBu...", payload)

        mapped = _map_filters_to_lzt(
            {"sort_order": "cheapest", "spam": "clean", "password": "no_2fa", "premium": "prem"}
        )
        self.assertEqual(
            mapped,
            {
                "order_by": "price_to_up",
                "spam": "no",
                "password": "no",
                "premium": "yes",
                "origin": None,
                "dc_id": None,
            },
        )

        payload_json = json.dumps({"sub": 10900885, "iss": "lzt", "scope": "user:write"}).encode()
        b64 = base64.urlsafe_b64encode(payload_json).decode().rstrip("=")
        claims = LztMarketClient.decode_jwt_claims(f"eyJ0eXAiOiJKV1QifQ.{b64}.sig")
        self.assertEqual(claims["sub"], 10900885)

        parsed_up = LztMarketClient.parse_uptime_payload(
            {"publicGroupList": [{"monitorList": [{"id": 1, "name": "prod-api.lzt.market"}]}]},
            {"heartbeatList": {"1": [{"status": 1, "ping": 35}]}, "uptimeList": {"1_24": 0.999}},
        )
        self.assertTrue(parsed_up["monitors"][0]["up"])
        self.assertEqual(parsed_up["monitors"][0]["ping"], 35)

    async def test_lzt_retry_request_loop_on_fast_buy_and_check_account(self) -> None:
        await self.db.set_secret_setting("lzt_token", "valid.jwt.token")
        fake_sess = _FakeSession(
            [
                _FakeResponse(429, {"errors": ["retry_request"]}),
                _FakeResponse(200, {"item": {"item_id": 777, "telegram_phone": "9111111111"}}),
            ]
        )
        self.lzt._session = fake_sess
        res = await self.lzt.fast_buy(777, 120.0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["item"]["item_id"], 777)
        self.assertEqual(len(fake_sess.calls), 2)

        fake_sess2 = _FakeSession(
            [
                _FakeResponse(400, {"errors": ["retry_request"]}),
                _FakeResponse(200, {"status": "ok"}),
            ]
        )
        self.lzt._session = fake_sess2
        chk = await self.lzt.check_account(777)
        self.assertTrue(chk["ok"])
        self.assertEqual(len(fake_sess2.calls), 2)

    async def test_lzt_order_encryption_and_wallet_flow(self) -> None:
        await self.db.ensure_user(2001, "Maya Lin", "mayal")
        dep_id = await self.db.create_deposit(2001, 500.0, method="UPI", reference="UTR999")
        self.assertIsNotNone(await self.db.settle_deposit(dep_id, "APPROVED"))
        self.assertTrue(await self.db.deduct_balance(2001, 138.0, "PURCHASE", "LZT #888"))
        oid = await self.db.create_lzt_order(
            2001,
            888,
            "Fresh India TG",
            "IN",
            "919876543210",
            138.0,
            "Phone: +919876543210\n2FA Password: abc",
        )
        order = await self.db.get_order(oid)
        self.assertEqual(order["server"], "lzt")
        self.assertEqual(order["activation_id"], "888")
        self.assertEqual(self.db.secret_box.decrypt(order["payload_enc"]), "Phone: +919876543210\n2FA Password: abc")
        self.assertEqual(await self.db.get_balance(2001), 362.0)

    async def test_single_card_zero_delete_navigation_and_qr_swap(self) -> None:
        """Verify Dashboard -> Store -> Loader -> QR1 -> Back to Store Banner NEVER calls delete_message."""
        await self.db.set_cached_media("store_banner", "https://example.com/banner.jpg", "FILE_BANNER")
        await self.db.set_cached_media("qr1", "https://example.com/qr1.jpg", "FILE_QR1")

        bot = SimpleNamespace(
            edit_message_caption=AsyncMock(),
            edit_message_media=AsyncMock(
                side_effect=[
                    SimpleNamespace(chat=SimpleNamespace(id=500), message_id=10, photo=[SimpleNamespace(file_id="FILE_QR1")]),
                    SimpleNamespace(chat=SimpleNamespace(id=500), message_id=10, photo=[SimpleNamespace(file_id="FILE_BANNER")]),
                ]
            ),
            edit_message_text=AsyncMock(),
            delete_message=AsyncMock(),
            send_message=AsyncMock(),
            send_photo=AsyncMock(),
        )

        card_msg = SimpleNamespace(
            chat=SimpleNamespace(id=500),
            message_id=10,
            photo=[SimpleNamespace(file_id="FILE_BANNER")],
            animation=None,
            video=None,
            document=None,
        )
        self.media.track_message(card_msg, "store_banner", "https://example.com/banner.jpg")

        await safe_edit_message(
            bot,
            card_msg,
            "<b>Store Hub</b>",
            media_cache=self.media,
            media_key="store_banner",
            media_url="https://example.com/banner.jpg",
        )
        self.assertEqual(bot.edit_message_caption.await_count, 1)
        self.assertEqual(bot.delete_message.await_count, 0)

        async with PremiumLoader(
            bot,
            500,
            "Loading LZT Market",
            ("Fetching...",),
            source_message=card_msg,
            media_cache=self.media,
            media_key="store_banner",
            media_url="https://example.com/banner.jpg",
        ) as loader:
            await loader.finish("<b>Catalog Ready</b>")
        self.assertEqual(bot.edit_message_caption.await_count, 3)
        self.assertEqual(bot.delete_message.await_count, 0)

        msg_after_qr1 = await safe_edit_message(
            bot,
            card_msg,
            "QR 1",
            media_cache=self.media,
            media_key="qr1",
            media_url="https://example.com/qr1.jpg",
        )
        await safe_edit_message(
            bot,
            msg_after_qr1,
            "Store Dashboard",
            media_cache=self.media,
            media_key="store_banner",
            media_url="https://example.com/banner.jpg",
        )
        self.assertEqual(bot.edit_message_media.await_count, 2)
        self.assertEqual(bot.delete_message.await_count, 0)

        # Raw Telegram file_id bypasses HTTP download in resolve_photo
        self.assertEqual(await self.media.resolve_photo("qr1", "AgACAgUAAxkBAAI_TEST_FID"), "AgACAgUAAxkBAAI_TEST_FID")

    async def test_deposit_screenshot_persistence_and_settlement(self) -> None:
        await self.db.ensure_user(3001, "Alice Proof", "alice_p")
        dep_id = await self.db.create_deposit(
            3001,
            250.0,
            method="UPI QR 1",
            reference="UTR123456",
            screenshot_file_id="AgAC_SCREENSHOT_001",
            screenshot_kind="photo",
        )
        row = await self.db.fetch_one("SELECT * FROM deposits WHERE id = ?", (dep_id,))
        self.assertIsNotNone(row)
        self.assertEqual(row["method"], "UPI QR 1")
        self.assertEqual(row["screenshot_file_id"], "AgAC_SCREENSHOT_001")
        self.assertEqual(row["screenshot_kind"], "photo")
        settled = await self.db.settle_deposit(dep_id, "APPROVED")
        self.assertIsNotNone(settled)
        self.assertEqual(settled["screenshot_file_id"], "AgAC_SCREENSHOT_001")
        self.assertEqual(await self.db.get_balance(3001), 250.0)

    async def test_confirmation_callbacks_and_premium_keyboards(self) -> None:
        grid = build_country_grid_kb(
            "wa",
            [{"id": "22", "name": "India", "code": "IN", "price_inr": 25.0, "stock": 10}],
            0,
            1,
            100.0,
        )
        first_btn = grid.inline_keyboard[0][0]
        self.assertTrue(first_btn.callback_data.startswith("s1_cf_wa_22_"))

        main_kb = main_menu_kb(self.settings, is_admin=True)
        main_labels = [btn.text for row in main_kb.inline_keyboard for btn in row]
        self.assertEqual(
            main_labels,
            ["Store", "Add Funds", "Profile", "Orders History", "Support", "Updates", "Admin Panel"],
        )
        dep_labels = [btn.text for row in deposit_menu_kb().inline_keyboard for btn in row]
        self.assertEqual(dep_labels, ["I Have Paid", "Back"])
        for banned in ("Stars", "Binance", "CWallet", "Crypto", "QR 2", "Manual"):
            self.assertFalse(any(banned.lower() in lbl.lower() for lbl in dep_labels))

        adm_labels = [btn.text for row in admin_main_kb(False).inline_keyboard for btn in row]
        self.assertEqual(len(adm_labels), len(set(adm_labels)))
        for required in ("Pending Orders", "Pending Deposits", "Any OTP Svcs", "Manual Stock", "Add Manual #", "Market (LZT)", "Rates & Margin", "Stats & Report", "Force Join", "Settings"):
            self.assertIn(required, adm_labels)
        for stale in ("S1 Services", "S2 Inventory", "Refresh", "Promo Codes"):
            self.assertNotIn(stale, adm_labels)

        store_labels = [btn.text for row in store_servers_kb().inline_keyboard for btn in row]
        self.assertEqual(
            store_labels,
            ["Market", "Any OTP", "Manual", "Back to Main"],
        )

        for kb in (main_kb, deposit_menu_kb(), store_servers_kb(), admin_main_kb(False), grid):
            for row in kb.inline_keyboard:
                for btn in row:
                    self.assertTrue(getattr(btn, "icon_custom_emoji_id", None), f"Missing custom emoji on {btn.text}")
                    for bad in ("⬅️", "➡️", "⭐", "🗑", "🟢", "🔴", "⚙️", "📢"):
                        self.assertNotIn(bad, btn.text)

    async def test_referral_and_promo_redeem_flow(self) -> None:
        await self.db.ensure_user(3001, "Alice", "alice")
        await self.db.ensure_user(3002, "Bob", "bob", referred_by=3001)
        dep_id = await self.db.create_deposit(3002, 100.0, method="UPI", reference="UTR123")
        res = await self.db.settle_deposit(dep_id, "APPROVED")
        self.assertIsNotNone(res)
        self.assertEqual(res["ref_id"], 3001)
        self.assertEqual(res["bonus"], 3.0)
        self.assertEqual(await self.db.get_balance(3001), 3.0)

        await self.db.execute("INSERT INTO promo_codes (code, amount, max_uses) VALUES ('WELCOME5', 5.0, 2)")
        st, amt = await self.db.redeem_promo(3002, "welcome5")
        self.assertEqual((st, amt), ("OK", 5.0))
        st2, _ = await self.db.redeem_promo(3002, "WELCOME5")
        self.assertEqual(st2, "USED")
        self.assertEqual(await self.db.get_balance(3002), 105.0)

    async def test_backup_excludes_lzt_token(self) -> None:
        await self.db.set_secret_setting("lzt_token", "secret.jwt.token")
        files = await self.db.collect_backup_data()
        settings_dump = files["meta/settings.json"]["settings"]
        self.assertNotIn("lzt_token", settings_dump)
        self.assertNotIn("gh_token", settings_dump)

    async def test_multi_country_lzt_catalog_and_auth_fast_fail(self) -> None:
        calls: list[str] = []

        async def fake_search(**kwargs):
            c = kwargs.get("country", "")
            calls.append(c)
            price_map = {"IN": 0.13, "US": 0.15, "BD": 0.11, "GB": 0.24}
            return {
                "ok": True,
                "status": 200,
                "data": {"items": [{"item_id": len(calls), "telegram_country": c, "price": price_map[c], "price_currency": "usd"}], "totalItems": 100},
                "rate_limit": {},
            }

        self.lzt.search_telegram = fake_search  # type: ignore[method-assign]
        res = await self.lzt.search_telegram_countries(countries=("IN", "US", "BD", "GB"))
        self.assertTrue(res["ok"])
        isos = [it["telegram_country"] for it in res["data"]["items"]]
        self.assertEqual(isos, ["BD", "IN", "US", "GB"])
        self.assertEqual(len(set(isos)), 4)

        # Verify HTTP 401 fast-fails in 1 request
        calls.clear()
        self.lzt._countries_cache.clear()

        async def fake_401(**kwargs):
            calls.append(kwargs.get("country", ""))
            return {"ok": False, "status": 401, "error": "Invalid or expired access token.", "data": {}, "rate_limit": {}}

        self.lzt.search_telegram = fake_401  # type: ignore[method-assign]
        err = await self.lzt.search_telegram_countries(countries=("IN", "US", "BD", "GB"), force=True)
        self.assertFalse(err["ok"])
        self.assertEqual(err["status"], 401)
        self.assertEqual(len(calls), 1)

    async def test_manual_number_order_pending_otp_and_refund(self) -> None:
        await self.db.ensure_user(5001, "Buyer", "buyer")
        await self.db.update_balance(5001, 200.0, "CREDIT", "seed")
        iid = await self.db.add_inventory_item(
            title="India TG",
            country_code="IN",
            country_name="India",
            price_inr=50.0,
            spam_clean=1,
            has_2fa=0,
            is_premium=0,
            secret_payload="+919876543210",
        )
        items = await self.db.query_inventory({"premium": "any"}, search="india")
        self.assertEqual(len(items), 1)

        order = await self.db.purchase_inventory_item(5001, iid, order_status="PENDING")
        self.assertIsInstance(order, dict)
        oid = int(order["order_id"])
        row = await self.db.get_order(oid)
        self.assertEqual(row["status"], "PENDING")
        self.assertEqual(row["server"], "s2")
        self.assertEqual(await self.db.get_balance(5001), 150.0)

        # Refund atomically
        ref = await self.db.settle_refund(oid, "CANCELLED", "MANUAL_REFUND", "test refund")
        self.assertIsNotNone(ref)
        self.assertEqual(await self.db.get_balance(5001), 200.0)

        # Second manual order settled with manual OTP
        iid2 = await self.db.add_inventory_item(
            title="US TG",
            country_code="US",
            country_name="USA",
            price_inr=60.0,
            spam_clean=1,
            has_2fa=0,
            is_premium=0,
            secret_payload="+15550001111",
        )
        order2 = await self.db.purchase_inventory_item(5001, iid2, order_status="PENDING")
        self.assertTrue(await self.db.settle_complete(int(order2["order_id"]), "482910"))
        row2 = await self.db.get_order(int(order2["order_id"]))
        self.assertEqual(row2["status"], "COMPLETED")
        self.assertEqual(row2["otp"], "482910")


if __name__ == "__main__":
    unittest.main()
