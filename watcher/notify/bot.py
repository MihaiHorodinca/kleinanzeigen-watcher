"""The Telegram bot for one chat, private or group: commands, feedback buttons and sending."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Protocol

from pydantic import SecretStr
from telegram import (
    CallbackQuery, InlineKeyboardMarkup, InputFile, LinkPreviewOptions, Message, Update,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, ChatMigrated, InvalidToken, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, TypeHandler, filters,
)
from telegram.request import BaseRequest, HTTPXRequest

from ..collector.links import extract_url, is_allowed_url
from ..config import BERLIN, Settings
from ..models import AdSummary
from ..storage import repo
from ..storage.db import Database
from . import cards
from .base import SendError
from .searches import Asking, SearchDialogs

if TYPE_CHECKING:
    from ..collector.check import Checked
    from ..collector.links import Query
    from ..collector.preview import Preview

log = logging.getLogger(__name__)

COMMANDS = {
    "add": "Add a search: /add kommode bis 50, or a link",
    "searches": "List and edit searches (/searches archived)",
    "status": "Last run, today's numbers, paused or not",
    "pause": "Stop collecting and notifying",
    "resume": "Clear pause and backoff, run now",
    "run": "Start one run now",
    "today": "Today's sent matches",
    "export": "All searches as a JSON file",
    "test": "Send a sample card",
    "cancel": "Stop the current step",
    "help": "Show the commands",
}
RETRY_SECONDS = (5, 15, 60, 300)
ANSWER_SECONDS = 600  # in a group, how long plain text can still answer an open step


class Controls(Protocol):
    async def run_now(self) -> bool:
        """Start a run in the background. False if one is already going."""

    async def set_paused(self, paused: bool) -> None:
        """False also clears the backoff."""


class TelegramBot:
    """Implements `Notifier`. Set `controls` and `check` before `start()`.

    `check` loads the results for the search builder. Without it only links are accepted.
    """

    check: Callable[[Query], Awaitable[Checked]] | None = None

    def __init__(
        self,
        token: str | SecretStr,
        chat_id: int,
        db: Database,
        settings: Settings,
        preview: Callable[[str], Awaitable[Preview]],
        controls: Controls | None = None,
        *,
        min_interval: float = 1.0,
        request: BaseRequest | None = None,
    ):
        self._token = token.get_secret_value() if isinstance(token, SecretStr) else token
        self.chat_id = self._configured_chat = chat_id
        self._ignored_groups: set[int] = set()
        self._opener: tuple[int, float] | None = None  # who opened the step in progress, and when
        self.db = db
        self.settings = settings
        self.preview = preview
        self.controls = controls
        self._min_interval = min_interval
        self._send_lock = asyncio.Lock()
        self._next_send = 0.0
        self._reconnect: asyncio.Task | None = None
        self.dialogs = SearchDialogs(self)
        # httpx logs every request URL, and Telegram's URLs contain the token.
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.app = (
            Application.builder().token(self._token).job_queue(None)
            .request(request or HTTPXRequest(connect_timeout=10, read_timeout=20))
            .get_updates_request(request or HTTPXRequest(connect_timeout=10, read_timeout=20))
            .build()
        )
        self._add_handlers()

    @property
    def is_group(self) -> bool:
        return self.chat_id < 0

    @property
    def how_to_add(self) -> str:
        if self.is_group:
            return "Add one like this: /add kommode bis 50 20 km"
        return "Send me what you are looking for, like: kommode bis 50 20 km"

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Start polling in the running loop. Raises InvalidToken; an outage is retried in the background."""
        old, _, new = (await repo.kv_get(self.db, "chat_moved") or "").partition(":")
        if old == str(self._configured_chat):  # .env still has the ID from before the move
            self.chat_id = int(new)
        try:
            await self._connect()
        except InvalidToken:
            # PTB puts the token itself in this message.
            raise InvalidToken("Telegram rejected TELEGRAM_BOT_TOKEN") from None
        except TelegramError as e:
            log.warning("Telegram is unreachable, retrying in the background: %s", self._redact(e))
            self._reconnect = asyncio.create_task(self._keep_connecting(), name="telegram-reconnect")

    async def stop(self) -> None:
        if self._reconnect:
            self._reconnect.cancel()
            await asyncio.gather(self._reconnect, return_exceptions=True)
        if self.app.updater.running:
            await self.app.updater.stop()
        if self.app.running:
            await self.app.stop()
        await self.app.shutdown()
        await self.app.bot.shutdown()  # app.shutdown() skips this when startup never completed

    async def _connect(self) -> None:
        await self.app.initialize()
        if not self.app.running:
            await self.app.start()
        await self.app.updater.start_polling(
            allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY],
            error_callback=lambda e: log.warning("Polling failed: %s", self._redact(e)),
        )
        try:
            await self.app.bot.set_my_commands(list(COMMANDS.items()))
        except TelegramError as e:
            log.warning("Could not register the command menu: %s", self._redact(e))

    async def _keep_connecting(self) -> None:
        attempt = 0
        while True:
            await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
            attempt += 1
            try:
                await self._connect()
            except InvalidToken:
                log.critical("Telegram rejected TELEGRAM_BOT_TOKEN; the bot is off until it is fixed")
                return
            except TelegramError as e:
                log.warning("Telegram is still unreachable: %s", self._redact(e))
            else:
                log.info("Connected to Telegram")
                return

    def _redact(self, error: object) -> str:
        return str(error).replace(self._token, "<token>")

    # ------------------------------------------------------------ sending

    async def send_card(self, search_name: str, ad: AdSummary) -> int:
        html = cards.card_html(search_name, ad, repo.now_utc())
        keyboard = cards.card_keyboard(ad)
        if ad.thumb_url:
            try:
                message = await self._send(lambda: self.app.bot.send_photo(
                    self.chat_id, ad.thumb_url, caption=html, parse_mode=ParseMode.HTML, reply_markup=keyboard))
                return message.message_id
            except SendError as e:
                # Telegram has many wordings for an unusable photo. If the photo was not the
                # problem, the text is rejected too and that error counts.
                if not isinstance(e.__cause__, BadRequest):
                    raise
                log.info("Photo of ad %s rejected, sending text: %s", ad.ad_id, e)
        return await self.send_text(html, keyboard)

    async def send_text(self, html: str, keyboard: InlineKeyboardMarkup | None = None) -> int:
        message = await self._send(lambda: self.app.bot.send_message(
            self.chat_id, html, parse_mode=ParseMode.HTML, reply_markup=keyboard,
            link_preview_options=LinkPreviewOptions(is_disabled=True)))
        return message.message_id

    async def _send(self, call: Callable[[], Awaitable[Message]]) -> Message:
        """Every message to the chat goes through here. `call` must read `self.chat_id` when called."""
        try:
            return await self._send_once(call)
        except SendError as e:
            if not isinstance(e.__cause__, ChatMigrated):
                raise
            moved = await self._move(e.__cause__.new_chat_id)
        message = await self._send_once(call)
        if moved:
            await self._announce_move()
        return message

    async def _move(self, new_id: int) -> bool:
        """Telegram gave the group a new ID. False if that is already known."""
        if new_id == self.chat_id:
            return False
        await repo.kv_set(self.db, chat_moved=f"{self._configured_chat}:{new_id}")
        self.chat_id = new_id
        log.warning("Telegram gave the group a new ID; TELEGRAM_CHAT_ID in .env is out of date")
        return True

    async def _announce_move(self) -> None:
        try:
            await self._send_once(lambda: self.app.bot.send_message(
                self.chat_id, f"ℹ️ Telegram gave this group a new ID: {self.chat_id}\nEverything keeps working. "
                              "Please put it into .env as TELEGRAM_CHAT_ID when you can."))
        except SendError as e:
            log.warning("Could not announce the new group ID: %s", e)

    async def _send_once(self, call: Callable[[], Awaitable[Message]]) -> Message:
        """One per second, errors as SendError."""
        loop = asyncio.get_running_loop()
        async with self._send_lock:
            await asyncio.sleep(max(0.0, self._next_send - loop.time()))
            try:
                return await call()
            except TelegramError as e:
                # BadRequest is a NetworkError in this library, but it is a rejection.
                network = isinstance(e, (NetworkError, RetryAfter)) and not isinstance(e, BadRequest)
                raise SendError(f"{type(e).__name__}: {self._redact(e)}", counts=not network,
                                retry_after=_retry_after(e)) from e
            finally:
                self._next_send = loop.time() + self._min_interval

    async def edit(self, query: CallbackQuery, html: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
        """Replace the text of the tapped message."""
        await self.edit_message(query.message.message_id, html, keyboard)

    async def edit_message(self, message_id: int, html: str, keyboard: InlineKeyboardMarkup | None = None) -> int:
        """Replace a message's text, or send a new one if it can't be edited. Returns the id that now shows it."""
        try:
            await self.app.bot.edit_message_text(
                html, self.chat_id, message_id, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                link_preview_options=LinkPreviewOptions(is_disabled=True))
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                return await self.send_text(html, keyboard)
        return message_id

    # ------------------------------------------------------------ handlers

    def _add_handlers(self) -> None:
        add = self.app.add_handler
        add(TypeHandler(Update, self._guard), group=-1)
        add(CommandHandler("cancel", self._cancel))
        for name in COMMANDS.keys() - {"cancel"}:
            add(CommandHandler(name, self._command(getattr(self, f"_cmd_{name}"))))
        add(CommandHandler("start", self._command(self._cmd_help)))
        add(MessageHandler(filters.COMMAND, self._unknown))
        add(MessageHandler(filters.TEXT | filters.CAPTION, self._on_text))
        add(CallbackQueryHandler(self._on_callback))
        self.app.add_error_handler(self._on_error)

    async def _guard(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        chat, message = update.effective_chat, update.message
        if chat and message:  # both groups, old and new, report a move
            new_id = message.migrate_to_chat_id if chat.id == self.chat_id else (
                chat.id if message.migrate_from_chat_id == self.chat_id else None)
            if new_id:
                if await self._move(new_id):
                    await self._announce_move()
                raise ApplicationHandlerStop
        if chat is None or chat.id != self.chat_id:
            if chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) and chat.id not in self._ignored_groups:
                self._ignored_groups.add(chat.id)
                log.info("Ignoring a group that is not TELEGRAM_CHAT_ID: %s", chat.id)
            raise ApplicationHandlerStop

    @asynccontextmanager
    async def _tracked(self, update: Update) -> AsyncIterator[None]:
        """Remembers who opened the step in progress. Someone else's tap on 👍 must not change that."""
        before, waited = self.dialogs.pending, self.dialogs.awaits_text
        try:
            yield
        finally:
            user = update.effective_user.id if update.effective_user else 0
            changed = self.dialogs.pending is not before or self.dialogs.awaits_text != waited
            if changed or self._opener is None or self._opener[0] == user:
                self._opener = user, time.monotonic()

    def _is_for_bot(self, message: Message, text: str) -> bool:
        """In a group people also talk to each other; only some text is meant for the bot."""
        if not self.is_group:
            return True
        reply, user = message.reply_to_message, message.from_user.id if message.from_user else 0
        if reply:
            answers = self.dialogs.takes_reply and self._is_own_question(reply)
        else:
            who, since = self._opener or (None, 0.0)
            answers = self.dialogs.awaits_text and who == user and time.monotonic() - since < ANSWER_SECONDS
        if url := extract_url(text):
            if answers and self.dialogs.awaits_link:
                return True
            return is_allowed_url(url) and "/s-anzeige/" not in url  # single ads are shared to talk about them
        return answers

    def _is_own_question(self, message: Message) -> bool:
        """From this bot, and not an ad card: replies to those are about the ad."""
        buttons = message.reply_markup.inline_keyboard if message.reply_markup else ()
        is_card = any((b.callback_data or "").startswith("fb:") for row in buttons for b in row)
        return bool(message.from_user) and message.from_user.id == self.app.bot.id and not is_card

    def _command(self, handler: Callable[[str], Awaitable[None]]):
        """Any command ends the step in progress. The handler gets the text after the command."""
        async def run(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
            async with self._tracked(update):
                self.dialogs.cancel()
                _, *rest = (update.message.text or "").split(maxsplit=1) or [""]
                await handler(rest[0].strip() if rest else "")
        return run

    async def _on_text(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        text = update.message.text or update.message.caption or ""
        if self._is_for_bot(update.message, text):
            async with self._tracked(update):
                await self.dialogs.on_text(text)

    async def _on_callback(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        data = query.data or ""
        toast: str | None = "Something went wrong"
        try:
            if m := re.fullmatch(r"fb:([^:]+):(up|down)", data):
                toast = await self._feedback(query, m[1], m[2])
            else:
                async with self._tracked(update):
                    toast = await self.dialogs.on_button(query, data)
        finally:
            try:
                await query.answer(toast)
            except TelegramError as e:  # too old, or a network hiccup; the work itself is done
                log.info("Could not answer a button: %s", self._redact(e))

    async def _feedback(self, query: CallbackQuery, ad_id: str, rating: str) -> str:
        stored = await repo.add_feedback(self.db, ad_id, rating)
        markup = query.message.reply_markup if isinstance(query.message, Message) else None
        if markup and (url := markup.inline_keyboard[0][0].url):
            try:
                await query.edit_message_reply_markup(cards.rating_keyboard(ad_id, url, rating))
            except TelegramError as e:  # tapped the same button again, or offline
                log.debug("Keyboard unchanged: %s", self._redact(e))
        if not stored:
            return "Sample card, nothing saved" if ad_id == cards.SAMPLE_AD_ID else "This ad is no longer stored"
        return "Saved 👍" if rating == "up" else "Saved 👎"

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        if isinstance(error, (SendError, TelegramError)):
            log.warning("Telegram call failed: %s: %s", type(error).__name__, self._redact(error))
            return
        log.error("Bot handler failed\n%s", self._redact("".join(traceback.format_exception(error))))
        if isinstance(update, Update):
            try:
                await self.send_text("⚠️ Something went wrong. The details are in the log.")
            except SendError as e:
                log.warning("Could not report the failure: %s", e)

    # ------------------------------------------------------------ commands

    async def is_paused(self) -> bool:
        return await repo.kv_get(self.db, "paused") == "1"

    async def _cmd_add(self, args: str) -> None:
        if args:
            await self.dialogs.start(args)
        else:
            await self.send_text("Send me what you are looking for, like: kommode bis 50. "
                                 "Or share a Kleinanzeigen search link.")
            self.dialogs.pending = Asking()

    async def _cmd_searches(self, args: str) -> None:
        await self.dialogs.show_list(archived=args.lower() == "archived")

    async def _cmd_status(self, _: str) -> None:
        row = await repo.last_run(self.db)
        await self.send_text(cards.status_html(
            dict(row) if row else None, await repo.day_counts(self.db, _berlin_midnight()),
            paused=await self.is_paused(), backoff_until=repo.parse_ts(await repo.kv_get(self.db, "backoff_until")),
            now=repo.now_utc()))

    async def _cmd_pause(self, _: str) -> None:
        await self.controls.set_paused(True)
        await self.send_text("⏸ Paused. Nothing is collected or sent until /resume.")

    async def _cmd_resume(self, _: str) -> None:
        await self.controls.set_paused(False)
        started = await self.controls.run_now()
        await self.send_text("▶️ Resumed, " + ("checking now." if started else "a run is already going."))

    async def _cmd_run(self, _: str) -> None:
        if await self.is_paused():
            await self.send_text("⏸ The watcher is paused. Use /resume, which also runs once.")
            return
        started = await self.controls.run_now()
        await self.send_text("🔎 Run started." if started else "A run is already going.")

    async def _cmd_today(self, _: str) -> None:
        items = await repo.sent_since(self.db, _berlin_midnight())
        if not items:
            await self.send_text("No matches sent today.")
            return
        for html in cards.summary_html(items, f"Today: {len(items)} sent"):
            await self.send_text(html)

    async def _cmd_export(self, _: str) -> None:
        data = json.dumps(await repo.export_searches(self.db), ensure_ascii=False, indent=2).encode()
        name = f"searches-{datetime.now(BERLIN):%Y-%m-%d}.json"
        await self._send(lambda: self.app.bot.send_document(self.chat_id, InputFile(data, filename=name)))

    async def _cmd_test(self, _: str) -> None:
        await self.send_card("Test", cards.sample_ad(repo.now_utc()))

    async def _cancel(self, _: Update, __: ContextTypes.DEFAULT_TYPE) -> None:
        await self.send_text("Cancelled." if self.dialogs.cancel() else "Nothing to cancel.")

    async def _cmd_help(self, _: str) -> None:
        lines = [f"/{name} – {escape(text)}" for name, text in COMMANDS.items()]
        await self.send_text(f"{self.how_to_add}. Or share a Kleinanzeigen search link.\n\n" + "\n".join(lines))

    async def _unknown(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _, _, addressee = update.message.text.split(maxsplit=1)[0].partition("@")
        if not addressee or addressee.lower() == self.app.bot.username.lower():  # else it is for another bot
            await self._command(self._cmd_unknown)(update, context)

    async def _cmd_unknown(self, _: str) -> None:
        await self.send_text("I don't know that command. See /help.")


def _retry_after(error: TelegramError) -> float | None:
    if not isinstance(error, RetryAfter):
        return None
    wait = error.retry_after
    return wait.total_seconds() if isinstance(wait, timedelta) else float(wait)


def _berlin_midnight() -> datetime:
    return datetime.now(BERLIN).replace(hour=0, minute=0, second=0, microsecond=0)
