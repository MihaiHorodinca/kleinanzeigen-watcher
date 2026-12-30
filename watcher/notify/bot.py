"""The Discord bot for one server: channels, cards, ratings and the control panel. dialogs.py has the forms."""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Protocol

import aiohttp
import discord

from .. import streak
from ..config import BERLIN, Settings
from ..distance import Point
from ..models import AdSummary, Search, SearchState
from ..scorer import month
from ..storage import repo
from ..storage.db import Database
from . import cards
from .base import SendError
from .builder import Builder
from .dialogs import BasicsForm, TasteForm, WhyForm, failed, private, show_search

if TYPE_CHECKING:
    from ..collector.check import Checked
    from ..collector.links import Query
    from ..collector.preview import Preview

log = logging.getLogger(__name__)
GOOD_FROM = 4  # a score that counts as "we would like it"; from the test on 2026-12-30 (spec, V1.2)
RETRY_SECONDS = (5, 15, 60, 300)
READY_SECONDS = 20  # how long a message waits for the connection before it goes back to the queue
OLD_RATINGS = {"up": "like", "down": "pass"}  # on cards from before 2026-12-30
CATEGORY, ARCHIVE, CONTROL = "Kleinanzeigen", "Archive", "control"
OFFLINE = (OSError, aiohttp.ClientError, asyncio.TimeoutError, discord.GatewayNotFound, discord.DiscordServerError)


class Controls(Protocol):
    async def run_now(self) -> bool:
        """Start a run in the background. False if one is already going."""

    async def set_paused(self, paused: bool) -> None:
        """False also clears the backoff."""


def channel_name(search_name: str) -> str:
    """The way Discord writes channel names, so that comparing them works."""
    return re.sub(r"[^\w]+", "-", search_name.lower()).strip("-_")[:90] or "search"


