"""Adding, listing and editing searches in the chat. builder.py has the part that builds filters with buttons."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING

from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from ..collector.links import LinkError, extract_url, with_radius
from ..models import NewSearch, Search, SearchState
from ..storage import repo
from .cards import clip, date_text, range_text

if TYPE_CHECKING:
    from ..collector.preview import Preview
    from .bot import TelegramBot
    from .builder import Draft

NAME_LIMIT = 40
WORDS_LIMIT = 800  # characters for a whole list, so a search card always fits in one message
BATCHES = (10, 25, 50)
RADII = (5, 10, 20, 30, 50)
OUTDATED = "This button is out of date"
ICONS = {SearchState.ACTIVE: "🟢", SearchState.PAUSED: "⏸", SearchState.ARCHIVED: "🗄"}


@dataclass
class Adding:
    preview: Preview
    batch: int
    name: str | None = None
    message_id: int | None = None  # the message whose buttons are current


@dataclass
class Asking:
    """After /add without text: the next text says what to look for."""


@dataclass
class Editing:
    search_id: int
    field: str  # price | radius | block | required | batch | rename | link


# ---------------------------------------------------------------- parsing typed input

def parse_price(text: str) -> tuple[int | None, int | None]:
    text = re.sub(r"[\s€]", "", text.lower()).replace("–", "-")
    if text == "off":
        return None, None
    number = r"(\d{1,3}(?:\.\d{3}){1,2}|\d{1,7})?"
    m = re.fullmatch(f"{number}-{number}", text)
    if not m or not any(m.groups()):
        raise ValueError("Send a range like 20-100, -100, 20- or off.")
    low, high = (int(v.replace(".", "")) if v else None for v in m.groups())
    if low is not None and high is not None and low > high:
        raise ValueError("The minimum is above the maximum. Send it as min-max.")
    return low, high


def parse_words(text: str) -> tuple[str, ...]:
    if text.strip().lower() in ("-", "off"):
        return ()
    words = {w.casefold(): w for part in re.split(r"[,\n]", text) if (w := " ".join(part.split()))}
    if not words:
        raise ValueError("Send words separated by commas, or - to clear the list.")
    if len(", ".join(words.values())) > WORDS_LIMIT:
        raise ValueError(f"That list is too long (over {WORDS_LIMIT} characters).")
    return tuple(words.values())


def parse_int(text: str, low: int, high: int) -> int:
    text = text.strip()
    if not re.fullmatch(r"[0-9]{1,4}", text) or not low <= int(text) <= high:
        raise ValueError(f"Send a number from {low} to {high}.")
    return int(text)


def parse_radius(text: str) -> int | None:
    text = text.strip().lower().removesuffix("km")
    return None if text.strip() in ("off", "0") else parse_int(text, 1, 200)


# ---------------------------------------------------------------- the dialogs

def rows(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


class SearchDialogs:
    """The step in progress lives in `pending`, one for the whole chat; a restart simply forgets it."""

    def __init__(self, bot: TelegramBot):
        self.bot = bot
        self.pending: Asking | Adding | Editing | Draft | None = None
        from .builder import SearchBuilder  # builder.py uses the helpers above
        self.builder = SearchBuilder(self)

    @property
    def db(self):
        return self.bot.db

    def cancel(self) -> bool:
        had, self.pending = self.pending is not None, None
        return had

    @property
    def awaits_text(self) -> bool:
        """The step can't go on without typed input. In a group, other text is just conversation."""
        step = self.pending
        if isinstance(step, Adding):
            return step.name is None
        return isinstance(step, (Asking, Editing)) or getattr(step, "view", None) in ("price", "radius", "place")

    @property
    def takes_reply(self) -> bool:
        """Typed input is possible, though maybe not needed."""
        return self.awaits_text or isinstance(self.pending, Adding)

    @property
    def awaits_link(self) -> bool:
        return isinstance(self.pending, Editing) and self.pending.field == "link"

    async def on_text(self, text: str) -> None:
        step = self.pending
        if self.awaits_link:
            await self._typed_edit(step, text)
        elif extract_url(text):
            await self.start_add(text)
        elif isinstance(step, Adding):
            await self._typed_add(step, text)
        elif isinstance(step, Editing):
            await self._typed_edit(step, text)
        elif step is not None and not isinstance(step, Asking):
            await self.builder.on_text(step, text)
        else:
            await self.start(text)

    async def start(self, text: str) -> None:
        """A link, or a new search typed as text."""
        if extract_url(text):
            await self.start_add(text)
        elif self.bot.check:
            await self.builder.start(text)
        else:
            await self.bot.send_text("Share a Kleinanzeigen search link to add it, or see /help.")

    async def on_button(self, query: CallbackQuery, data: str) -> str | None:
        """Returns the toast to answer the tap with."""
        if m := re.fullmatch(r"add:(save|cancel|b(\d+))", data):
            return await self._add_button(query, m[1], int(m[2] or 0))
        if m := re.fullmatch(r"f:(\d+):([a-z]+)(?::(\d+))?(?::(\d+))?", data):
            return await self.builder.on_button(query, int(m[1]), m[2], int(m[3] or 0), int(m[4] or 0))
        # Leaving an edit for something else ends it, so it can't overwrite a later change.
        if isinstance(self.pending, (Asking, Editing)) or getattr(self.pending, "search", None):
            self.pending = None
        if m := re.fullmatch(r"list:(active|archived)", data):
            await self.bot.edit(query, *await self._list_view(archived=m[1] == "archived"))
            return None
        if m := re.fullmatch(r"s:(\d+):([a-z]+)(?::(\d+))?", data):
            search = await repo.get_search(self.db, int(m[1]))
            if search:
                return await self._search_button(query, search, m[2], int(m[3] or 0))
        return OUTDATED

    # ------------------------------------------------------------ adding

    async def start_add(self, text: str) -> None:
        self.pending = None
        try:
            p = await self.bot.preview(text)
        except LinkError as e:
            await self.bot.send_text(escape(str(e)))
            return
        self.pending = Adding(p, self.bot.settings.search_defaults.initial_lookback)
        lines = _preview_lines(p)
        if (p.min_price, p.max_price) != (None, None):
            lines.append(f"Price {range_text(p.min_price, p.max_price)} moved from the link into the watcher's rules, "
                         "so VB and free ads are not lost.")
        lines.append(f"\n<b>Name this search</b> (up to {NAME_LIMIT} characters), or /cancel.")
        await self.bot.send_text("\n".join(lines))

    async def _typed_add(self, step: Adding, text: str) -> None:
        try:
            if step.name is None:
                step.name = await self._valid_name(text)
            else:
                step.batch = parse_int(text, 10, 50)
        except ValueError as e:
            await self.bot.send_text(escape(str(e)))
            return
        step.message_id = await self.bot.send_text(*_add_view(step))

    async def _add_button(self, query: CallbackQuery, action: str, batch: int) -> str | None:
        step = self.pending
        if not isinstance(step, Adding) or step.message_id != query.message.message_id:
            return OUTDATED
        if action == "cancel":
            self.pending = None
            await self.bot.edit(query, "Cancelled, nothing was saved.")
        elif action == "save":
            return await self._save(query, step)
        elif batch in BATCHES:
            step.batch = batch
            await self.bot.edit(query, *_add_view(step))
        return None

    async def _save(self, query: CallbackQuery, step: Adding) -> str | None:
        p, defaults = step.preview, self.bot.settings.search_defaults
        try:
            search = await repo.add_search(self.db, NewSearch(
                name=step.name, link=p.link, source_link=p.source_link, filter_summary=p.filter_summary,
                min_price_eur=p.min_price, max_price_eur=p.max_price,
                allow_vb_without_price=defaults.allow_vb_without_price, allow_free=defaults.allow_free,
                initial_lookback=step.batch))
        except sqlite3.IntegrityError:  # another search was renamed to this in the meantime
            step.name = step.message_id = None
            await self.bot.edit(query, "That name was taken in the meantime. Send another name.")
            return None
        self.pending = None
        return await self.announce(query, search)

    async def announce(self, query: CallbackQuery, search: Search) -> str:
        """Starts a new search's first run and says so."""
        if await self.bot.is_paused():
            first_run = "The watcher is paused, so its first run waits for /resume."
        elif await self.bot.controls.run_now():
            first_run = "The first run is starting now."
        else:
            first_run = "A run is already going; this search is checked in the next one."
        await self.bot.edit(query, f"✅ Saved <b>{escape(search.name)}</b>. {first_run}",
                            rows([("Open", f"s:{search.id}:open")]))
        return "Saved"

    async def _valid_name(self, text: str, current: str | None = None) -> str:
        name = " ".join(text.split())
        if not name or len(name) > NAME_LIMIT:
            raise ValueError(f"A name needs 1 to {NAME_LIMIT} characters.")
        if name != current and await repo.name_taken(self.db, name):
            raise ValueError("That name is already used (archived searches count too). Send another one.")
        return name

    # ------------------------------------------------------------ list and card

    async def show_list(self, *, archived: bool = False) -> None:
        await self.bot.send_text(*await self._list_view(archived=archived))

    async def _new_this_week(self, search: Search) -> int:
        return await repo.new_ads_since(self.db, search.id, repo.now_utc() - timedelta(days=7))

    async def _list_view(self, *, archived: bool) -> tuple[str, InlineKeyboardMarkup | None]:
        states = (SearchState.ARCHIVED,) if archived else (SearchState.ACTIVE, SearchState.PAUSED)
        searches = await repo.list_searches(self.db, *states)
        if not searches:
            hint = f"No searches yet. {self.bot.how_to_add}"
            return "No archived searches." if archived else hint, None
        lines = ["<b>Archived searches</b>" if archived else "<b>Searches</b>"]
        for s in searches:
            lines.append(f"{ICONS[s.state]} {escape(s.name)} · {s.state} · {await self._new_this_week(s)} new in 7 days")
        return "\n".join(lines), rows(*([(f"Open {s.name}", f"s:{s.id}:open")] for s in searches))

    async def card_view(self, s: Search) -> tuple[str, InlineKeyboardMarkup]:
        def words(items: tuple[str, ...]) -> str:
            return escape(", ".join(items)) or "none"

        last = "never"
        if s.last_run_at:
            last = f"{date_text(s.last_run_at, repo.now_utc())}, {s.last_new_ads or 0} new"
        html = "\n".join([
            f"{ICONS[s.state]} <b>{escape(s.name)}</b> · {s.state}",
            f"Filters: {escape(clip(s.filter_summary, 500)) or 'none'}",
            f"Price: {range_text(s.min_price_eur, s.max_price_eur)}",
            f"VB without a price: {_on(s.allow_vb_without_price)} · Free ads: {_on(s.allow_free)}",
            f"Block words ({'title and snippet' if s.block_in_snippet else 'title only'}): {words(s.block_words)}",
            f"Required words: {words(s.required_words)}",
            f"Starter batch: {s.initial_lookback}",
            f"Last run: {last} · {await self._new_this_week(s)} new in 7 days",
            f'<a href="{escape(s.link)}">Open on Kleinanzeigen</a>',
        ])

        def b(text: str, action: str) -> tuple[str, str]:
            return text, f"s:{s.id}:{action}"

        if s.state is SearchState.ARCHIVED:
            return html, rows([b("♻️ Restore", "restore")], [("« List", "list:archived")])
        paused = s.state is SearchState.PAUSED
        # Toggles carry the value they set, so a double tap can't flip them back.
        return html, rows(
            [b("Filters", "filters")],
            [b("Price", "price"), b("Radius", "radius")],
            [b("Block words", "block"), b("Required words", "required")],
            [b(f"VB: {_on(s.allow_vb_without_price)}", f"vb:{int(not s.allow_vb_without_price)}"),
             b(f"Free: {_on(s.allow_free)}", f"free:{int(not s.allow_free)}")],
            [b(f"Block in snippet: {_on(s.block_in_snippet)}", f"snippet:{int(not s.block_in_snippet)}")],
            [b("Starter batch", "batch"), b("Rename", "rename")],
            [b("Replace link", "link"), b("▶️ Resume", "resume") if paused else b("⏸ Pause", "pause")],
            [b("🗄 Archive", "archive"), ("« List", "list:active")],
        )

    # ------------------------------------------------------------ editing

    async def _search_button(self, query: CallbackQuery, s: Search, action: str, value: int) -> str | None:
        toast = None
        archived = s.state is SearchState.ARCHIVED
        if action != "open" and archived != (action == "restore"):
            toast = "Archived. Restore it first" if archived else OUTDATED
        else:
            match action:
                case "open":
                    pass
                case "price" | "radius" | "block" | "required" | "batch" | "rename" | "link":
                    self.pending = Editing(s.id, action)
                    await self.bot.edit(query, *_prompt_view(s, action))
                    return None
                case "filters" if self.bot.check:
                    return await self.builder.open(query, s)
                case "archive":
                    await self.bot.edit(
                        query, f"Archive <b>{escape(s.name)}</b>? Its ads and history are kept, and you can restore it.",
                        rows([("🗄 Archive", f"s:{s.id}:archiveyes"), ("« Back", f"s:{s.id}:open")]))
                    return None
                case "archiveyes":
                    await repo.set_state(self.db, s.id, SearchState.ARCHIVED)
                    await self.bot.edit(query, f"🗄 Archived <b>{escape(s.name)}</b>. See /searches archived.")
                    return "Archived"
                case "pause" | "resume":
                    await repo.set_state(self.db, s.id, SearchState.PAUSED if action == "pause" else SearchState.ACTIVE)
                    toast = "Paused" if action == "pause" else "Resumed"
                case "restore":
                    await repo.restore_search(self.db, s.id)
                    toast = "Restored"
                case "vb" | "free" | "snippet":
                    field = {"vb": "allow_vb_without_price", "free": "allow_free", "snippet": "block_in_snippet"}[action]
                    await self.apply(s, **{field: bool(value)})
                    toast = "Saved"
                case "setbatch" if value in BATCHES:
                    await self.apply(s, initial_lookback=value)
                    toast = "Saved"
                case "setradius" if value in (0, *RADII):
                    try:
                        await self._set_radius(s, value or None)
                    except LinkError as e:
                        await self.bot.send_text(f"Not changed. {escape(str(e))}")
                        toast = "Not changed"
                    else:
                        toast = "Saved"
                case _:
                    toast = OUTDATED
        await self.bot.edit(query, *await self.card_view(await repo.get_search(self.db, s.id)))
        return toast

    async def _typed_edit(self, step: Editing, text: str) -> None:
        s = await repo.get_search(self.db, step.search_id)
        note = "Saved."
        try:
            match step.field:
                case "price":
                    low, high = parse_price(text)
                    await self.apply(s, min_price_eur=low, max_price_eur=high)
                    note = "Saved. The new price applies only to ads found from now on."
                case "radius":
                    warnings = await self._set_radius(s, parse_radius(text))
                    note = "\n".join(["Saved.", *(f"⚠️ {escape(w)}" for w in warnings)])
                case "block":
                    await self.apply(s, block_words=parse_words(text))
                case "required":
                    await self.apply(s, required_words=parse_words(text))
                case "batch":
                    await self.apply(s, initial_lookback=parse_int(text, 10, 50))
                case "rename":
                    await self.apply(s, name=await self._valid_name(text, s.name))
                case "link":
                    note = await self._replace_link(s, text)
        except ValueError as e:  # LinkError too; the step stays open for another try
            await self.bot.send_text(f"{escape(str(e))}\nTry again, or /cancel.")
            return
        self.pending = None
        html, keyboard = await self.card_view(await repo.get_search(self.db, s.id))
        await self.bot.send_text(f"✅ {note}\n\n{html}", keyboard)

    async def apply(self, s: Search, changed_by: str = "edit", *, rebaseline: bool = False, **changes) -> None:
        """One version for the whole change, none when nothing differs."""
        if any(getattr(s, k) != v for k, v in changes.items()):
            await repo.update_criteria(self.db, s.id, changed_by, rebaseline=rebaseline, **changes)

    async def _set_radius(self, s: Search, km: int | None) -> list[str]:
        """Saves only after the new link has been checked. Returns the check's warnings."""
        link = with_radius(s.link, km)
        if link == s.link:
            return []
        p = await self.bot.preview(link)
        await self.apply(s, rebaseline=True, link=p.link, filter_summary=p.filter_summary)
        return p.warnings

    async def _replace_link(self, s: Search, text: str) -> str:
        p = await self.bot.preview(text)
        price = {}
        if (p.min_price, p.max_price) != (None, None):
            price = {"min_price_eur": p.min_price, "max_price_eur": p.max_price}
        if p.link == s.link:
            await self.apply(s, "replace_link", **price)
            return "That is the link this search already uses." + (" Its price limits are set." if price else "")
        await self.apply(s, "replace_link", rebaseline=True, link=p.link, source_link=p.source_link,
                          filter_summary=p.filter_summary, **price)
        kept = "Price limits come from the new link." if price else "Your price limits are unchanged."
        return "\n".join([f"Link replaced. {kept} Only ads posted from now on are sent.", *_preview_lines(p)])


