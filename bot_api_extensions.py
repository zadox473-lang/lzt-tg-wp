"""Bot API 9.4-10.5 helpers: styled icon buttons, single-download media file_id cache, edit-in-place transitions, and photo-preserving animated PremiumLoader."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import re
import time
from typing import Any, Sequence
from urllib.parse import urljoin

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (
    BufferedInputFile,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    ReactionTypeEmoji,
)

from config import emoji_id, tg_emoji
from database import Database


def icon_button(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    copy_text: str | None = None,
    style: str | None = None,
    emoji_key: str | None = None,
    custom_emoji_id: str | None = None,
) -> InlineKeyboardButton:
    """Build an InlineKeyboardButton supporting Bot API 9.4+ style, icon_custom_emoji_id, and copy_text."""
    kwargs: dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if copy_text is not None:
        kwargs["copy_text"] = CopyTextButton(text=copy_text)

    cid = custom_emoji_id or (emoji_id(emoji_key) if emoji_key else None)
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    if cid:
        kwargs["icon_custom_emoji_id"] = str(cid)

    try:
        return InlineKeyboardButton(**kwargs)
    except Exception:
        kwargs.pop("style", None)
        kwargs.pop("icon_custom_emoji_id", None)
        return InlineKeyboardButton(**kwargs)


async def react_message(bot: Bot, chat_id: int, message_id: int, emoji: str = "⚡") -> None:
    """React cleanly to a key user submission without failing if disallowed."""
    try:
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=emoji)],
        )
    except Exception:
        pass


def _detect_image_ext(data: bytes) -> str | None:
    if len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _extract_html_image_url(html_text: str, base_url: str) -> str | None:
    patterns = (
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<img[^>]+class=["\'][^"\']*media[^"\']*["\'][^>]+src=["\']([^"\']+)["\']',
    )
    for pat in patterns:
        m = re.search(pat, html_text, re.IGNORECASE)
        if m:
            candidate = html.unescape(m.group(1).strip())
            if candidate:
                return urljoin(base_url, candidate)
    return None


class MediaCacheManager:
    """Downloads each image URL at most once, persists Telegram file_id in SQLite, and tracks per-message media."""

    BAD_URL_TTL = 300.0

    def __init__(self, db: Database) -> None:
        self.db = db
        self._session: aiohttp.ClientSession | None = None
        self._mem_file_ids: dict[str, tuple[str, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._bad_urls: dict[str, float] = {}
        self._msg_media: dict[tuple[int, int], tuple[str, str]] = {}

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=10),
                headers={"User-Agent": "Mozilla/5.0 (compatible; RevuletBot/3.0)"},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def _lock_for(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    def is_bad_url(self, url: str) -> bool:
        exp = self._bad_urls.get(url)
        if not exp:
            return False
        if time.time() < exp:
            return True
        self._bad_urls.pop(url, None)
        return False

    def mark_bad_url(self, url: str) -> None:
        self._bad_urls[url] = time.time() + self.BAD_URL_TTL

    def track_message(self, message: Message, cache_key: str, source_url: str) -> None:
        self._msg_media[(message.chat.id, message.message_id)] = (cache_key, source_url)

    def untrack_message(self, chat_id: int, message_id: int) -> None:
        self._msg_media.pop((chat_id, message_id), None)

    def get_tracked_media(self, message: Message | None) -> tuple[str, str] | None:
        if message is None:
            return None
        return self._msg_media.get((message.chat.id, message.message_id))

    def is_same_message_media(self, message: Message, cache_key: str, source_url: str) -> bool:
        return self._msg_media.get((message.chat.id, message.message_id)) == (cache_key, source_url)

    async def invalidate(self, cache_key: str | None = None, url: str | None = None) -> None:
        if cache_key:
            self._mem_file_ids.pop(cache_key, None)
        else:
            self._mem_file_ids.clear()
        if url:
            self._bad_urls.pop(url, None)
        else:
            self._bad_urls.clear()
        await self.db.invalidate_media(cache_key)

    async def _download_image_bytes(self, url: str) -> tuple[bytes, str] | None:
        sess = await self._get_session()
        target = url
        for _ in range(2):
            async with sess.get(target, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=5.0)) as resp:
                if resp.status >= 400:
                    return None
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = await resp.read()
                if len(raw) > 9 * 1024 * 1024:
                    return None
                ext = _detect_image_ext(raw)
                if ext:
                    return raw, ext
                if "html" in ctype or raw[:20].lstrip().startswith(b"<"):
                    html_str = raw.decode("utf-8", errors="replace")
                    extracted = _extract_html_image_url(html_str, str(resp.url))
                    if extracted and extracted != target:
                        target = extracted
                        continue
                return None
        return None

    async def resolve_photo(
        self, cache_key: str, source_url: str
    ) -> str | BufferedInputFile | None:
        """Return cached Telegram file_id or download bytes ONCE for upload; never download twice."""
        clean_url = (source_url or "").strip()
        if not clean_url:
            return None

        # Raw Telegram file_id (e.g. admin uploaded QR 1 photo directly)
        if not clean_url.startswith(("http://", "https://")):
            return clean_url

        mem = self._mem_file_ids.get(cache_key)
        if mem and mem[0] == clean_url and mem[1]:
            return mem[1]

        db_fid = await self.db.get_cached_media(cache_key, clean_url)
        if db_fid:
            self._mem_file_ids[cache_key] = (clean_url, db_fid)
            return db_fid

        if self.is_bad_url(clean_url):
            return None

        async with self._lock_for(cache_key):
            mem2 = self._mem_file_ids.get(cache_key)
            if mem2 and mem2[0] == clean_url and mem2[1]:
                return mem2[1]
            db_fid2 = await self.db.get_cached_media(cache_key, clean_url)
            if db_fid2:
                self._mem_file_ids[cache_key] = (clean_url, db_fid2)
                return db_fid2

            try:
                downloaded = await self._download_image_bytes(clean_url)
            except (asyncio.TimeoutError, aiohttp.ClientError):
                return clean_url
            except Exception:
                self.mark_bad_url(clean_url)
                return None

            if not downloaded:
                self.mark_bad_url(clean_url)
                return None

            raw_bytes, ext = downloaded
            digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
            return BufferedInputFile(raw_bytes, filename=f"{cache_key}_{digest}.{ext}")

    async def remember_sent_photo(
        self, cache_key: str, source_url: str, sent: Message
    ) -> None:
        self.track_message(sent, cache_key, source_url)
        if sent.photo:
            fid = sent.photo[-1].file_id
            self._mem_file_ids[cache_key] = (source_url, fid)
            await self.db.set_cached_media(cache_key, source_url, fid)


def _visible_html_len(text: str) -> int:
    # Telegram checks plain text length after entity parsing (~1024 for captions)
    stripped = re.sub(r"<[^>]+>", "", text)
    return len(html.unescape(stripped))


async def safe_edit_message(
    bot: Bot,
    message: Message | None,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str = "HTML",
    *,
    chat_id: int | None = None,
    media_cache: MediaCacheManager | None = None,
    media_key: str | None = None,
    media_url: str | None = None,
) -> Message:
    """Edit messages cleanly in-place with zero unnecessary deletes, reusing cached Telegram file_ids."""
    target_chat = chat_id or (message.chat.id if message is not None else 0)
    if not target_chat:
        raise ValueError("chat_id or message is required")

    clean_media_url = (media_url or "").strip()
    has_cur_media = bool(
        message is not None
        and (message.photo or message.animation or message.video or message.document)
    )
    fits_caption = _visible_html_len(text) <= 1020

    if clean_media_url and fits_caption:
        effective_key = media_key or f"url_{hashlib.sha256(clean_media_url.encode()).hexdigest()[:12]}"
        photo_source: str | BufferedInputFile | None = (
            await media_cache.resolve_photo(effective_key, clean_media_url)
            if media_cache is not None
            else clean_media_url
        )

        if photo_source is not None:
            cached_fid = (
                photo_source
                if isinstance(photo_source, str) and not photo_source.startswith(("http://", "https://"))
                else None
            )
            msg_fid = message.photo[-1].file_id if (message is not None and message.photo) else None
            for attempt in range(2):
                is_tracked_same = (
                    message is not None
                    and bool(message.photo)
                    and media_cache is not None
                    and (
                        media_cache.is_same_message_media(message, effective_key, clean_media_url)
                        or (cached_fid is not None and msg_fid == cached_fid)
                    )
                )
                # 1. Same cached photo on this message -> edit_message_caption in place (0 deletes, 0 transfers)
                if is_tracked_same and message is not None:
                    if media_cache is not None:
                        media_cache.track_message(message, effective_key, clean_media_url)
                    try:
                        await bot.edit_message_caption(
                            chat_id=target_chat,
                            message_id=message.message_id,
                            caption=text,
                            reply_markup=reply_markup,
                            parse_mode=parse_mode,
                        )
                        return message
                    except TelegramBadRequest as exc:
                        low = str(exc).lower()
                        if "message is not modified" in low:
                            return message
                        if "caption is too long" in low:
                            break
                    except TelegramRetryAfter as exc:
                        await asyncio.sleep(exc.retry_after + 0.5)
                        with contextlib.suppress(Exception):
                            await bot.edit_message_caption(
                                chat_id=target_chat,
                                message_id=message.message_id,
                                caption=text,
                                reply_markup=reply_markup,
                                parse_mode=parse_mode,
                            )
                            return message

                # 2. Message already has media (e.g. store_banner -> qr1 -> store_banner) -> swap via edit_message_media
                if message is not None and has_cur_media:
                    try:
                        edited = await bot.edit_message_media(
                            chat_id=target_chat,
                            message_id=message.message_id,
                            media=InputMediaPhoto(
                                media=photo_source,
                                caption=text,
                                parse_mode=parse_mode,
                            ),
                            reply_markup=reply_markup,
                        )
                        if isinstance(edited, Message) or (hasattr(edited, "chat") and hasattr(edited, "message_id")):
                            if media_cache is not None:
                                await media_cache.remember_sent_photo(effective_key, clean_media_url, edited)
                            return edited
                        if media_cache is not None:
                            media_cache.track_message(message, effective_key, clean_media_url)
                        return message
                    except TelegramBadRequest as exc:
                        low = str(exc).lower()
                        if "message is not modified" in low:
                            return message
                        if "caption is too long" in low:
                            break
                        if (
                            ("wrong file identifier" in low or "failed to get http url" in low)
                            and attempt == 0
                            and media_cache is not None
                        ):
                            await media_cache.invalidate(effective_key)
                            photo_source = await media_cache.resolve_photo(effective_key, clean_media_url)
                            if photo_source is None:
                                break
                            continue
                    except Exception:
                        pass

                # 3. Current message is text-only (or no message yet): replace once with photo card so future clicks edit in place
                if message is not None:
                    if media_cache is not None:
                        media_cache.untrack_message(target_chat, message.message_id)
                    with contextlib.suppress(Exception):
                        await bot.delete_message(chat_id=target_chat, message_id=message.message_id)
                    message = None

                try:
                    sent = await bot.send_photo(
                        chat_id=target_chat,
                        photo=photo_source,
                        caption=text,
                        reply_markup=reply_markup,
                        parse_mode=parse_mode,
                    )
                    if media_cache is not None:
                        await media_cache.remember_sent_photo(effective_key, clean_media_url, sent)
                    return sent
                except TelegramBadRequest as exc:
                    low = str(exc).lower()
                    if "caption is too long" in low:
                        break
                    if (
                        ("wrong file identifier" in low or "failed to get http url" in low)
                        and attempt == 0
                        and media_cache is not None
                    ):
                        await media_cache.invalidate(effective_key)
                        photo_source = await media_cache.resolve_photo(effective_key, clean_media_url)
                        if photo_source is None:
                            break
                        continue
                    if media_cache is not None:
                        media_cache.mark_bad_url(clean_media_url)
                    break
                except Exception:
                    if media_cache is not None:
                        media_cache.mark_bad_url(clean_media_url)
                    break

    # Text-only target (or caption exceeded 1020 chars / image unavailable)
    if message is None:
        return await bot.send_message(
            chat_id=target_chat, text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )

    if has_cur_media:
        if media_cache is not None:
            media_cache.untrack_message(target_chat, message.message_id)
        with contextlib.suppress(Exception):
            await bot.delete_message(chat_id=target_chat, message_id=message.message_id)
        return await bot.send_message(
            chat_id=target_chat, text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )

    try:
        await bot.edit_message_text(
            chat_id=target_chat,
            message_id=message.message_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
        return message
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return message
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after + 0.5)
        with contextlib.suppress(Exception):
            await bot.edit_message_text(
                chat_id=target_chat,
                message_id=message.message_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
            return message
    with contextlib.suppress(Exception):
        await bot.delete_message(chat_id=target_chat, message_id=message.message_id)
    return await bot.send_message(
        chat_id=target_chat, text=text, reply_markup=reply_markup, parse_mode=parse_mode
    )



class PremiumLoader:
    """Animated <blockquote> progress card that edits in place (keeping cached banner photo when attached)."""

    _BAR_FRAMES = ("▰▱▱▱▱▱", "▰▰▱▱▱▱", "▰▰▰▱▱▱", "▰▰▰▰▱▱", "▰▰▰▰▰▱", "▰▰▰▰▰▰")
    _ICON_CYCLE = ("bolt", "sparkle", "globe", "diamond")

    def __init__(
        self,
        bot: Bot,
        chat_id: int,
        title: str,
        steps: Sequence[str] = ("Connecting...", "Processing request...", "Finalizing..."),
        interval: float = 0.9,
        source_message: Message | None = None,
        media_cache: MediaCacheManager | None = None,
        media_key: str | None = None,
        media_url: str | None = None,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.title = title
        self.steps = list(steps) or ["Processing..."]
        self.interval = max(0.6, interval)
        self.source_message = source_message
        self.media_cache = media_cache
        self.media_key = media_key
        self.media_url = (media_url or "").strip()
        if not self.media_url and media_cache is not None:
            tracked = media_cache.get_tracked_media(source_message)
            if tracked:
                self.media_key, self.media_url = tracked
        self.message: Message | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._finished = False

    def _render(self, tick: int) -> str:
        icon = tg_emoji(self._ICON_CYCLE[tick % len(self._ICON_CYCLE)])
        bar = self._BAR_FRAMES[min(tick, len(self._BAR_FRAMES) - 1)]
        step_text = self.steps[min(tick, len(self.steps) - 1)]
        return (
            f"<blockquote>{icon} <b>{html.escape(self.title)}</b>\n"
            f"<code>{bar}</code>\n"
            f"<i>{html.escape(step_text)}</i></blockquote>"
        )

    async def __aenter__(self) -> "PremiumLoader":
        initial = self._render(0)
        if self.source_message is not None:
            self.message = await safe_edit_message(
                self.bot,
                self.source_message,
                initial,
                media_cache=self.media_cache,
                media_key=self.media_key,
                media_url=self.media_url or None,
            )
        else:
            if self.media_url and self.media_cache is not None:
                self.message = await safe_edit_message(
                    self.bot,
                    None,
                    initial,
                    chat_id=self.chat_id,
                    media_cache=self.media_cache,
                    media_key=self.media_key,
                    media_url=self.media_url,
                )
            else:
                try:
                    self.message = await self.bot.send_message(
                        self.chat_id, initial, parse_mode="HTML"
                    )
                except Exception:
                    self.message = None
        self._task = asyncio.create_task(self._animate())
        return self

    async def _animate(self) -> None:
        tick = 1
        while not self._stopped and self.message is not None:
            await asyncio.sleep(self.interval)
            if self._stopped:
                break
            body = self._render(tick)
            with contextlib.suppress(Exception):
                if self.message.photo:
                    await self.bot.edit_message_caption(
                        chat_id=self.chat_id,
                        message_id=self.message.message_id,
                        caption=body,
                        parse_mode="HTML",
                    )
                else:
                    await self.bot.edit_message_text(
                        chat_id=self.chat_id,
                        message_id=self.message.message_id,
                        text=body,
                        parse_mode="HTML",
                    )
            tick += 1

    async def finish(
        self,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        parse_mode: str = "HTML",
        *,
        media_key: str | None = None,
        media_url: str | None = None,
    ) -> Message:
        self._stopped = True
        self._finished = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        eff_key = media_key if media_url is not None else self.media_key
        eff_url = media_url if media_url is not None else self.media_url
        if self.message is not None:
            return await safe_edit_message(
                self.bot,
                self.message,
                text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                media_cache=self.media_cache,
                media_key=eff_key,
                media_url=eff_url or None,
            )
        return await safe_edit_message(
            self.bot,
            None,
            text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            chat_id=self.chat_id,
            media_cache=self.media_cache,
            media_key=eff_key,
            media_url=eff_url or None,
        )

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if not self._finished and exc is not None and self.message is not None:
            with contextlib.suppress(Exception):
                await self.finish(
                    f"{tg_emoji('cross')} <b>Operation failed</b>\n"
                    f"<blockquote>{html.escape(str(exc)[:240])}</blockquote>"
                )


def premium_loader(
    bot: Bot,
    chat_id: int,
    title: str,
    steps: Sequence[str] = ("Connecting...", "Processing request...", "Finalizing..."),
    interval: float = 0.9,
    source_message: Message | None = None,
    media_cache: MediaCacheManager | None = None,
    media_key: str | None = None,
    media_url: str | None = None,
) -> PremiumLoader:
    return PremiumLoader(
        bot=bot,
        chat_id=chat_id,
        title=title,
        steps=steps,
        interval=interval,
        source_message=source_message,
        media_cache=media_cache,
        media_key=media_key,
        media_url=media_url,
    )
