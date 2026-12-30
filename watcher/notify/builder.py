"""Building or changing a search: the unfinished draft and what it loads. dialogs.py shows it.

docs/search-builder.md has the full description.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from urllib.parse import unquote

from ..collector.check import LABELS, Checked
from ..collector.links import COLOUR, CONDITION, MATERIAL, LinkError, Query, extract_url, parse_wish, read_link
from ..collector.preview import Preview
from ..collector.towns import Place, town_name
from ..config import SearchDefaults
from ..models import Choice, NewSearch, PageFilters, Search, SearchState
from ..storage import repo
from ..storage.db import Database
from .cards import clip, count_text, esc, euros, range_text

ATTRIBUTES = (MATERIAL, COLOUR, CONDITION)
NAME_LIMIT = 40
WORDS_LIMIT = 800  # characters for a whole list
_NUMBER = r"\d{1,3}(?:\.\d{3}){1,2}|\d{1,7}"


# ---------------------------------------------------------------- reading typed input

def parse_max_price(text: str) -> int | None:
    text = re.sub(r"[\s€]|euro", "", text.lower()).removeprefix("bis")
    if not text:
        return None
    if re.fullmatch(_NUMBER, text):
        return int(text.replace(".", ""))
    raise ValueError("The maximum price must be a number like 50, or empty.")


def parse_price(text: str) -> tuple[int | None, int | None]:
    text = re.sub(r"[\s€]", "", text).replace("–", "-")
    if not text:
        return None, None
    m = re.fullmatch(f"({_NUMBER})?-({_NUMBER})?", text)
    if not m or not any(m.groups()):
        raise ValueError("The price must be a range like 20-100, -100 or 20-, or empty.")
    low, high = (int(v.replace(".", "")) if v else None for v in m.groups())
    if low is not None and high is not None and low > high:
        raise ValueError("The minimum price is above the maximum.")
    return low, high


def parse_words(text: str) -> tuple[str, ...]:
    words = {w.casefold(): w for part in re.split(r"[,\n]", text) if (w := " ".join(part.split()))}
    if len(", ".join(words.values())) > WORDS_LIMIT:
        raise ValueError(f"That list is too long (over {WORDS_LIMIT} characters).")
    return tuple(words.values())


async def valid_name(db: Database, text: str, current: str | None = None) -> str:
    name = " ".join(text.split())
    if not name or len(name) > NAME_LIMIT:
        raise ValueError(f"A name needs 1 to {NAME_LIMIT} characters.")
    if name != current and await repo.name_taken(db, name):
        raise ValueError("That name is already used (archived searches count too).")
    return name


# ---------------------------------------------------------------- the draft

@dataclass(frozen=True)
class Draft:
    """An unfinished search. `shown` always belongs to `query`, so what is saved was checked."""
    query: Query
    base: Checked  # the results without material, colour and condition: only they list every choice
    shown: Checked
    offers: dict[str, list[Choice]]
    max_price: int | None = None
    min_price: int | None = None
    search: Search | None = None  # the one being changed
    fixed: bool = False  # from a link whose filters we can't change here
    note: str = field(default="", compare=False)

    @property
    def words(self) -> str:
        return self.query.words.replace("-", " ")

    @property
    def categories(self) -> list[Choice]:
        """What the base page offers, and always the one in use."""
        found = list(self.base.offers.categories)
        used = self.query.category
        if used and str(used) not in {c.key for c in found}:
            found.insert(0, Choice(str(used), self.base.offers.category_names.get(used, str(used)), self.base.total or 0))
        return found

    def text(self) -> str:
        q, page = self.query, self.shown
        lines = [f"⚠️ {esc(clip(self.note, 300))}\n"] if self.note else []
        lines.append(f"**{esc(self.search.name if self.search else title(q, page))}**")
        if self.fixed:
            lines.append(f"Filters: {esc(clip(page.filter_summary, 400)) or 'none'}")
        else:
            if self.search and q.words:
                lines.append(f"Search words: {esc(self.words)}")
            lines.append(f"Place: {esc(place_text(q))}")
        lines.append(f"Price: {range_text(self.min_price, self.max_price)}")
        if not self.fixed and (others := [unquote(o) for o in (*q.filters, *q.attributes)]):
            lines.append(f"Also: {esc(clip(' · '.join(others), 200))}")
        lines.append("")
        if page.total == 0:
            lines.append("No results right now. You will hear when one appears.")
        else:
            limited = (self.min_price, self.max_price) != (None, None)
            lines.append(f"{count_text(page.total)} results" + (" before the price limit" if limited else ""))
        return "\n".join(lines + [f"• {esc(clip(t, 100))}" for t in page.sample_titles])


def title(q: Query, page: Checked) -> str:
    words = q.words.replace("-", " ") or page.filter_summary.partition(" · ")[0] or "Search"
    return words[:1].upper() + words[1:]


def place_text(q: Query) -> str:
    if not q.place:
        return "all of Germany"
    name = q.place_name or f"Place {q.place}"
    return f"{name} + {q.radius} km" if q.radius else name


class Builder:
    """Loads and saves drafts. Every method raises ValueError (LinkError too) with a hint for the person."""

    def __init__(self, db: Database, defaults: SearchDefaults, preview: Callable[[str], Awaitable[Preview]],
                 check: Callable[[Query], Awaitable[Checked]]):
        self.db, self.defaults, self.preview, self.check = db, defaults, preview, check

    async def start(self, text: str, max_price: int | None, place: Place, radius: int) -> Draft:
        if extract_url(text):
            return await self._from_link(text, max_price)
        wish = parse_wish(text)
        query = Query(words=wish.words.replace(" ", "-"), place=place[0], place_name=place[1],
                      radius=wish.radius_km or radius)
        page = await self.check(query)
        return Draft(query, page, page, page.offers.attributes, wish.max_price or max_price)

    async def _from_link(self, text: str, max_price: int | None) -> Draft:
        p = await self.preview(text)
        note = " ".join(p.warnings)
        if max_price is None:
            max_price = p.max_price
        if None not in (p.min_price, max_price) and max_price < p.min_price:
            raise ValueError(f"That maximum price is below the link's minimum of {euros(p.min_price)}.")
        try:
            draft = await self._load(read_link(p.link))
        except LinkError as e:  # the link itself works, only the dropdowns don't
            page = Checked(p.link, p.filter_summary, p.total, p.sample_titles, PageFilters())
            draft = Draft(Query(), page, page, {}, fixed=True)
            note = f"{note} The filters can't be changed here. {e}".strip()
        return replace(draft, min_price=p.min_price, max_price=max_price, note=note)

    async def open(self, s: Search) -> Draft:
        """A saved search, taken apart from its link."""
        return replace(await self._load(read_link(s.link)), search=s, min_price=s.min_price_eur, max_price=s.max_price_eur)

    async def _load(self, query: Query) -> Draft:
        if query.place:
            query = replace(query, place_name=town_name(query.place) or query.place_name)
        base = await self.check(replace(query, picks={}))
        shown = await self.check(query) if query.picks else base
        # A saved value without results right now is missing on the page. It must not get lost.
        offers = dict(base.offers.attributes)
        for name, values in query.picks.items():
            known = {c.key for c in offers.get(name, [])}
            offers[name] = [Choice(v, v.replace("_", " ").capitalize()) for v in values if v not in known] + offers.get(name, [])
        return Draft(query, base, shown, offers)

    async def change(self, d: Draft, query: Query) -> Draft:
        """Load what the new query needs, and nothing if the results stay the same."""
        if query.same_results(d.query):
            return replace(d, note="")
        base, offers, dropped = d.base, d.offers, []
        if not replace(query, picks={}).same_results(replace(d.query, picks={})):
            base = await self.check(replace(query, picks={}))
            offers, picks = base.offers.attributes, {}
            for name, values in query.picks.items():
                still = {c.key for c in offers.get(name, [])}
                names = {c.key: c.name for c in d.offers.get(name, [])}
                picks[name] = tuple(v for v in values if v in still)
                dropped += [f"{LABELS[name]} {names.get(v, v)}" for v in values if v not in still]
            query = replace(query, picks={k: v for k, v in picks.items() if v})
        shown = await self.check(query) if query.picks else base
        note = f"Removed, because these results don't have it: {', '.join(dropped)}." if dropped else ""
        return replace(d, query=query, base=base, shown=shown, offers=offers, note=note)

    async def change_basics(self, d: Draft, text: str, max_price: int | None, place: Place | None, radius: int) -> Draft:
        """The form's fields. Untouched words stay exactly as they are in the link."""
        words, wished = d.query.words, None
        if extract_url(text):
            raise ValueError("Links work only in New search.")
        if " ".join(text.split()) != d.words:
            wish = parse_wish(text)
            words, wished = wish.words.replace(" ", "-"), wish.radius_km
            max_price = wish.max_price or max_price
        if None not in (max_price, d.min_price) and max_price < d.min_price:
            raise ValueError(f"The maximum price is below this search's minimum of {euros(d.min_price)}.")
        query = replace(d.query, words=words)
        if place:
            query = replace(query, place=place[0], place_name=place[1], radius=wished or radius or None)
        return replace(await self.change(d, query), max_price=max_price)

    async def save(self, d: Draft) -> tuple[Search, bool]:
        """The saved search, and whether it now covers other ads."""
        if d.search:
            return await self._save_edit(d)
        for attempt in range(3):
            try:
                return await repo.add_search(self.db, NewSearch(
                    name=await self._free_name(d), link=d.shown.link, source_link=d.shown.link,
                    filter_summary=d.shown.filter_summary, min_price_eur=d.min_price, max_price_eur=d.max_price,
                    allow_vb_without_price=self.defaults.allow_vb_without_price, allow_free=self.defaults.allow_free,
                    initial_lookback=self.defaults.initial_lookback)), True
            except sqlite3.IntegrityError:  # taken since we looked; try the next name
                if attempt == 2:
                    raise

    async def _save_edit(self, d: Draft) -> tuple[Search, bool]:
        s = await repo.get_search(self.db, d.search.id)
        if s.state is SearchState.ARCHIVED or s.link != d.search.link:
            raise ValueError("Someone changed this search in the meantime. Open it again.")
        changes = {"max_price_eur": d.max_price}
        moved = not d.query.same_results(read_link(s.link))
        if moved:
            changes |= {"link": d.shown.link, "filter_summary": d.shown.filter_summary}
        return await apply(self.db, s, rebaseline=moved, **changes), moved

    async def _free_name(self, d: Draft) -> str:
        words = title(d.query, d.shown)
        name, n = words[:NAME_LIMIT].rstrip(), 1
        place = f" {d.query.place_name[:20]}" if d.query.place_name else ""
        while await repo.name_taken(self.db, name):
            suffix = place if place and n == 1 else f"{place} {max(n, 2)}"
            name, n = words[:NAME_LIMIT - len(suffix)].rstrip() + suffix, n + 1
        return name


async def apply(db: Database, s: Search, *, rebaseline: bool = False, **changes) -> Search:
    """One version for the whole change, none when nothing differs."""
    if any(getattr(s, k) != v for k, v in changes.items()):
        return await repo.update_criteria(db, s.id, "edit", rebaseline=rebaseline, **changes)
    return s