# ---------------------------------------------------------------- views without database access

def _on(value: bool) -> str:
    return "on" if value else "off"


def count_text(n: int | None) -> str:
    return "unknown" if n is None else f"{n:,}".replace(",", ".")


def _preview_lines(p: Preview) -> list[str]:
    return [
        f"Filters: {escape(clip(p.filter_summary, 500)) or 'none'}",
        f"Results: {count_text(p.total)}",
        *(f"• {escape(clip(t, 120))}" for t in p.sample_titles[:3]),
        *(f"⚠️ {escape(clip(w, 300))}" for w in p.warnings),
    ]


def _add_view(step: Adding) -> tuple[str, InlineKeyboardMarkup]:
    html = (f"<b>{escape(step.name)}</b>\nStarter batch: the newest <b>{step.batch}</b> ads are checked first. "
            "Pick a size, or type a number from 10 to 50.")
    sizes = [(f"✅ {n}" if n == step.batch else str(n), f"add:b{n}") for n in BATCHES]
    return html, rows(sizes, [("Save", "add:save"), ("Cancel", "add:cancel")])


def _prompt_view(s: Search, field: str) -> tuple[str, InlineKeyboardMarkup]:
    def words(items: tuple[str, ...]) -> str:
        return f"Now: {escape(', '.join(items)) or 'none'}\nSend the whole list, separated by commas, or - to clear it."

    choices: list[list[tuple[str, str]]] = []
    match field:
        case "price":
            text = (f"Price now: {range_text(s.min_price_eur, s.max_price_eur)}\nSend 20-100, -100, 20- or off. "
                    "This applies only to ads found from now on.")
        case "radius":
            text = "Pick a radius in km, or type one from 1 to 200, or off. Only ads posted from now on are sent."
            choices = [[(str(n), f"s:{s.id}:setradius:{n}") for n in RADII], [("Off", f"s:{s.id}:setradius:0")]]
        case "block":
            text = "Ads with one of these words are rejected.\n" + words(s.block_words)
        case "required":
            text = "An ad needs at least one of these words.\n" + words(s.required_words)
        case "batch":
            text = f"Starter batch now: {s.initial_lookback}. Pick a size, or type a number from 10 to 50."
            if s.first_run_done:
                text += "\nThis search already had its first run, so this no longer changes anything."
            choices = [[(str(n), f"s:{s.id}:setbatch:{n}") for n in BATCHES]]
        case "rename":
            text = f"Send the new name (up to {NAME_LIMIT} characters)."
        case "link":
            text = "Share the new search link. The search keeps its history."
        case _:
            raise ValueError(field)
    return f"<b>{escape(s.name)}</b>\n{text}", rows(*choices, [("« Back", f"s:{s.id}:open")])