class DiscordBot:
    """Implements `Notifier`. Set `controls` before `start()`."""

    def __init__(self, token: str, server_id: int, db: Database, settings: Settings,
                 preview: Callable[[str], Awaitable[Preview]], check: Callable[[Query], Awaitable[Checked]],
                 controls: Controls | None = None, *, home: Point | None = None,
                 client: discord.Client | None = None):
        self._token, self.server_id = token, server_id
        self.db, self.settings, self.controls, self._home = db, settings, controls, home
        self.builder = Builder(db, settings.search_defaults, preview, check)
        # Only the list of servers and channels: buttons and forms arrive without any permission to read messages.
        # No max_ratelimit_timeout: it refuses every request whose limit resets later, even with plenty left,
        # and creating channels has a limit per day.
        self.client = client or discord.Client(
            intents=discord.Intents(guilds=True), allowed_mentions=discord.AllowedMentions.none())
        for handler in (self.on_ready, self.on_guild_join, self.on_interaction):
            self.client.event(handler)
        self._ready = asyncio.Event()
        self._connection: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._creating = asyncio.Lock()
        self._refreshing = asyncio.Lock()

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Connect in the background. Raises LoginFailure; an outage is retried."""
        try:
            await self.client.login(self._token)
        except OFFLINE as e:
            log.warning("Discord is unreachable, retrying in the background: %s", e)
            self._connection = asyncio.create_task(self._keep_connecting(), name="discord")
        else:
            self._connection = asyncio.create_task(self._connect(), name="discord")

    async def _connect(self) -> None:
        try:
            await self.client.connect()  # reconnects by itself
        except Exception:
            log.critical("the connection to Discord ended for good; the bot is off until a restart", exc_info=True)

    async def _keep_connecting(self) -> None:
        attempt = 0
        while True:
            await asyncio.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
            attempt += 1
            try:
                await self.client.login(self._token)
            except discord.LoginFailure:
                log.critical("Discord rejected DISCORD_BOT_TOKEN; the bot is off until it is fixed")
                return
            except OFFLINE as e:
                log.warning("Discord is still unreachable: %s", e)
            else:
                await self._connect()
                return

    async def stop(self) -> None:
        tasks = [t for t in (self._connection, *self._tasks) if t]
        await self.client.close()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def on_ready(self) -> None:
        """After every new connection, not only the first."""
        guild = self.client.get_guild(self.server_id)
        if guild is None:
            log.error("The bot is not in the server DISCORD_SERVER_ID. Invite it; docs/deployment.md says how.")
            return
        try:
            for s in await repo.list_searches(self.db, SearchState.ACTIVE, SearchState.PAUSED):
                await self._search_channel(guild, s)
        except discord.DiscordException as e:
            log.error("could not set up the server: %s", e)
        await self.refresh()
        log.info("connected to Discord")
        self._ready.set()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        if guild.id == self.server_id:
            await self.on_ready()

    # ------------------------------------------------------------ channels

    async def _guild(self) -> discord.Guild:
        try:
            async with asyncio.timeout(READY_SECONDS):
                await self._ready.wait()
        except TimeoutError:
            pass
        guild = self.client.get_guild(self.server_id)
        if guild is None or not self._ready.is_set():
            raise SendError("not connected to the Discord server", counts=False)
        return guild

    async def _kept(self, guild: discord.Guild, key: str, create: Callable[[], Awaitable]):
        """A category or channel of ours by its stored ID, created when it is missing."""
        found = guild.get_channel(int(await repo.kv_get(self.db, key) or 0))
        if found is None:
            found = await create()
            await repo.kv_set(self.db, **{key: str(found.id)})
        return found

    async def _category(self, guild: discord.Guild, archive: bool = False):
        key, name = ("discord_archive", ARCHIVE) if archive else ("discord_category", CATEGORY)
        return await self._kept(guild, key, lambda: guild.create_category(name))

    async def _control(self, guild: discord.Guild):
        async with self._creating:
            category = await self._category(guild)
            return await self._kept(guild, "discord_control", lambda: guild.create_text_channel(CONTROL, category=category))

    async def _search_channel(self, guild: discord.Guild, s: Search):
        """Its channel, created when it has none or somebody deleted it."""
        async with self._creating:
            s = await repo.get_search(self.db, s.id)  # someone else may just have created it
            channel = guild.get_channel(s.channel_id or 0)
            if channel is None:
                category = await self._category(guild, s.state is SearchState.ARCHIVED)
                channel = await guild.create_text_channel(channel_name(s.name), category=category)
                await repo.set_channel(self.db, s.id, channel.id)
            return channel

    def place_channel(self, search_id: int) -> None:
        """Give the channel the search's current name and category, in the background:
        Discord allows only two renames in 10 minutes."""
        task = asyncio.create_task(self._place_channel(search_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _place_channel(self, search_id: int) -> None:
        try:
            guild, s = await self._guild(), await repo.get_search(self.db, search_id)
            channel = await self._search_channel(guild, s)
            async with self._creating:
                category = await self._category(guild, s.state is SearchState.ARCHIVED)
            changes = {}
            if channel.name != channel_name(s.name):
                changes["name"] = channel_name(s.name)
            if channel.category_id != category.id:
                changes["category"] = category
            if changes:
                await channel.edit(**changes)
        except (discord.DiscordException, SendError, *OFFLINE) as e:
            log.warning("could not rename or move the channel of search %s: %s", search_id, e)

    # ------------------------------------------------------------ sending

    async def send_card(self, search_id: int, ad: AdSummary) -> int:
        s = await repo.get_search(self.db, search_id)
        silent = bool(ad.score) and ad.score.value < self.settings.scoring.silent_below and not ad.score.bargain

        async def send(photo: bool) -> int:
            return await self._send(s, view=cards.card_view(ad, self._home, photo=photo), silent=silent)
        try:
            return await send(True)
        except SendError as e:
            if not cards.photos(ad) or not e.counts:
                raise
            # If the photos were not the problem, the text is rejected too and that error counts.
            log.info("card of ad %s rejected, trying without its photos: %s", ad.ad_id, e)
            return await send(False)

    async def send_text(self, search_id: int | None, text: str, *, silent: bool = False) -> int:
        s = await repo.get_search(self.db, search_id) if search_id else None
        return await self._send(s, cards.esc(cards.clip(text, 1500)), silent=silent)

    async def _send(self, s: Search | None, content: str | None = None, **kw) -> int:
        """Errors as SendError. Only a rejected message counts: with a missing permission or channel it waits."""
        guild = await self._guild()
        try:
            channel = await (self._search_channel(guild, s) if s else self._control(guild))
            return (await channel.send(content, **kw)).id
        except discord.HTTPException as e:
            raise SendError(f"{type(e).__name__}: {e}", counts=e.status == 400) from e
        except OFFLINE as e:
            raise SendError(f"{type(e).__name__}: {e}", counts=False) from e

    # ------------------------------------------------------------ the control panel

    async def is_paused(self) -> bool:
        return await repo.kv_get(self.db, "paused") == "1"

    async def new_this_week(self, s: Search) -> int:
        return await repo.new_ads_since(self.db, s.id, repo.now_utc() - timedelta(days=7))

    async def refresh(self) -> None:
        """Bring the panel up to date, or post it when it is missing. Never raises."""
        guild = self.client.get_guild(self.server_id)
        if guild is None:
            return
        try:
            async with self._refreshing:
                channel, view = await self._control(guild), await self._panel()
                if message_id := await repo.kv_get(self.db, "discord_panel"):
                    try:
                        await channel.get_partial_message(int(message_id)).edit(view=view)
                        return
                    except discord.NotFound:
                        pass
                message = await channel.send(view=view, silent=True)
                await repo.kv_set(self.db, discord_panel=str(message.id))
                await message.pin()
        except (discord.DiscordException, *OFFLINE) as e:
            log.warning("could not update the control panel: %s", e)

    async def _panel(self):
        row, paused = await repo.last_run(self.db), await self.is_paused()
        status = cards.status_text(
            dict(row) if row else None, await repo.day_counts(self.db, _berlin_midnight()), paused=paused,
            backoff_until=repo.parse_ts(await repo.kv_get(self.db, "backoff_until")), now=repo.now_utc(),
            streak=(await streak.load(self.db, self.settings.outage)).line(repo.now_utc(), self.settings.outage))
        searches = [(s, await self.new_this_week(s)) for s in await repo.list_searches(self.db)]
        return cards.panel_view(status, searches, paused=paused, nonce=secrets.token_hex(4))

    async def _report(self) -> str:
        """What the Status button shows."""
        since, scoring = repo.now_utc() - timedelta(days=7), self.settings.scoring
        good_from = scoring.silent_below or GOOD_FROM
        return cards.report_text(
            last_run=await repo.last_run(self.db), last_backup=repo.parse_ts(await repo.kv_get(self.db, "last_backup")),
            runs=await repo.week_health(self.db, since), ai=await repo.week_ai(self.db, since, good_from),
            taste=bool(await repo.kv_get(self.db, "taste")), spent=await repo.spending(self.db, month()),
            limit=scoring.monthly_limit_usd, searches=await repo.week_searches(self.db, since))

    async def announce(self, s: Search) -> str:
        """Starts a new search's first run and says so."""
        if await self.is_paused():
            first_run = "The watcher is paused, so its first run waits until you press Resume."
        elif await self.controls.run_now():
            first_run = "The first run is starting now."
        else:
            first_run = "A run is already going; this search is checked in the next one."
        self.place_channel(s.id)  # creates it
        return f"✅ Saved **{cards.esc(s.name)}**. {first_run}"

    # ------------------------------------------------------------ taps on cards and on the panel

    async def on_interaction(self, i: discord.Interaction) -> None:
        """Private messages handle their own buttons. These must work after a restart too."""
        if i.type is not discord.InteractionType.component or i.guild_id != self.server_id:
            return
        action = (i.data or {}).get("custom_id", "")
        try:
            if m := re.fullmatch(r"fb:([^:]+):(love|like|pass|never|up|down)", action):
                await self._rate(i, m[1], OLD_RATINGS.get(m[2], m[2]))
            elif action.startswith("why:"):
                ad_id = action.removeprefix("why:")
                _, reasons, note = await repo.last_feedback(self.db, ad_id)
                await i.response.send_modal(WhyForm(self, ad_id, reasons, note))
            elif action.startswith("panel:"):
                await self._panel_tap(i, action.split(":")[1])
        except Exception as e:
            await failed(i, e)

    async def _rate(self, i: discord.Interaction, ad_id: str, rating: str) -> None:
        ad = await repo.card(self.db, ad_id)
        if ad is None or not await repo.add_feedback(self.db, ad_id, rating, i.user.id):
            await private(i, "This ad is no longer stored.")
            return
        await self.redraw(i, ad, rating)

    async def redraw(self, i: discord.Interaction, ad: AdSummary, rating: str, *, explained: bool = False) -> None:
        """The card this tap or form belongs to, with its current rating."""
        try:
            await i.response.edit_message(view=cards.card_view(ad, self._home, rating, explained=explained))
        except discord.HTTPException as e:
            if e.status != 400 or i.response.is_done():
                raise
            await i.response.edit_message(view=cards.card_view(ad, self._home, rating, explained=explained, photo=False))

    async def _panel_tap(self, i: discord.Interaction, action: str) -> None:
        match action:
            case "new":
                await i.response.send_modal(BasicsForm(self))
                return
            case "taste":
                await i.response.send_modal(TasteForm(self, await repo.kv_get(self.db, "taste") or ""))
                return
            case "status":
                await private(i, await self._report())
                return
            case "open":
                await show_search(self, i, int(i.data["values"][0]))
            case "run":
                if await self.is_paused():
                    text = "⏸ The watcher is paused. Press Resume, which also checks once."
                else:
                    text = "🔎 Checking now." if await self.controls.run_now() else "A run is already going."
                await private(i, text)
                return
            case "pause":
                await self.controls.set_paused(True)
                await private(i, "⏸ Paused. Nothing is checked or sent until someone presses Resume.")
            case "resume":
                await self.controls.set_paused(False)
                started = await self.controls.run_now()
                await private(i, "▶️ Resumed, " + ("checking now." if started else "a run is already going."))
        await self.refresh()


def _berlin_midnight() -> datetime:
    return datetime.now(BERLIN).replace(hour=0, minute=0, second=0, microsecond=0)
