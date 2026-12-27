"""Background async workers: Server 1 OTP watcher & auto-refund, low-balance monitor, daily IST report, and GitHub incremental backup."""

from __future__ import annotations

import asyncio
import time

from aiogram import Bot

from config import tg_emoji
from database import Database, ist_date
from handlers import cancel_and_refund_order, deliver_otp_order, notify_admins
from providers import GitHubBackupService, TigerSMSClient


class BackgroundWorkers:
    def __init__(
        self,
        bot: Bot,
        db: Database,
        sms: TigerSMSClient,
        gh: GitHubBackupService,
        backup_interval_min: int = 10,
    ) -> None:
        self.bot = bot
        self.db = db
        self.sms = sms
        self.gh = gh
        self.backup_interval_min = max(2, backup_interval_min)
        self._tasks: list[asyncio.Task[None]] = []
        self._expiry_fails: dict[int, int] = {}

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self.order_watcher_loop(), name="order-watcher"),
            asyncio.create_task(self.monitor_loop(), name="monitor-worker"),
            asyncio.create_task(self.backup_loop(), name="backup-worker"),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _watch_one(self, oid: int) -> None:
        order = await self.db.get_order(oid)
        if not order or order["status"] != "PENDING" or order["server"] != "s1":
            return
        state, code = await self.sms.get_status(str(order["activation_id"]))
        if state == "OK" and code:
            await deliver_otp_order(self.bot, self.db, self.sms, order, code)
            return
        if state == "CANCEL":
            refunded = await self.db.settle_refund(oid, "CANCELLED", "REFUND", "Cancelled by provider")
            if refunded:
                try:
                    await self.bot.send_message(
                        refunded["user_id"],
                        f"{tg_emoji('cross')} <b>Order Cancelled</b>\n{tg_emoji('phone')} <code>+{refunded['phone']}</code>\n"
                        f"{tg_emoji('money')} ₹{refunded['cost']:.2f} refunded to your wallet.",
                    )
                except Exception:
                    pass
            return
        exp = float(order["expires_at"] or 0)
        if exp and time.time() >= exp:
            force = self._expiry_fails.get(oid, 0) >= 3
            res, info = await cancel_and_refund_order(
                self.bot,
                self.db,
                self.sms,
                oid,
                "EXPIRED",
                "AUTO_REFUND",
                "No OTP - auto refund",
                force=force,
            )
            if res == "REFUNDED":
                self._expiry_fails.pop(oid, None)
                try:
                    await self.bot.send_message(
                        info["user_id"],
                        f"{tg_emoji('warn')} <b>No OTP Received</b>\n{tg_emoji('phone')} <code>+{info['phone']}</code>\n"
                        f"{tg_emoji('money')} <b>₹{info['cost']:.2f}</b> automatically refunded to your wallet.",
                    )
                except Exception:
                    pass
            elif res == "ERROR":
                self._expiry_fails[oid] = self._expiry_fails.get(oid, 0) + 1

    async def order_watcher_loop(self) -> None:
        while True:
            try:
                rows = await self.db.fetch_all(
                    "SELECT order_id FROM orders WHERE status = 'PENDING' AND server = 's1'"
                )
                if rows and self.sms.configured:
                    await asyncio.gather(*(self._watch_one(int(r["order_id"])) for r in rows))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.db.log_event("ERROR", "watcher", str(exc)[:300])
            await asyncio.sleep(5)

    async def monitor_loop(self) -> None:
        await asyncio.sleep(20)
        last_alert = 0.0
        while True:
            try:
                if self.sms.configured:
                    bal = await self.sms.get_balance()
                    threshold = await self.db.get_float_setting("low_balance_usd", 2.0)
                    if bal < threshold and time.time() - last_alert > 6 * 3600:
                        last_alert = time.time()
                        await notify_admins(
                            self.bot,
                            self.db,
                            f"{tg_emoji('warn')} <b>Low SMS Provider Balance</b>\nBalance: <b>${bal:.2f}</b>\nTop up soon!",
                        )
                if (await self.db.get_setting("daily_report", "1")) != "0":
                    today = ist_date()
                    last = await self.db.get_setting("last_report_day", "")
                    if last != today:
                        await self.db.set_setting("last_report_day", today)
                        if last:
                            report = await self.db.build_daily_report(ist_date(1))
                            await notify_admins(self.bot, self.db, report)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.db.log_event("WARN", "monitor", str(exc)[:300])
            await asyncio.sleep(600)

    async def backup_loop(self) -> None:
        await asyncio.sleep(30)
        fails = 0
        while True:
            try:
                if (await self.db.get_setting("backup_auto", "1")) != "0" and await self.gh.is_configured():
                    ok, msg = await self.gh.run_backup()
                    if ok:
                        fails = 0
                    else:
                        fails += 1
                        if fails == 3:
                            await notify_admins(
                                self.bot,
                                self.db,
                                f"{tg_emoji('warn')} <b>GitHub Backup failing (3x)</b>\n<code>{msg[:200]}</code>",
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.db.log_event("WARN", "backup", str(exc)[:300])
            await asyncio.sleep(self.backup_interval_min * 60)
