"""Building or changing a search with buttons. docs/search-builder.md has the full description."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from html import escape
from typing import TYPE_CHECKING
from urllib.parse import unquote

from telegram import CallbackQuery, InlineKeyboardMarkup

from ..collector.check import LABELS, Checked
from ..collector.links import BUILDER_ATTRIBUTES, COLOUR, CONDITION, MATERIAL, LinkError, Query, code_parts, parse_wish, read_link
from ..collector.towns import MAX_MATCHES, Place, find_towns, town_name
from ..models import Choice, NewSearch, Search, SearchState
from ..storage import repo
from .cards import clip, euros, range_text
from .searches import NAME_LIMIT, OUTDATED, RADII, count_text, parse_radius, rows

if TYPE_CHECKING:
    from .searches import SearchDialogs

FIELDS = ("category", "place", "radius", "price", MATERIAL, COLOUR, CONDITION)
SHOWN = 8  # choices per list
CHECKING = "Checking…"
_ONLY_RADIUS = re.compile(r"\d{1,4}\s*km", re.IGNORECASE)
_PRICE = re.compile(r"(?:bis\s*)?(\d{1,3}(?:\.\d{3}){1,2}|\d{1,7})\s*(?:€|euro)?", re.IGNORECASE)


@dataclass
class Draft:
    """The unfinished search. `shown` always belongs to `query`, so what is saved was checked."""
    message_id: int
    query: Query
    base: Checked  # the results without material, colour and condition: only they list every choice
    shown: Checked
    offers: dict[str, list[Choice]]
    max_price: int | None = None
    min_price: int | None = None  # only when changing a saved search
    search: Search | None = None  # the one being changed
    view: str = "card"  # or one of FIELDS
    revision: int = 0  # part of every button, so one from an earlier view is recognised
    ticks: set[str] = field(default_factory=set)
    everything: bool = False  # the list shows more than the first few
    places: list[Place] = field(default_factory=list)
    note: str = ""


def parse_max_price(text: str) -> int | None:
    text = text.strip()
    if text.lower() == "off":
        return None
    if m := _PRICE.fullmatch(text):
        return int(m[1].replace(".", ""))
    raise ValueError("Send a maximum price like 50, or off.")


class SearchBuilder:
    def __init__(self, dialogs: SearchDialogs):
        self.dialogs, self.bot = dialogs, dialogs.bot

    # ------------------------------------------------------------ opening

    async def start(self, text: str) -> None:
        """A new search from a message like `kommode bis 50`."""
        try:
            wish = parse_wish(text)
        except LinkError as e:
            await self.bot.send_text(escape(str(e)))
            return
        self.dialogs.pending = None
        d = self.bot.settings.search_defaults
        query = Query(words=wish.words.replace(" ", "-"), place=d.place_id, radius=wish.radius_km or d.radius_km,
                      place_name=d.place_name)
        message_id = await self.bot.send_text(CHECKING)
        try:
            page = await self.bot.check(query)
        except LinkError as e:
            await self.bot.edit_message(message_id, escape(str(e)))
            return
        draft = Draft(message_id, query, page, page, page.offers.attributes, max_price=wish.max_price)
        self.dialogs.pending = draft
        await self._show(draft)

    async def open(self, tapped: CallbackQuery, s: Search) -> str | None:
        """A saved search, taken apart from its link."""
        query = read_link(s.link)
        if query.place:
            query = replace(query, place_name=town_name(query.place) or query.place_name)
        message_id = await self.bot.edit_message(tapped.message.message_id, CHECKING)
        try:
            base = await self.bot.check(replace(query, picks={}))
            shown = await self.bot.check(query) if query.picks else base
        except LinkError as e:
            html, keyboard = await self.dialogs.card_view(s)
            await self.bot.edit_message(message_id, f"⚠️ {escape(str(e))}\n\n{html}", keyboard)
            return "Not opened"
        # A saved value without results right now is missing on the page. It must not get lost.
        offers = dict(base.offers.attributes)
        for name, values in query.picks.items():
            known = {c.key for c in offers.get(name, [])}
            offers[name] = offers.get(name, []) + [Choice(v, v.replace("_", " ").capitalize()) for v in values if v not in known]
        draft = Draft(message_id, query, base, shown, offers, s.max_price_eur, s.min_price_eur, s)
        self.dialogs.pending = draft
        await self._show(draft)
        return None

    # ------------------------------------------------------------ input

    async def on_text(self, d: Draft, text: str) -> None:
        text = text.strip()
        d.note = ""
        try:
            if d.view == "radius" or (d.query.place and _ONLY_RADIUS.fullmatch(text)):
                radius = parse_radius(text)
                if radius is None:
                    raise ValueError("Send a number from 1 to 200.")
                await self._change(d, replace(d.query, radius=radius))
            elif d.view == "price":
                price = parse_max_price(text)
                if None not in (price, d.min_price) and price < d.min_price:
                    raise ValueError(f"That is below this search's minimum of {euros(d.min_price)}.")
                d.max_price = price
                await self._turn(d, "card")
            elif d.view == "place":
                towns = find_towns(text)
                if len(towns) == 1:
                    await self._move(d, towns[0])
                else:
                    d.places = towns
                    await self._turn(d, "place")
            else:
                await self.start(text)
        except ValueError as e:  # the step stays open for another try
            d.note = str(e)
            await self._show(d)

    async def on_button(self, tapped: CallbackQuery, revision: int, action: str, n: int, value: int) -> str | None:
        """Returns the toast."""
        d = self.dialogs.pending
        if not isinstance(d, Draft) or d.message_id != tapped.message.message_id:
            return OUTDATED
        if d.revision != revision:
            await self._show(d)  # in case the current view never reached the chat
            return OUTDATED
        d.note = ""
        choices = self._choices(d)
        match action:
            case "go" if n < len(FIELDS):
                d.ticks = set(d.query.picks.get(FIELDS[n], ()))
                d.everything = False
                d.places = await self._usual_places() if FIELDS[n] == "place" else []
                await self._turn(d, FIELDS[n])
            case "back":
                await self._turn(d, "card")
            case "more":
                d.everything = True
                await self._show(d)
            case "tick" if n < len(choices):
                # The button carries the value it sets, so a double tap can't flip it back.
                (d.ticks.add if value else d.ticks.discard)(choices[n].key)
                await self._show(d)
            case "done" if d.view in BUILDER_ATTRIBUTES:
                picks = {**d.query.picks, d.view: tuple(c.key for c in choices if c.key in d.ticks)}
                await self._change(d, replace(d.query, picks={k: v for k, v in picks.items() if v}))
            case "pick" if d.view == "category" and n <= len(choices):
                await self._change(d, replace(d.query, category=int(choices[n - 1].key) if n else None))
            case "pick" if d.view == "radius" and n in RADII:
                await self._change(d, replace(d.query, radius=n))
            case "pick" if d.view == "place" and n < len(d.places):
                await self._move(d, d.places[n])
            case "save":
                return await self._save(tapped, d)
            case "cancel":
                self.dialogs.pending = None
                if d.search:
                    await self.bot.edit(tapped, *await self.dialogs.card_view(await repo.get_search(self.bot.db, d.search.id)))
                else:
                    await self.bot.edit(tapped, "Cancelled, nothing was saved.")
            case _:
                return OUTDATED
        return None

    def _choices(self, d: Draft) -> list[Choice]:
        return d.base.offers.categories[:SHOWN] if d.view == "category" else d.offers.get(d.view, [])

    async def _usual_places(self) -> list[Place]:
        """The default place, then those of the existing searches."""
        defaults = self.bot.settings.search_defaults
        places = {defaults.place_id: defaults.place_name}
        for s in await repo.list_searches(self.bot.db, SearchState.ACTIVE, SearchState.PAUSED):
            q = code_parts(s.link)
            if q and q.place:
                places.setdefault(q.place, town_name(q.place) or q.place_name or f"Place {q.place}")
        return list(places.items())[:MAX_MATCHES]

    # ------------------------------------------------------------ changing the results

    async def _move(self, d: Draft, place: Place) -> None:
        await self._change(d, replace(d.query, place=place[0], place_name=place[1]))

    async def _change(self, d: Draft, query: Query) -> None:
        """Load what the new query needs, then show the card. On trouble the draft stays as it was."""
        if query.same_results(d.query):
            await self._turn(d, "card")
            return
        d.view, d.revision = "card", d.revision + 1
        d.message_id = await self.bot.edit_message(d.message_id, CHECKING)
        try:
            base, offers, dropped = d.base, d.offers, []
            if not replace(query, picks={}).same_results(replace(d.query, picks={})):
                base = await self.bot.check(replace(query, picks={}))
                offers = base.offers.attributes
                picks = {}
                for name, values in query.picks.items():
                    still = {c.key for c in offers.get(name, [])}
                    names = {c.key: c.name for c in d.offers.get(name, [])}
                    picks[name] = tuple(v for v in values if v in still)
                    dropped += [f"{LABELS[name]} {names.get(v, v)}" for v in values if v not in still]
                query = replace(query, picks={k: v for k, v in picks.items() if v})
            shown = await self.bot.check(query) if query.picks else base
        except LinkError as e:
            d.note = f"Not changed. {e}"
        else:
            d.query, d.base, d.shown, d.offers = query, base, shown, offers
            if dropped:
                d.note = f"Removed, because these results don't have it: {', '.join(dropped)}."
        finally:
            await self._show(d)

    # ------------------------------------------------------------ saving

    async def _save(self, tapped: CallbackQuery, d: Draft) -> str | None:
        if d.search:
            return await self._save_edit(tapped, d)
        defaults = self.bot.settings.search_defaults
        for attempt in range(3):
            try:
                search = await repo.add_search(self.bot.db, NewSearch(
                    name=await self._free_name(d), link=d.shown.link, source_link=d.shown.link,
                    filter_summary=d.shown.filter_summary, max_price_eur=d.max_price,
                    allow_vb_without_price=defaults.allow_vb_without_price, allow_free=defaults.allow_free,
                    initial_lookback=defaults.initial_lookback))
                break
            except sqlite3.IntegrityError:  # taken since we looked; try the next name
                if attempt == 2:
                    raise
        self.dialogs.pending = None
        return await self.dialogs.announce(tapped, search)

    async def _save_edit(self, tapped: CallbackQuery, d: Draft) -> str | None:
        self.dialogs.pending = None
        s = await repo.get_search(self.bot.db, d.search.id)
        if s is None or s.state is SearchState.ARCHIVED or s.link != d.search.link:
            return OUTDATED
        changes, note = {"max_price_eur": d.max_price}, "Saved."
        moved = not d.query.same_results(read_link(s.link))
        if moved:
            changes |= {"link": d.shown.link, "filter_summary": d.shown.filter_summary}
            note = "Saved. Only ads posted from now on are sent."
        await self.dialogs.apply(s, rebaseline=moved, **changes)
        html, keyboard = await self.dialogs.card_view(await repo.get_search(self.bot.db, s.id))
        await self.bot.edit(tapped, f"✅ {note}\n\n{html}", keyboard)
        return "Saved"

    async def _free_name(self, d: Draft) -> str:
        words = _title(d.query)
        name, n = words[:NAME_LIMIT].rstrip(), 1
        place = f" {d.query.place_name[:20]}" if d.query.place_name else ""
        while await repo.name_taken(self.bot.db, name):
            suffix = place if place and n == 1 else f"{place} {max(n, 2)}"
            name, n = words[:NAME_LIMIT - len(suffix)].rstrip() + suffix, n + 1
        return name

    # ------------------------------------------------------------ showing

    async def _turn(self, d: Draft, view: str) -> None:
        d.view, d.revision = view, d.revision + 1
        await self._show(d)

    async def _show(self, d: Draft) -> None:
        html, keyboard = self._card(d) if d.view == "card" else self._list(d)
        if d.note:
            html = f"⚠️ {escape(clip(d.note, 500))}\n\n{html}"
        d.message_id = await self.bot.edit_message(d.message_id, html, keyboard)

    def _card(self, d: Draft) -> tuple[str, InlineKeyboardMarkup]:
        q, page = d.query, d.shown
        lines = [f"<b>{escape(d.search.name if d.search else _title(q))}</b>"]
        if d.search and q.words:
            lines.append(f"Search words: {escape(q.words.replace('-', ' '))}")
        names = page.offers.category_names
        lines.append(f"Category: {escape(names.get(q.category, str(q.category))) if q.category else 'all'}")
        if q.place:
            lines.append(f"Place: {escape(_place_text(q))}")
        if d.min_price is None:
            lines.append(f"Maximum price: {'any' if d.max_price is None else euros(d.max_price)}")
        else:
            lines.append(f"Price: {range_text(d.min_price, d.max_price)}")
        attributes = [a for a in (MATERIAL, COLOUR, CONDITION) if d.offers.get(a)]
        if attributes:
            lines.append(" · ".join(f"{LABELS[a]}: {escape(self._picked(d, a))}" for a in attributes))
        if others := [unquote(o) for o in (*q.filters, *q.attributes)]:
            lines.append(f"Also: {escape(clip(' · '.join(others), 300))}")
        lines.append("")
        if page.total == 0:
            lines.append("No results right now. You will hear when one appears.")
        else:
            limited = (d.min_price, d.max_price) != (None, None)
            lines.append(f"{count_text(page.total)} results" + (" before the price limit" if limited else ""))
        lines += [f"• {escape(clip(t, 120))}" for t in page.sample_titles]

        fields = [("Category", 0)] if d.base.offers.categories or q.category else []
        fields += [("Place", 1), ("Radius", 2)] if q.place else []
        fields += [("Price", 3), *((LABELS[a], FIELDS.index(a)) for a in attributes)]
        buttons = [(text, _data(d, "go", n)) for text, n in fields]
        return "\n".join(lines), rows(
            *_pairs(buttons), [("✅ Save", _data(d, "save")), ("Cancel", _data(d, "cancel"))])

    def _list(self, d: Draft) -> tuple[str, InlineKeyboardMarkup]:
        q, back, choices = d.query, [("« Back", _data(d, "back"))], self._choices(d)
        match d.view:
            case "category":
                buttons = [[(_mark("All", q.category is None), _data(d, "pick", 0))]]
                buttons += [[(_mark(f"{c.name} ({count_text(c.count)})", c.key == str(q.category)), _data(d, "pick", n))]
                            for n, c in enumerate(choices, 1)]
                return "<b>Category</b>\nPick one.", rows(*buttons, back)
            case "place":
                names = [name for _, name in d.places]
                buttons = [(_mark(name if names.count(name) == 1 else f"{name} ({number})", number == q.place),
                            _data(d, "pick", n)) for n, (number, name) in enumerate(d.places)]
                return (f"<b>Place</b>\nNow: {escape(_place_text(q))}\nPick one, or type the name of a town in "
                        "Nordrhein-Westfalen."), rows(*_pairs(buttons), back)
            case "radius":
                return "<b>Radius</b>\nPick one in km, or type a number from 1 to 200.", rows(
                    [(_mark(str(n), n == q.radius), _data(d, "pick", n)) for n in RADII], back)
            case "price":
                now = "any" if d.max_price is None else euros(d.max_price)
                return f"<b>Maximum price</b>\nNow: {now}\nSend a number like 50, or off.", rows(back)
        shown = choices if d.everything else choices[:SHOWN]
        buttons = [(_mark(f"{c.name} ({count_text(c.count)})", c.key in d.ticks),
                    _data(d, "tick", n, int(c.key not in d.ticks))) for n, c in enumerate(shown)]
        more = [[(f"More ({len(choices) - len(shown)})", _data(d, "more"))]] if len(shown) < len(choices) else []
        text = f"<b>{LABELS[d.view]}</b>\nTick one or more; an ad needs only one of them."
        if hidden := [c.name for c in choices[len(shown):] if c.key in d.ticks]:
            text += f"\nAlso ticked: {escape(', '.join(hidden))}"
        return text, rows(*_pairs(buttons), *more, [("Done", _data(d, "done")), *back])

    def _picked(self, d: Draft, attribute: str) -> str:
        picks = d.query.picks.get(attribute, ())
        return ", ".join(c.name for c in d.offers[attribute] if c.key in picks) or "any"


def _title(q: Query) -> str:
    words = q.words.replace("-", " ")
    return words[:1].upper() + words[1:]


def _place_text(q: Query) -> str:
    name = q.place_name or f"Place {q.place}"
    return f"{name} + {q.radius} km" if q.radius else name


def _mark(text: str, chosen: bool) -> str:
    return f"✅ {text}" if chosen else text


def _pairs(buttons: list) -> list[list]:
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def _data(d: Draft, action: str, *numbers: int) -> str:
    """Telegram allows 64 bytes, so buttons carry positions and never values."""
    return ":".join(map(str, ("f", d.revision, action, *numbers)))
