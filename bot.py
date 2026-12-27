"""Entry point for the Revulet Digital Store & LZT Market API Edition Telegram Bot (aiogram 3)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    ChatMemberUpdated,
    ErrorEvent,
    Message,
    TelegramObject,
)

from admin_handlers import build_admin_router
from bot_api_extensions import MediaCacheManager
from config import Settings
from database import Database
from handlers import build_user_router
from market_handlers import build_market_router
from providers import GitHubBackupService, LztMarketClient, TigerSMSClient
from worker import BackgroundWorkers

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("revulet-lzt-market-bot")


class ThrottleMiddleware(BaseMiddleware):
    """Per-user anti-spam cooldown middleware."""

    def __init__(self, cooldown_sec: float = 0.7) -> None:
        self.cooldown_sec = max(0.0, cooldown_sec)
        self._last_seen: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None and self.cooldown_sec > 0:
            # Never drop payment screenshots or admin QR uploads due to quick double-send cooldown
            if isinstance(event, Message) and (event.photo or event.document):
                return await handler(event, data)
            now = time.monotonic()
            prev = self._last_seen.get(user.id, 0.0)
            if now - prev < self.cooldown_sec:
                return None
            self._last_seen[user.id] = now
        return await handler(event, data)


async def register_commands(bot: Bot, db: Database, settings: Settings) -> None:
    """Register left-corner '/' menu commands for users and separate admin scope for owners."""
    user_commands = [
        BotCommand(command="start", description="Start the bot"),
        BotCommand(command="balance", description="Check wallet Balance "),
        BotCommand(command="recharge", description="Deposit Funds Into Wallet"),
        BotCommand(command="refer", description="Invite friends & earn bonus"),
        BotCommand(command="redeem", description="Redeem a promo code"),
        BotCommand(command="cancel", description="Cancel Running process"),
    ]
    await bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())

    admin_commands = [
        *user_commands,
        BotCommand(command="admin", description="Open owner control panel"),
    ]
    for aid in await db.admin_ids():
        try:
            await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=aid))
        except Exception as exc:
            logger.debug("Skipping scoped commands for %s: %s", aid, exc)


async def main() -> None:
    settings = Settings.from_env()
    if not settings.bot_token or "PASTE_YOUR" in settings.bot_token or "YOUR_TELEGRAM" in settings.bot_token:
        raise RuntimeError("BOT_TOKEN is missing or placeholder in .env")

    db = Database(settings)
    await db.connect()

    sms = TigerSMSClient(settings.sms_api_key, settings.sms_base_url, db)
    gh = GitHubBackupService(db, settings.github_token, settings.github_repo)
    lzt = LztMarketClient(db, settings.lzt_status_url)
    media = MediaCacheManager(db)

    # Auto-restore on fresh VPS if DB is empty and GitHub backup is configured
    users_count = int((await db.fetch_one("SELECT COUNT(*) c FROM users"))["c"])
    if users_count == 0 and await gh.is_configured():
        try:
            stats = await gh.restore()
            logger.info("Auto-restored backup from GitHub: %s", stats)
        except Exception as exc:
            logger.warning("Auto-restore skipped: %s", exc)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.message.middleware(ThrottleMiddleware(settings.command_cooldown_sec))
    dp.callback_query.middleware(ThrottleMiddleware(max(0.25, settings.command_cooldown_sec * 0.5)))

    @dp.my_chat_member()
    async def on_my_chat_member(event: ChatMemberUpdated) -> None:
        logger.debug("Chat member update in %s: %s", event.chat.id, event.new_chat_member.status)

    @dp.errors()
    async def on_global_error(event: ErrorEvent) -> bool:
        exc = event.exception
        logger.exception("Unhandled dispatcher error: %s", exc)
        try:
            await db.log_event("ERROR", "dispatcher", f"{type(exc).__name__}: {str(exc)[:420]}")
        except Exception:
            pass
        return True

    dp.include_router(build_admin_router(db, sms, gh, lzt, media, settings))
    dp.include_router(build_market_router(db, lzt, media, settings))
    dp.include_router(build_user_router(db, sms, media, settings))

    workers = BackgroundWorkers(bot, db, sms, gh, settings.backup_interval_min)
    try:
        await register_commands(bot, db, settings)
        workers.start()
        me = await bot.get_me()
        logger.info("%s running as @%s (%s)", settings.bot_name, me.username, me.id)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await workers.stop()
        await sms.close()
        await lzt.close()
        await media.close()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        import uvloop  # type: ignore

        uvloop.install()
    except Exception:
        pass
    asyncio.run(main())
