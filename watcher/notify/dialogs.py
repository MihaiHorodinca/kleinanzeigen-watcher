"""The forms and private messages. Only the person who opened one sees it."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING

import discord
from discord import ui

from ..collector.check import LABELS
from ..collector.links import WORDS_MAX
from ..collector.towns import Place, find_towns, same_town
from ..models import Choice, Search, SearchState
from ..storage import repo
from .builder import ATTRIBUTES, NAME_LIMIT, WORDS_LIMIT, Draft, apply, parse_max_price, parse_price, parse_words, valid_name
from .cards import OPTIONS, clip, count_text, esc, search_text

if TYPE_CHECKING:
    from .bot import DiscordBot

log = logging.getLogger(__name__)
RADII = (5, 10, 20, 30, 50, 100, 200)
TIMEOUT = 14 * 60  # Discord lets us change a private message for 15 minutes after the last tap
TASTE_LIMIT = 3000
CHECKING = "Checking…"
FAILED = "⚠️ Something went wrong. The details are in the log."
STYLE = discord.ButtonStyle


async def private(i: discord.Interaction, text: str, view: ui.View | None = None) -> None:
    """Answer so that only this person sees it, whether or not the tap was answered before."""
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True, **({"view": view} if view else {}))


async def failed(i: discord.Interaction, error: Exception) -> None:
    log.error("a button or form failed", exc_info=error)
    try:
        await private(i, FAILED)
    except discord.HTTPException as e:
        log.warning("could not report the failure: %s", e)


class Private(ui.View):
    """The buttons under a private message."""

    def __init__(self, bot: DiscordBot, i: discord.Interaction):
        super().__init__(timeout=TIMEOUT)
        self.bot, self.last = bot, i

    async def interaction_check(self, i: discord.Interaction) -> bool:
        self.last = i  # its 15 minutes start now
        return True

    async def on_error(self, i: discord.Interaction, error: Exception, item: ui.Item) -> None:
        await failed(i, error)

    async def on_timeout(self) -> None:
        try:
            await self.last.edit_original_response(content="This has expired. Start again from the control panel.", view=None)
        except discord.HTTPException as e:
            log.info("could not close an expired message: %s", e)

    def button(self, label: str, action: Callable[[discord.Interaction], Awaitable[None]], *, row: int | None = None,
               style: STYLE = STYLE.secondary, emoji: str | None = None) -> None:
        b = ui.Button(label=label, style=style, emoji=emoji, row=row)
        b.callback = action
        self.add_item(b)


class Form(ui.Modal):
    """Keeps what was typed: after a mistake, "Try again" opens it filled in."""

    def __init__(self, title: str):
        super().__init__(title=title, timeout=TIMEOUT)

    def text(self, label: str, value: str, *, hint: str | None = None, limit: int = 100, long: bool = False,
             required: bool = False) -> ui.TextInput:
        field = ui.TextInput(default=value or None, max_length=limit, required=required,
                             style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
        self.add_item(ui.Label(text=label, description=hint, component=field))
        return field

    async def on_error(self, i: discord.Interaction, error: Exception) -> None:
        await failed(i, error)


class Retry(Private):
    def __init__(self, bot: DiscordBot, i: discord.Interaction, form: Callable[[], Form]):
        super().__init__(bot, i)

        async def again(j: discord.Interaction) -> None:
            await j.response.send_modal(form())
        self.button("Try again", again, style=STYLE.primary)


async def edit(i: discord.Interaction, text: str, view: ui.View | None = None) -> None:
    """Change the private message this tap or form belongs to."""
    if i.response.is_done():
        await i.edit_original_response(content=text, view=view)
    else:
        await i.response.edit_message(content=text, view=view)


async def checking(i: discord.Interaction) -> None:
    """Loading takes longer than the 3 seconds Discord waits for an answer."""
    if i.message and i.message.flags.ephemeral:
        await i.response.edit_message(content=CHECKING, view=None)
    else:  # a form opened from the control panel
        await i.response.send_message(CHECKING, ephemeral=True)


# ---------------------------------------------------------------- words, price, place, radius

class BasicsForm(Form):
    """For a new search, or for the draft `d`."""

    def __init__(self, bot: DiscordBot, d: Draft | None = None, typed: tuple[str, str, str, int] | None = None):
        super().__init__("Change the search" if d else "New search")
        self.bot, self.draft = bot, d
        defaults = bot.settings.search_defaults
        if typed:
            words, price, place, radius = typed
        elif d:
            words, price = d.words, "" if d.max_price is None else str(d.max_price)
            place, radius = d.query.place_name if d.query.place else "", d.query.radius or 0
        else:
            words, price, place, radius = "", "", defaults.place_name, defaults.radius_km
        self.words = self.text("What are you looking for?", words, limit=max(WORDS_MAX, len(words)) if d else 1000, required=d is None,
                               hint=None if d else "Words like: kommode. Or paste a Kleinanzeigen search link.")
        self.price = self.text("Maximum price in €", price, limit=12, hint="Leave empty for any price.")
        self.place = self.text("Place", place, hint="A town in Nordrhein-Westfalen. A link brings its own place.")
        self.radius = ui.Select(options=[
            discord.SelectOption(label=f"{n} km" if n else "No radius", value=str(n), default=n == radius)
            for n in sorted({*RADII, radius})])
        self.add_item(ui.Label(text="Radius", component=self.radius))

    async def on_submit(self, i: discord.Interaction) -> None:
        radius = int(self.radius.values[0])
        typed = (self.words.value, self.price.value, self.place.value, radius)
        await checking(i)

        async def load(place: Place | None, j: discord.Interaction) -> None:
            try:
                price = parse_max_price(typed[1])
                if self.draft:
                    d = await self.bot.builder.change_basics(self.draft, typed[0], price, place, radius)
                else:
                    d = await self.bot.builder.start(typed[0], price, place, radius)
            except ValueError as e:
                await edit(j, f"⚠️ {esc(str(e))}", self._retry(j, typed))
            else:
                await show_draft(self.bot, j, d)
        try:
            places = self._places(typed[2])
        except ValueError as e:
            await edit(i, f"⚠️ {esc(str(e))}", self._retry(i, typed))
            return
        if len(places) == 1:
            await load(places[0], i)
        else:
            await edit(i, "Which place do you mean?", PlaceChoice(self.bot, i, places, load))

    def _retry(self, i: discord.Interaction, typed) -> Private:
        view = Retry(self.bot, i, lambda: BasicsForm(self.bot, self.draft, typed))
        if self.draft:  # the draft from before the mistake is still good
            async def back(j: discord.Interaction) -> None:
                await show_draft(self.bot, j, self.draft)
            view.button("Back", back)
        return view

    def _places(self, text: str) -> list[Place | None]:
        """Usually one. None: a search without a place stays that way."""
        d, defaults = self.draft, self.bot.settings.search_defaults
        used = (d.query.place, d.query.place_name) if d and d.query.place else None
        if d and not text.strip():
            return [used]
        if used and text.strip() == used[1]:  # also a place we have no number for
            return [used]
        if not text.strip() or same_town(text, defaults.place_name):
            return [(defaults.place_id, defaults.place_name)]
        towns = find_towns(text)
        return [p for p in towns if same_town(text, p[1])] or towns


class PlaceChoice(Private):
    def __init__(self, bot: DiscordBot, i: discord.Interaction, places: list[Place],
                 load: Callable[[Place, discord.Interaction], Awaitable[None]]):
        super().__init__(bot, i)
        names = [name for _, name in places]
        select = ui.Select(placeholder="Place", options=[
            discord.SelectOption(label=name if names.count(name) == 1 else f"{name} ({number})", value=str(n))
            for n, (number, name) in enumerate(places)])

        async def chosen(j: discord.Interaction) -> None:
            await checking(j)
            await load(places[int(select.values[0])], j)
        select.callback = chosen
        self.add_item(select)


# ---------------------------------------------------------------- the draft with its dropdowns

async def show_draft(bot: DiscordBot, i: discord.Interaction, d: Draft) -> None:
    await edit(i, d.text(), DraftView(bot, i, d))


class DraftView(Private):
    def __init__(self, bot: DiscordBot, i: discord.Interaction, d: Draft):
        super().__init__(bot, i)
        self.draft = d
        if not d.fixed:
            self._category()
            for name in ATTRIBUTES:
                if d.offers.get(name):
                    self._attribute(name)
        self.button("Save", self._save, style=STYLE.success, emoji="✅", row=4)
        if not d.fixed:
            self.button("Words, price, place", self._basics, row=4)
        self.button("Cancel", self._cancel, row=4)

    def _category(self) -> None:
        d, used = self.draft, self.draft.query.category
        choices = d.categories[:OPTIONS - 1]
        if not choices:
            return
        select = ui.Select(options=[discord.SelectOption(label="Category: all", value="0", default=not used)] + [
            option(c, c.key == str(used), "") for c in choices])

        async def chosen(i: discord.Interaction) -> None:
            await self._change(i, replace(d.query, category=int(select.values[0]) or None))
        select.callback = chosen
        self.add_item(select)

    def _attribute(self, name: str) -> None:
        d, picked = self.draft, self.draft.query.picks.get(name, ())
        # What is in use must be listed, or changing something else would drop it.
        choices = sorted(d.offers[name], key=lambda c: c.key not in picked)[:OPTIONS]
        select = ui.Select(placeholder=f"{LABELS[name]}: any", min_values=0, max_values=len(choices),
                           options=[option(c, c.key in picked, f"{LABELS[name]}: ") for c in choices])

        async def chosen(i: discord.Interaction) -> None:
            picks = {**d.query.picks, name: tuple(select.values)}
            await self._change(i, replace(d.query, picks={k: v for k, v in picks.items() if v}))
        select.callback = chosen
        self.add_item(select)

    async def _change(self, i: discord.Interaction, query) -> None:
        await checking(i)
        try:
            d = await self.bot.builder.change(self.draft, query)
        except ValueError as e:
            d = replace(self.draft, note=f"Not changed. {e}")
        await show_draft(self.bot, i, d)

    async def _basics(self, i: discord.Interaction) -> None:
        await i.response.send_modal(BasicsForm(self.bot, self.draft))

    async def _cancel(self, i: discord.Interaction) -> None:
        if self.draft.search:
            await show_search(self.bot, i, self.draft.search.id)
        else:
            await edit(i, "Cancelled, nothing was saved.")

    async def _save(self, i: discord.Interaction) -> None:
        await i.response.edit_message(content="Saving…", view=None)  # also stops a second tap
        try:
            s, moved = await self.bot.builder.save(self.draft)
        except ValueError as e:
            await edit(i, f"⚠️ {esc(str(e))}")
            return
        if self.draft.search:
            await show_search(self.bot, i, s.id, "✅ Saved." + (" Only ads posted from now on are sent." if moved else ""))
        else:
            await edit(i, await self.bot.announce(s))
        await self.bot.refresh()


def option(c: Choice, chosen: bool, prefix: str) -> discord.SelectOption:
    """A chosen value names its field, because Discord then no longer shows the placeholder."""
    count = f" ({count_text(c.count)})" if c.count else ""
    return discord.SelectOption(label=clip((prefix if chosen else "") + c.name, 85) + count, value=c.key, default=chosen)


# ---------------------------------------------------------------- one saved search

async def show_search(bot: DiscordBot, i: discord.Interaction, search_id: int, note: str = "") -> None:
    """In the private message at hand, or in a new one after a tap on the control panel."""
    s = await repo.get_search(bot.db, search_id)
    text = search_text(s, await bot.new_this_week(s))
    text, view = f"{note}\n\n{text}" if note else text, SearchView(bot, i, s)
    if i.message and i.message.flags.ephemeral:
        await edit(i, text, view)
    else:
        await private(i, text, view)


class SearchView(Private):
    def __init__(self, bot: DiscordBot, i: discord.Interaction, s: Search):
        super().__init__(bot, i)
        self.search = s
        if s.state is SearchState.ARCHIVED:
            self.button("Restore", self._state(None, "♻️ Restored. Only ads posted from now on are sent."), emoji="♻️")
        else:
            self.button("Rules", self._rules, style=STYLE.primary)
            self.button("Filters", self._filters, style=STYLE.primary)
            self.button("Wishes", self._wishes)
            if s.state is SearchState.PAUSED:
                self.button("Resume", self._state(SearchState.ACTIVE, "▶️ Resumed."), emoji="▶️")
            else:
                self.button("Pause", self._state(SearchState.PAUSED, "⏸ Paused."), emoji="⏸")
            self.button("Archive", self._archive, emoji="🗄")
        if len(s.link) <= 512:  # the most Discord takes
            self.add_item(ui.Button(label="Kleinanzeigen", emoji="🔗", url=s.link))

    async def _rules(self, i: discord.Interaction) -> None:
        await i.response.send_modal(RulesForm(self.bot, await repo.get_search(self.bot.db, self.search.id)))

    async def _wishes(self, i: discord.Interaction) -> None:
        await i.response.send_modal(WishesForm(self.bot, await repo.get_search(self.bot.db, self.search.id)))

    async def _filters(self, i: discord.Interaction) -> None:
        await checking(i)
        try:
            d = await self.bot.builder.open(await repo.get_search(self.bot.db, self.search.id))
        except ValueError as e:
            await show_search(self.bot, i, self.search.id, f"⚠️ {esc(str(e))}")
        else:
            await show_draft(self.bot, i, d)

    async def _archive(self, i: discord.Interaction) -> None:
        view = Private(self.bot, i)
        view.button("Archive", self._state(SearchState.ARCHIVED, "🗄 Archived."), style=STYLE.danger, emoji="🗄")

        async def back(j: discord.Interaction) -> None:
            await show_search(self.bot, j, self.search.id)
        view.button("Back", back)
        await edit(i, f"Archive **{esc(self.search.name)}**? Its ads, ratings and channel are kept, and you can restore it.", view)

    def _state(self, state: SearchState | None, note: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        """None restores, which also writes a version."""
        async def act(i: discord.Interaction) -> None:
            now = await repo.get_search(self.bot.db, self.search.id)
            text = note
            if (now.state is SearchState.ARCHIVED) != (self.search.state is SearchState.ARCHIVED):
                text = "Someone changed this search in the meantime."
            elif state:
                await repo.set_state(self.bot.db, now.id, state)
            else:
                await repo.restore_search(self.bot.db, now.id)
            await show_search(self.bot, i, now.id, text)
            self.bot.place_channel(now.id)
            await self.bot.refresh()
        return act


class RulesForm(Form):
    def __init__(self, bot: DiscordBot, s: Search, typed: tuple[str, str, str, str, set[str]] | None = None):
        super().__init__(clip(f"Rules for {s.name}", 45))
        self.bot, self.search = bot, s
        if typed is None:
            low, high = ("" if n is None else str(n) for n in (s.min_price_eur, s.max_price_eur))
            typed = (s.name, f"{low}-{high}" if low or high else "", ", ".join(s.block_words), ", ".join(s.required_words),
                     {k for k in SWITCHES if getattr(s, k)})
        name, price, block, required, switches = typed
        self.name = self.text("Name", name, limit=NAME_LIMIT, required=True)
        self.price = self.text("Price in €", price, limit=20,
                               hint="20-100, -100 or 20-. Empty for any. Applies to ads found from now on.")
        self.block = self.text("Block words", block, limit=WORDS_LIMIT, long=True,
                               hint="Separated by commas. Ads with one of them are rejected.")
        self.required = self.text("Required words", required, limit=WORDS_LIMIT, long=True,
                                  hint="Separated by commas. An ad needs at least one of them.")
        self.switches = ui.CheckboxGroup(required=False, options=[
            discord.CheckboxGroupOption(label=label, value=key, default=key in switches) for key, label in SWITCHES.items()])
        self.add_item(ui.Label(text="Also", component=self.switches))

    async def on_submit(self, i: discord.Interaction) -> None:
        typed = (self.name.value, self.price.value, self.block.value, self.required.value, set(self.switches.values))
        s = await repo.get_search(self.bot.db, self.search.id)
        try:
            low, high = parse_price(typed[1])
            changes = {"name": await valid_name(self.bot.db, typed[0], s.name), "min_price_eur": low, "max_price_eur": high,
                       "block_words": parse_words(typed[2]), "required_words": parse_words(typed[3]),
                       **{k: k in typed[4] for k in SWITCHES}}
        except ValueError as e:
            await edit(i, f"⚠️ {esc(str(e))}", Retry(self.bot, i, lambda: RulesForm(self.bot, self.search, typed)))
            return
        await apply(self.bot.db, s, **changes)
        await show_search(self.bot, i, s.id, "✅ Saved.")
        self.bot.place_channel(s.id)
        await self.bot.refresh()


# ---------------------------------------------------------------- the AI reviewer

class WishesForm(Form):
    def __init__(self, bot: DiscordBot, s: Search):
        super().__init__(clip(f"Wishes for {s.name}", 45))
        self.bot, self.search = bot, s
        self.wishes = self.text("Wishes", s.wishes, limit=500, long=True,
                                hint="For the AI, for example: for the hallway, at most 80 cm wide.")

    async def on_submit(self, i: discord.Interaction) -> None:
        await repo.set_wishes(self.bot.db, self.search.id, self.wishes.value.strip())
        await show_search(self.bot, i, self.search.id, "✅ Saved. Counts for ads found from now on.")


class TasteForm(Form):
    def __init__(self, bot: DiscordBot, taste: str):
        super().__init__("Our taste")
        self.bot = bot
        self.taste = self.text("What the AI should know", taste, limit=TASTE_LIMIT, long=True,
                               hint="What you like, what you never want. If it is empty, ads get no score.")

    async def on_submit(self, i: discord.Interaction) -> None:
        await repo.kv_set(self.bot.db, taste=self.taste.value.strip() or None)
        await private(i, "✅ Saved. Counts for ads found from now on.")


class WhyForm(Form):
    """Why an ad got its rating. Only stored for now."""

    def __init__(self, bot: DiscordBot, ad_id: str, reasons: tuple[str, ...], note: str):
        super().__init__("Why?")
        self.bot, self.ad_id = bot, ad_id
        self.reasons = ui.CheckboxGroup(required=False, options=[
            discord.CheckboxGroupOption(label=label, value=key, default=key in reasons) for key, label in REASONS.items()])
        self.add_item(ui.Label(text="Because of", component=self.reasons))
        self.note = self.text("In your own words", note, limit=300, long=True)

    async def on_submit(self, i: discord.Interaction) -> None:
        reasons, note = tuple(self.reasons.values), self.note.value.strip()
        await repo.explain_feedback(self.bot.db, self.ad_id, reasons, note)
        rating, *_ = await repo.last_feedback(self.bot.db, self.ad_id)
        await self.bot.redraw(i, await repo.card(self.bot.db, self.ad_id), rating, explained=bool(reasons or note))


REASONS = {"style": "Style", "colour": "Colour", "material": "Material", "condition": "Condition", "price": "Price", "size": "Size"}
SWITCHES = {
    "allow_vb_without_price": "Send VB ads without a price",
    "allow_free": "Send free ads",
    "block_in_snippet": "Look for block words in the description too",
}
