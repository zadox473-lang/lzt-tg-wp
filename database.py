"""Async SQLite (WAL mode) database with forward migrations, serialized transaction lock, media cache, LZT Market settings, and Fernet encryption."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite
from cryptography.fernet import Fernet, InvalidToken

from config import PLAN_TIERS, Settings


class SecretBox:
    """Fernet encryption wrapper using env key or persisted 0600 local key file."""

    def __init__(self, key: str = "", key_file: str = ".secret.key") -> None:
        raw_key = key.strip().encode("utf-8") if key else b""
        if not raw_key:
            path = Path(key_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                raw_key = path.read_bytes().strip()
            else:
                raw_key = Fernet.generate_key()
                path.write_bytes(raw_key)
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
        self._fernet = Fernet(raw_key)

    def encrypt(self, value: str) -> str:
        if not value:
            return ""
        return self._fernet.encrypt(value.encode("utf-8")).decode("utf-8")

    def decrypt(self, token: str) -> str:
        if not token:
            return ""
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            return ""


def ist_date(days_ago: int = 0) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800 - days_ago * 86400))


def now_utc() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())


class Database:
    """WAL-mode aiosqlite database managing users, plans, orders, inventory, deposits, promos, media cache, and settings."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path = settings.db_path
        self.secret_box = SecretBox(settings.encryption_key, settings.key_file)
        self._conn: aiosqlite.Connection | None = None
        self._tx_lock = asyncio.Lock()

    async def connect(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path, timeout=30, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA busy_timeout=30000")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._init_schema()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Serialize BEGIN IMMEDIATE transactions so concurrent coroutines never nest transactions."""
        async with self._tx_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                await self.conn.execute("COMMIT")
            except Exception:
                await self.conn.execute("ROLLBACK")
                raise

    async def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
            cols = {row["name"] for row in await cur.fetchall()}
        if column not in cols:
            await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                balance REAL DEFAULT 0.0,
                tos_accepted INTEGER DEFAULT 0,
                s2_risk_accepted INTEGER DEFAULT 0,
                banned INTEGER DEFAULT 0,
                referred_by INTEGER,
                plan_key TEXT DEFAULT 'free',
                plan_expires_at REAL DEFAULT 0,
                joined TEXT DEFAULT (datetime('now')),
                last_seen TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS services (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                emoji TEXT DEFAULT '📱',
                enabled INTEGER DEFAULT 1,
                margin REAL,
                sort INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS orders (
                order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                server TEXT DEFAULT 's1',
                service TEXT NOT NULL,
                country TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                activation_id TEXT DEFAULT '',
                cost REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                otp TEXT DEFAULT '',
                payload_enc TEXT DEFAULT '',
                expires_at REAL,
                refunded INTEGER DEFAULT 0,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS inventory_items (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                country_code TEXT DEFAULT 'US',
                country_name TEXT DEFAULT 'United States',
                price_inr REAL NOT NULL,
                spam_clean INTEGER DEFAULT 1,
                has_2fa INTEGER DEFAULT 0,
                is_premium INTEGER DEFAULT 0,
                origin TEXT DEFAULT 'Organic',
                dc TEXT DEFAULT 'DC1',
                mail_bound INTEGER DEFAULT 0,
                has_gifts INTEGER DEFAULT 0,
                has_admin INTEGER DEFAULT 0,
                secret_payload_enc TEXT NOT NULL,
                notes TEXT DEFAULT '',
                status TEXT DEFAULT 'AVAILABLE',
                sold_to INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                type TEXT NOT NULL,
                note TEXT DEFAULT '',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS deposits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                method TEXT DEFAULT 'UPI',
                reference TEXT DEFAULT '',
                screenshot_file_id TEXT DEFAULT '',
                screenshot_kind TEXT DEFAULT 'photo',
                status TEXT DEFAULT 'PENDING',
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                amount REAL NOT NULL,
                max_uses INTEGER DEFAULT 0,
                used INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1,
                created DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS promo_uses (
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (code, user_id)
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS user_filters (
                user_id INTEGER PRIMARY KEY,
                spam TEXT DEFAULT 'clean',
                password TEXT DEFAULT 'no_2fa',
                premium TEXT DEFAULT 'non_prem',
                origin TEXT DEFAULT 'any',
                dc TEXT DEFAULT 'any',
                sort_order TEXT DEFAULT 'cheapest'
            );
            CREATE TABLE IF NOT EXISTS media_cache (
                cache_key TEXT PRIMARY KEY,
                source_url TEXT NOT NULL,
                file_id TEXT NOT NULL,
                content_hash TEXT DEFAULT '',
                updated_at REAL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS backup_state (
                key TEXT PRIMARY KEY,
                hash TEXT
            );
            CREATE TABLE IF NOT EXISTS safety_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT DEFAULT 'INFO',
                source TEXT DEFAULT 'bot',
                detail TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        await self._ensure_column("users", "full_name", "TEXT DEFAULT ''")
        await self._ensure_column("users", "s2_risk_accepted", "INTEGER DEFAULT 0")
        await self._ensure_column("users", "banned", "INTEGER DEFAULT 0")
        await self._ensure_column("users", "referred_by", "INTEGER")
        await self._ensure_column("users", "plan_key", "TEXT DEFAULT 'free'")
        await self._ensure_column("users", "plan_expires_at", "REAL DEFAULT 0")
        await self._ensure_column("users", "joined", "TEXT")
        await self._ensure_column("users", "last_seen", "TEXT")

        await self._ensure_column("orders", "server", "TEXT DEFAULT 's1'")
        await self._ensure_column("orders", "otp", "TEXT DEFAULT ''")
        await self._ensure_column("orders", "payload_enc", "TEXT DEFAULT ''")
        await self._ensure_column("orders", "expires_at", "REAL")
        await self._ensure_column("orders", "refunded", "INTEGER DEFAULT 0")

        await self._ensure_column("deposits", "method", "TEXT DEFAULT 'UPI'")
        await self._ensure_column("deposits", "reference", "TEXT DEFAULT ''")
        await self._ensure_column("deposits", "screenshot_file_id", "TEXT DEFAULT ''")
        await self._ensure_column("deposits", "screenshot_kind", "TEXT DEFAULT 'photo'")

        await self.conn.execute(
            "UPDATE orders SET expires_at = strftime('%s','now') + 600 "
            "WHERE status = 'PENDING' AND server = 's1' AND expires_at IS NULL"
        )

        cur = await self.conn.execute("SELECT COUNT(*) FROM services")
        if (await cur.fetchone())[0] == 0:
            await self.conn.executemany(
                "INSERT INTO services (code, name, emoji, enabled, sort) VALUES (?,?,?,1,?)",
                [
                    ("wa", "WhatsApp", "🟢", 1),
                    ("tg", "Telegram", "✈️", 2),
                    ("ig", "Instagram", "📸", 3),
                ],
            )

        defaults = {
            "margin": str(self.settings.default_margin_inr),
            "usd_to_inr": str(self.settings.default_usd_to_inr),
            "rub_to_inr": str(self.settings.default_rub_to_inr),
            "lzt_margin_pct": str(self.settings.default_lzt_margin_pct),
            "qr1": self.settings.default_qr1,
            "qr2": self.settings.default_qr2,
            "upi_id": self.settings.default_upi_id,
            "store_banner_url": self.settings.store_banner_url,
            "admin_banner_url": self.settings.admin_banner_url,
            "fj_channels": ",".join(self.settings.force_join_chats),
            "fj_links": ",".join(self.settings.force_join_links),
            "fj_enabled": "1" if self.settings.force_join_chats else "0",
            "otp_timeout": "10",
            "maintenance": "0",
            "backup_auto": "1",
            "ref_percent": "3",
            "min_deposit": "10",
            "low_balance_usd": "2",
            "daily_report": "1",
            "proof_channel": "",
            "stars_enabled": "0",
            "lzt_api_url": self.settings.lzt_api_url,
            "lzt_ssl_verify": "1" if self.settings.lzt_ssl_verify else "0",
        }
        for k, v in defaults.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, str(v))
            )

        for aid in self.settings.admin_ids:
            await self.conn.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (aid,))

    # ---------- generic helpers ----------
    async def fetch_one(self, query: str, args: tuple[Any, ...] = ()) -> aiosqlite.Row | None:
        async with self.conn.execute(query, args) as cur:
            return await cur.fetchone()

    async def fetch_all(self, query: str, args: tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        async with self.conn.execute(query, args) as cur:
            return list(await cur.fetchall())

    async def execute(self, query: str, args: tuple[Any, ...] = ()) -> aiosqlite.Cursor:
        return await self.conn.execute(query, args)

    async def log_event(self, level: str, source: str, detail: str) -> None:
        await self.execute(
            "INSERT INTO safety_logs (level, source, detail) VALUES (?,?,?)",
            (level[:16], source[:32], detail[:500]),
        )

    # ---------- media file_id cache (never download twice) ----------
    async def get_cached_media(self, cache_key: str, expected_url: str) -> str | None:
        row = await self.fetch_one(
            "SELECT source_url, file_id FROM media_cache WHERE cache_key = ?",
            (cache_key,),
        )
        if not row:
            return None
        if str(row["source_url"]) != expected_url or not row["file_id"]:
            return None
        return str(row["file_id"])

    async def set_cached_media(
        self, cache_key: str, source_url: str, file_id: str, content_hash: str = ""
    ) -> None:
        await self.execute(
            "INSERT OR REPLACE INTO media_cache (cache_key, source_url, file_id, content_hash, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (cache_key, source_url, file_id, content_hash, time.time()),
        )

    async def invalidate_media(self, cache_key: str | None = None) -> None:
        if cache_key:
            await self.execute("DELETE FROM media_cache WHERE cache_key = ?", (cache_key,))
        else:
            await self.execute("DELETE FROM media_cache")

    # ---------- settings ----------
    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self.fetch_one("SELECT value FROM settings WHERE key = ?", (key,))
        return str(row["value"]) if row and row["value"] is not None else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, str(value)),
        )

    async def get_float_setting(self, key: str, default: float) -> float:
        raw = await self.get_setting(key, str(default))
        try:
            return float(raw)
        except (ValueError, TypeError):
            return default

    async def get_secret_setting(self, key: str) -> str:
        enc = await self.get_setting(key, "")
        if not enc:
            return ""
        dec = self.secret_box.decrypt(enc)
        return dec if dec else enc

    async def set_secret_setting(self, key: str, value: str) -> None:
        await self.set_setting(key, self.secret_box.encrypt(value) if value else "")

    async def get_sms_api_key(self) -> str:
        """Tiger SMS / Any OTP API key — DB secret first, else .env SMS_API_KEY."""
        db_key = (await self.get_secret_setting("sms_api_key")).strip()
        return db_key or (self.settings.sms_api_key or "").strip()

    async def get_lzt_token(self) -> str:
        db_tok = (await self.get_secret_setting("lzt_token")).strip()
        return db_tok or self.settings.lzt_token

    async def get_usd_to_inr(self) -> float:
        val = await self.get_float_setting("usd_to_inr", self.settings.default_usd_to_inr)
        return val if val > 0 else self.settings.default_usd_to_inr

    async def get_rub_to_inr(self) -> float:
        val = await self.get_float_setting("rub_to_inr", self.settings.default_rub_to_inr)
        return val if val > 0 else self.settings.default_rub_to_inr

    async def get_lzt_margin_pct(self) -> float:
        val = await self.get_float_setting("lzt_margin_pct", self.settings.default_lzt_margin_pct)
        return max(0.0, min(200.0, val))

    async def get_margin(self, service: str | None = None) -> float:
        if service:
            row = await self.fetch_one("SELECT margin FROM services WHERE code = ?", (service,))
            if row and row["margin"] is not None:
                return float(row["margin"])
        return await self.get_float_setting("margin", self.settings.default_margin_inr)

    async def get_otp_timeout_min(self) -> int:
        val = await self.get_float_setting("otp_timeout", 10)
        return max(2, min(60, int(val)))

    # ---------- admins ----------
    async def is_admin(self, uid: int) -> bool:
        if uid in self.settings.admin_ids:
            return True
        row = await self.fetch_one("SELECT 1 FROM admins WHERE user_id = ?", (uid,))
        return row is not None

    async def admin_ids(self) -> set[int]:
        rows = await self.fetch_all("SELECT user_id FROM admins")
        return set(self.settings.admin_ids) | {int(r["user_id"]) for r in rows}

    # ---------- users & plans ----------
    async def ensure_user(
        self,
        user_id: int,
        full_name: str = "",
        username: str | None = None,
        referred_by: int | None = None,
    ) -> tuple[aiosqlite.Row, bool]:
        clean_name = (full_name or "").strip()[:120]
        clean_username = (username or "").lstrip("@").strip()[:64]
        existing = await self.fetch_one("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        is_new = existing is None
        if is_new:
            ref_val = None
            if referred_by and referred_by != user_id:
                ref_row = await self.fetch_one(
                    "SELECT user_id FROM users WHERE user_id = ?", (referred_by,)
                )
                if ref_row:
                    ref_val = referred_by
            await self.execute(
                "INSERT INTO users (user_id, full_name, username, referred_by, joined, last_seen) "
                "VALUES (?, ?, ?, ?, datetime('now'), datetime('now'))",
                (user_id, clean_name or f"User {user_id}", clean_username, ref_val),
            )
        else:
            await self.execute(
                "UPDATE users SET "
                "full_name = CASE WHEN ? != '' THEN ? ELSE full_name END, "
                "username = CASE WHEN ? != '' THEN ? ELSE username END, "
                "last_seen = datetime('now') "
                "WHERE user_id = ?",
                (clean_name, clean_name, clean_username, clean_username, user_id),
            )
        row = await self.fetch_one("SELECT * FROM users WHERE user_id = ?", (user_id,))
        assert row is not None
        return row, is_new

    async def get_user(self, user_id: int) -> aiosqlite.Row | None:
        return await self.fetch_one("SELECT * FROM users WHERE user_id = ?", (user_id,))

    def effective_plan(self, user_row: aiosqlite.Row | dict[str, Any]) -> str:
        pkey = str(user_row["plan_key"] or "free")
        exp = float(user_row["plan_expires_at"] or 0)
        if pkey != "free" and (exp == 0 or exp > time.time()) and pkey in PLAN_TIERS:
            return pkey
        return "free"

    async def set_user_plan(self, user_id: int, plan_key: str, extra_days: int | None = None) -> None:
        tier = PLAN_TIERS.get(plan_key, PLAN_TIERS["free"])
        if tier.key == "free":
            await self.execute(
                "UPDATE users SET plan_key = 'free', plan_expires_at = 0 WHERE user_id = ?",
                (user_id,),
            )
            return
        days = extra_days if extra_days is not None else tier.days
        row = await self.get_user(user_id)
        base = time.time()
        if row and row["plan_key"] == tier.key and float(row["plan_expires_at"] or 0) > base:
            base = float(row["plan_expires_at"])
        exp = base + days * 86400
        await self.execute(
            "UPDATE users SET plan_key = ?, plan_expires_at = ? WHERE user_id = ?",
            (tier.key, exp, user_id),
        )

    async def get_balance(self, user_id: int) -> float:
        row = await self.fetch_one("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        return float(row["balance"]) if row else 0.0

    async def update_balance(
        self, user_id: int, amount: float, ttype: str = "MANUAL", note: str = ""
    ) -> float:
        async with self.transaction():
            await self.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id)
            )
            await self.execute(
                "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                (user_id, amount, ttype, note[:200]),
            )
        return await self.get_balance(user_id)

    async def deduct_balance(self, user_id: int, amount: float, ttype: str, note: str) -> bool:
        async with self.transaction():
            cur = await self.execute(
                "UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
                (amount, user_id, amount - 0.0001),
            )
            if cur.rowcount != 1:
                return False
            await self.execute(
                "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                (user_id, -amount, ttype, note[:200]),
            )
            return True

    # ---------- services (Server 1) ----------
    async def get_services(self, enabled_only: bool = True) -> list[dict[str, Any]]:
        q = (
            "SELECT code, name, emoji, enabled, margin, sort FROM services"
            + (" WHERE enabled = 1" if enabled_only else "")
            + " ORDER BY sort, code"
        )
        rows = await self.fetch_all(q)
        return [dict(r) for r in rows]

    async def get_service(self, code: str) -> dict[str, Any] | None:
        row = await self.fetch_one(
            "SELECT code, name, emoji, enabled, margin, sort FROM services WHERE code = ?", (code,)
        )
        return dict(row) if row else None

    # ---------- orders (Server 1, Server 2, & LZT Market) ----------
    async def get_order(self, order_id: int) -> dict[str, Any] | None:
        row = await self.fetch_one("SELECT * FROM orders WHERE order_id = ?", (order_id,))
        return dict(row) if row else None

    async def create_lzt_order(
        self,
        user_id: int,
        item_id: int,
        title: str,
        country: str,
        phone: str,
        cost_inr: float,
        secret_payload: str,
    ) -> int:
        enc = self.secret_box.encrypt(secret_payload)
        cur = await self.execute(
            "INSERT INTO orders (user_id, server, service, country, phone, activation_id, cost, status, payload_enc) "
            "VALUES (?, 'lzt', ?, ?, ?, ?, ?, 'COMPLETED', ?)",
            (user_id, title[:60], country[:24], phone[:40], str(item_id), round(cost_inr, 2), enc),
        )
        return int(cur.lastrowid)

    async def settle_complete(self, order_id: int, otp: str) -> bool:
        cur = await self.execute(
            "UPDATE orders SET status = 'COMPLETED', otp = ? "
            "WHERE order_id = ? AND status = 'PENDING'",
            (otp, order_id),
        )
        return cur.rowcount == 1

    async def settle_refund(
        self, order_id: int, final_status: str, ttype: str, note: str
    ) -> dict[str, Any] | None:
        async with self.transaction():
            cur = await self.execute(
                "UPDATE orders SET status = ?, refunded = 1 "
                "WHERE order_id = ? AND status = 'PENDING'",
                (final_status, order_id),
            )
            if cur.rowcount != 1:
                return None
            row = await self.fetch_one(
                "SELECT user_id, cost, phone FROM orders WHERE order_id = ?", (order_id,)
            )
            assert row is not None
            uid, cost, phone = int(row["user_id"]), float(row["cost"]), str(row["phone"])
            await self.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?", (cost, uid)
            )
            await self.execute(
                "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                (uid, cost, ttype, f"{note} · +{phone}"[:200]),
            )
            return {"user_id": uid, "cost": cost, "phone": phone}

    # ---------- deposits ----------
    async def create_deposit(
        self,
        user_id: int,
        amount: float,
        method: str = "UPI QR 1",
        reference: str = "",
        screenshot_file_id: str = "",
        screenshot_kind: str = "photo",
    ) -> int:
        kind = screenshot_kind if screenshot_kind in ("photo", "document") else "photo"
        cur = await self.execute(
            "INSERT INTO deposits (user_id, amount, method, reference, screenshot_file_id, screenshot_kind) "
            "VALUES (?,?,?,?,?,?)",
            (
                user_id,
                amount,
                method[:32],
                reference[:240],
                screenshot_file_id[:256],
                kind,
            ),
        )
        return int(cur.lastrowid)

    async def settle_deposit(self, dep_id: int, new_status: str) -> dict[str, Any] | None:
        pct = await self.get_float_setting("ref_percent", 3.0)
        async with self.transaction():
            cur = await self.execute(
                "UPDATE deposits SET status = ? WHERE id = ? AND status = 'PENDING'",
                (new_status, dep_id),
            )
            if cur.rowcount != 1:
                return None
            drow = await self.fetch_one(
                "SELECT user_id, amount, method, screenshot_file_id, screenshot_kind FROM deposits WHERE id = ?",
                (dep_id,),
            )
            assert drow is not None
            uid = int(drow["user_id"])
            amount = float(drow["amount"])
            method = str(drow["method"])
            res: dict[str, Any] = {
                "user_id": uid,
                "amount": amount,
                "method": method,
                "screenshot_file_id": str(drow["screenshot_file_id"] or ""),
                "screenshot_kind": str(drow["screenshot_kind"] or "photo"),
                "ref_id": None,
                "bonus": 0.0,
                "balance": 0.0,
            }
            if new_status == "APPROVED":
                await self.execute(
                    "UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, uid)
                )
                await self.execute(
                    "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                    (uid, amount, "DEPOSIT", f"{method} Deposit #{dep_id} approved"),
                )
                urow = await self.fetch_one(
                    "SELECT referred_by, balance FROM users WHERE user_id = ?", (uid,)
                )
                if urow:
                    res["balance"] = float(urow["balance"])
                    ref_id = urow["referred_by"]
                    if ref_id and pct > 0:
                        bonus = round(amount * pct / 100.0, 2)
                        if bonus > 0:
                            c2 = await self.execute(
                                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                                (bonus, ref_id),
                            )
                            if c2.rowcount == 1:
                                await self.execute(
                                    "INSERT INTO transactions (user_id, amount, type, note) "
                                    "VALUES (?,?,?,?)",
                                    (
                                        int(ref_id),
                                        bonus,
                                        "REFERRAL",
                                        f"{pct:g}% of deposit #{dep_id} by {uid}",
                                    ),
                                )
                                res["ref_id"] = int(ref_id)
                                res["bonus"] = bonus
            return res

    # ---------- promo codes ----------
    async def redeem_promo(self, user_id: int, raw_code: str) -> tuple[str, float]:
        code = raw_code.strip().upper()
        if not code:
            return "INVALID", 0.0
        async with self.transaction():
            prow = await self.fetch_one(
                "SELECT amount, max_uses, used, active FROM promo_codes WHERE code = ?", (code,)
            )
            if not prow or not prow["active"]:
                return "INVALID", 0.0
            amount = float(prow["amount"])
            max_uses = int(prow["max_uses"])
            used = int(prow["used"])
            if max_uses and used >= max_uses:
                return "FULL", 0.0
            try:
                await self.execute(
                    "INSERT INTO promo_uses (code, user_id) VALUES (?, ?)", (code, user_id)
                )
            except aiosqlite.IntegrityError:
                return "USED", 0.0
            c2 = await self.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id)
            )
            if c2.rowcount != 1:
                raise RuntimeError("User missing during promo redemption")
            await self.execute(
                "UPDATE promo_codes SET used = used + 1 WHERE code = ?", (code,)
            )
            await self.execute(
                "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                (user_id, amount, "PROMO", f"Promo {code}"),
            )
            return "OK", amount

    async def generate_promo_code(self) -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        return "".join(secrets.choice(alphabet) for _ in range(8))

    # ---------- Server 2 inventory & filters ----------
    async def get_filters(self, user_id: int) -> dict[str, str]:
        row = await self.fetch_one("SELECT * FROM user_filters WHERE user_id = ?", (user_id,))
        if not row:
            return {
                "spam": "clean",
                "password": "no_2fa",
                "premium": "non_prem",
                "origin": "any",
                "dc": "any",
                "sort_order": "cheapest",
            }
        return dict(row)

    async def update_filter(self, user_id: int, field: str, value: str) -> dict[str, str]:
        allowed = {"spam", "password", "premium", "origin", "dc", "sort_order"}
        if field not in allowed:
            raise ValueError(f"Unsupported filter field: {field}")
        cur_f = await self.get_filters(user_id)
        cur_f[field] = value
        await self.execute(
            "INSERT OR REPLACE INTO user_filters "
            "(user_id, spam, password, premium, origin, dc, sort_order) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                user_id,
                cur_f["spam"],
                cur_f["password"],
                cur_f["premium"],
                cur_f["origin"],
                cur_f["dc"],
                cur_f["sort_order"],
            ),
        )
        return cur_f

    async def add_inventory_item(
        self,
        title: str,
        country_code: str,
        country_name: str,
        price_inr: float,
        secret_payload: str,
        spam_clean: int = 1,
        has_2fa: int = 0,
        is_premium: int = 0,
        origin: str = "Organic",
        dc: str = "DC1",
        notes: str = "",
    ) -> int:
        enc = self.secret_box.encrypt(secret_payload)
        cur = await self.execute(
            "INSERT INTO inventory_items "
            "(title, country_code, country_name, price_inr, spam_clean, has_2fa, is_premium, "
            "origin, dc, secret_payload_enc, notes, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,'AVAILABLE')",
            (
                title[:80],
                country_code.upper()[:4],
                country_name[:50],
                round(price_inr, 2),
                int(bool(spam_clean)),
                int(bool(has_2fa)),
                int(bool(is_premium)),
                origin[:24],
                dc.upper()[:10],
                enc,
                notes[:240],
            ),
        )
        return int(cur.lastrowid)

    async def query_inventory(
        self,
        filters: dict[str, str],
        search: str = "",
    ) -> list[dict[str, Any]]:
        clauses = ["status = 'AVAILABLE'"]
        params: list[Any] = []
        if filters.get("spam") == "clean":
            clauses.append("spam_clean = 1")
        if filters.get("password") == "no_2fa":
            clauses.append("has_2fa = 0")
        elif filters.get("password") == "with_2fa":
            clauses.append("has_2fa = 1")
        if filters.get("premium") == "non_prem":
            clauses.append("is_premium = 0")
        elif filters.get("premium") == "prem":
            clauses.append("is_premium = 1")
        if filters.get("origin") and filters["origin"] != "any":
            clauses.append("LOWER(origin) = ?")
            params.append(filters["origin"].lower())
        if filters.get("dc") and filters["dc"] != "any":
            clauses.append("UPPER(dc) = ?")
            params.append(filters["dc"].upper())
        if search:
            clauses.append("(LOWER(country_name) LIKE ? OR LOWER(title) LIKE ? OR LOWER(country_code) LIKE ?)")
            pat = f"%{search.lower()}%"
            params.extend([pat, pat, pat])

        sort_map = {
            "cheapest": "price_inr ASC, item_id DESC",
            "expensive": "price_inr DESC, item_id DESC",
            "newest": "item_id DESC",
        }
        order_by = sort_map.get(filters.get("sort_order", "cheapest"), sort_map["cheapest"])
        sql = f"SELECT * FROM inventory_items WHERE {' AND '.join(clauses)} ORDER BY {order_by}"
        rows = await self.fetch_all(sql, tuple(params))
        return [dict(r) for r in rows]

    async def purchase_inventory_item(
        self,
        user_id: int,
        item_id: int,
        discount_pct: float = 0.0,
        order_status: str = "PENDING",
    ) -> dict[str, Any] | tuple[str, str]:
        safe_status = order_status if order_status in ("PENDING", "COMPLETED") else "PENDING"
        async with self.transaction():
            item = await self.fetch_one(
                "SELECT * FROM inventory_items WHERE item_id = ? AND status = 'AVAILABLE'",
                (item_id,),
            )
            if not item:
                return "SOLD", "This item is no longer available."
            raw_price = float(item["price_inr"])
            final_price = round(raw_price * (1.0 - max(0.0, min(50.0, discount_pct)) / 100.0), 2)
            cur = await self.execute(
                "UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?",
                (final_price, user_id, final_price - 0.0001),
            )
            if cur.rowcount != 1:
                return "BALANCE", f"Insufficient balance. Need ₹{final_price:.2f}."
            c2 = await self.execute(
                "UPDATE inventory_items SET status = 'SOLD', sold_to = ? "
                "WHERE item_id = ? AND status = 'AVAILABLE'",
                (user_id, item_id),
            )
            if c2.rowcount != 1:
                raise RuntimeError("Inventory lock race")
            payload_enc = str(item["secret_payload_enc"])
            await self.execute(
                "INSERT INTO transactions (user_id, amount, type, note) VALUES (?,?,?,?)",
                (user_id, -final_price, "PURCHASE", f"Manual #{item_id} · {item['title']}"[:200]),
            )
            ocur = await self.execute(
                "INSERT INTO orders (user_id, server, service, country, phone, activation_id, cost, status, payload_enc) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    user_id,
                    "s2",
                    str(item["title"])[:60],
                    str(item["country_code"]),
                    str(item["country_name"]),
                    str(item_id),
                    final_price,
                    safe_status,
                    payload_enc,
                ),
            )
            return {
                "order_id": int(ocur.lastrowid),
                "item_id": item_id,
                "title": str(item["title"]),
                "country_code": str(item["country_code"]),
                "country_name": str(item["country_name"]),
                "price": final_price,
                "secret_payload": self.secret_box.decrypt(payload_enc),
            }

    # ---------- backup snapshot collection ----------
    async def collect_backup_data(self) -> dict[str, dict[str, Any]]:
        users = [dict(r) for r in await self.fetch_all("SELECT * FROM users")]
        orders_map: dict[int, list[dict[str, Any]]] = {}
        tx_map: dict[int, list[dict[str, Any]]] = {}
        dep_map: dict[int, list[dict[str, Any]]] = {}
        for o in await self.fetch_all("SELECT * FROM orders"):
            orders_map.setdefault(int(o["user_id"]), []).append(dict(o))
        for t in await self.fetch_all("SELECT * FROM transactions"):
            tx_map.setdefault(int(t["user_id"]), []).append(dict(t))
        for d in await self.fetch_all("SELECT * FROM deposits"):
            dep_map.setdefault(int(d["user_id"]), []).append(dict(d))

        files: dict[str, dict[str, Any]] = {}
        for u in users:
            uid = int(u["user_id"])
            files[f"users/{uid}.json"] = {
                "v": 2,
                "user": u,
                "orders": orders_map.get(uid, []),
                "transactions": tx_map.get(uid, []),
                "deposits": dep_map.get(uid, []),
            }
        settings_rows = await self.fetch_all("SELECT key, value FROM settings")
        clean_settings = {
            str(r["key"]): str(r["value"])
            for r in settings_rows
            if not str(r["key"]).startswith(("gh_", "bk_", "lolz_token", "lzt_token"))
        }
        files["meta/settings.json"] = {
            "v": 2,
            "settings": clean_settings,
            "admins": [int(r["user_id"]) for r in await self.fetch_all("SELECT user_id FROM admins")],
            "services": [dict(r) for r in await self.fetch_all("SELECT * FROM services")],
            "promo_codes": [dict(r) for r in await self.fetch_all("SELECT * FROM promo_codes")],
            "promo_uses": [dict(r) for r in await self.fetch_all("SELECT * FROM promo_uses")],
            "inventory_items": [dict(r) for r in await self.fetch_all("SELECT * FROM inventory_items")],
        }
        return files

    @staticmethod
    def payload_hash(payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def build_daily_report(self, day: str) -> str:
        from config import tg_emoji

        d = "date(timestamp, '+330 minutes') = ?"
        nu = int((await self.fetch_one("SELECT COUNT(*) c FROM users WHERE date(joined, '+330 minutes') = ?", (day,)))["c"])
        done = await self.fetch_one(
            f"SELECT COUNT(*) c, COALESCE(SUM(cost),0) s FROM orders WHERE status='COMPLETED' AND {d}", (day,)
        )
        ref = await self.fetch_one(
            f"SELECT COUNT(*) c, COALESCE(SUM(cost),0) s FROM orders WHERE status IN ('CANCELLED','EXPIRED') AND {d}", (day,)
        )
        dep = await self.fetch_one(
            f"SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM transactions WHERE type='DEPOSIT' AND {d}", (day,)
        )
        bonus = float((await self.fetch_one(
            f"SELECT COALESCE(SUM(amount),0) s FROM transactions WHERE type IN ('REFERRAL','PROMO') AND {d}", (day,)
        ))["s"])
        top = await self.fetch_one(
            f"SELECT service, COUNT(*) c FROM orders WHERE status='COMPLETED' AND {d} GROUP BY service ORDER BY c DESC LIMIT 1", (day,)
        )
        pend = int((await self.fetch_one("SELECT COUNT(*) c FROM orders WHERE status='PENDING'"))["c"])
        return (
            f"{tg_emoji('stats')} <b>DAILY REPORT</b> — {day}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji('user')} New users: <b>{nu}</b>\n"
            f"{tg_emoji('check')} Completed orders: <b>{done['c']}</b> · ₹{float(done['s']):.2f}\n"
            f"{tg_emoji('bolt')} Refunded orders: <b>{ref['c']}</b> · ₹{float(ref['s']):.2f}\n"
            f"{tg_emoji('card')} Deposits: <b>{dep['c']}</b> · ₹{float(dep['s']):.2f}\n"
            f"{tg_emoji('gift')} Referral + promo: ₹{bonus:.2f}\n"
            f"{tg_emoji('crown')} Top item: <b>{top['service'] if top else '—'}</b>\n"
            f"{tg_emoji('sparkle')} Pending now: <b>{pend}</b>"
        )
