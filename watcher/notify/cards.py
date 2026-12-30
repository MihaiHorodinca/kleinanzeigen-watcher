"""What messages look like. Pure functions; every dynamic text is escaped here."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

import discord
from discord import ui

from ..config import BERLIN
from ..models import AdSummary, PriceType, Search, SearchState

SNIPPET_LIMIT = 160
OPTIONS = 25  # entries Discord allows in one dropdown
LISTED = 40   # searches the panel spells out; more would not fit in one message
ICONS = {SearchState.ACTIVE: "🟢", SearchState.PAUSED: "⏸", SearchState.ARCHIVED: "🗄"}


def clip(text: str, limit: int) -> str:
    """Collapse whitespace and cut. Call before escaping, never after."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def esc(text: str) -> str:
    return discord.utils.escape_markdown(text)


def euros(n: int) -> str:
    return f"{n:,}".replace(",", ".") + " €"


def count_text(n: int | None) -> str:
    return "unknown" if n is None else f"{n:,}".replace(",", ".")


def price_text(ad: AdSummary) -> str:
    if ad.price_type is PriceType.FREE:
        return "Zu verschenken"
    vb = ad.price_type is PriceType.VB
    if ad.price_eur is None:
        return "VB" if vb else "Preis unbekannt"
    return euros(ad.price_eur) + (" VB" if vb else "")


def range_text(low: int | None, high: int | None) -> str:
    if low is None and high is None:
        return "any"
    if low is None:
        return f"up to {euros(high)}"
    if high is None:
        return f"from {euros(low)}"
    return f"{euros(low)} – {euros(high)}"


def date_text(when: datetime, now: datetime, *, date_only: bool = False) -> str:
    local = when.astimezone(BERLIN)
    days = (now.astimezone(BERLIN).date() - local.date()).days
    if days not in (0, 1):
        return f"{local:%d.%m.}"
    day = "Gestern" if days else "Heute"
    return day if date_only else f"{day} {local:%H:%M}"


def ago(when: datetime) -> str:
    """Discord keeps this current by itself, in the reader's own time zone."""
    return discord.utils.format_dt(when, "R")


# ---------------------------------------------------------------- the card of one ad

def card_text(search_name: str, ad: AdSummary, now: datetime) -> str:
    place = clip(ad.location_text, 150)
    if ad.distance_km is not None:
        distance = f"{ad.distance_km:g}".replace(".", ",") + " km"
        place = f"{place} ({distance})" if place else distance
    details = [
        price_text(ad),
        place,
        date_text(ad.posted_at, now, date_only=ad.posted_date_only) if ad.posted_at else "",
        "Versand möglich" if ad.shipping else "",
    ]
    lines = [
        f"🔎 {esc(clip(search_name, 60))}",
        f"**{esc(clip(ad.title, 300))}**",
        esc(" · ".join(d for d in details if d)),
    ]
    if snippet := clip(ad.snippet, SNIPPET_LIMIT):
        lines.append(f"Snippet: {esc(snippet)}")
    return "\n".join(lines)


def card_view(search_name: str, ad: AdSummary, now: datetime, rating: str | None = None, *,
              photo: bool = True, large: bool = False) -> ui.LayoutView:
    """`bot.py` handles the buttons by their ID, so they still work after a restart."""
    text = ui.TextDisplay(card_text(search_name, ad, now))
    url = ad.thumb_url if photo else None
    if url and large:
        body = [ui.MediaGallery(discord.MediaGalleryItem(url)), text]
    elif url:
        body = [ui.Section(text, accessory=ui.Thumbnail(url))]
    else:
        body = [text]

    def rate(value: str, icon: str) -> ui.Button:
        chosen = discord.ButtonStyle.success if rating == value else discord.ButtonStyle.secondary
        return ui.Button(emoji=icon, style=chosen, custom_id=f"fb:{ad.ad_id}:{value}")

    return fixed(ui.Container(*body, ui.ActionRow(
        ui.Button(label="Open", emoji="🔗", url=ad.url), rate("up", "👍"), rate("down", "👎"))))


def fixed(*items: ui.Item) -> ui.LayoutView:
    """A message whose buttons the library must not keep in memory: there are hundreds a day."""
    view = ui.LayoutView(timeout=None)
    for item in items:
        view.add_item(item)
    view.stop()
    return view


# ---------------------------------------------------------------- the control panel

def status_text(last_run: Mapping | None, counts: Mapping[str, int], *, paused: bool,
                backoff_until: datetime | None, now: datetime) -> str:
    """`last_run` is a row of `runs`; `counts` comes from repo.day_counts."""
    lines = ["⏸ **Paused.** Nothing is checked or sent." if paused else "▶️ **Running**"]
    if backoff_until and backoff_until > now:
        lines.append(f"⚠️ Kleinanzeigen blocked the watcher. Next try {ago(backoff_until)}")
    if last_run is None:
        lines.append("Last check: none yet")
    else:
        when = datetime.fromisoformat(last_run["finished_at"] or last_run["started_at"])
        lines.append(f"Last check: {ago(when)}, {esc(str(last_run['outcome']))}")
        if last_run["error"]:
            lines.append(f"Error: {esc(clip(str(last_run['error']), 300))}")
    lines.append(f"Today: {counts['new']} new · {counts['passed']} passed the rules · {counts['sent']} sent")
    return "\n".join(lines)


def panel_view(status: str, searches: list[tuple[Search, int]], *, paused: bool, nonce: str) -> ui.LayoutView:
    """`searches` with their new ads this week. A new `nonce` clears the choice the dropdown still shows."""
    current = [(s, new) for s, new in searches if s.state is not SearchState.ARCHIVED]
    lines = [f"{ICONS[s.state]} " + (f"<#{s.channel_id}>" if s.channel_id else esc(s.name)) + f" · {new} new in 7 days"
             for s, new in current[:LISTED]]
    if len(current) > LISTED:
        lines.append(f"… and {len(current) - LISTED} more")
    items: list[ui.Item] = [
        ui.TextDisplay(f"## Kleinanzeigen Watcher\n{status}"), ui.Separator(),
        ui.TextDisplay("\n".join(lines) or "No searches yet. Start with **New search**.")]
    ordered = [s for s, _ in current] + [s for s, _ in searches if s.state is SearchState.ARCHIVED]
    for start in range(0, len(ordered), OPTIONS):
        items.append(ui.ActionRow(ui.Select(
            custom_id=f"panel:open:{start}:{nonce}", placeholder="Open a search",
            options=[discord.SelectOption(label=s.name, value=str(s.id), emoji=ICONS[s.state])
                     for s in ordered[start:start + OPTIONS]])))
    pause = ui.Button(label="Resume", emoji="▶️", custom_id="panel:resume", style=discord.ButtonStyle.success) if paused \
        else ui.Button(label="Pause", emoji="⏸", custom_id="panel:pause")
    items.append(ui.ActionRow(
        ui.Button(label="New search", emoji="➕", custom_id="panel:new", style=discord.ButtonStyle.primary),
        ui.Button(label="Check now", emoji="🔎", custom_id="panel:run"), pause))
    return fixed(ui.Container(*items))


# ---------------------------------------------------------------- one search

def search_text(s: Search, new_this_week: int) -> str:
    def words(items: tuple[str, ...]) -> str:
        return esc(clip(", ".join(items), 400)) or "none"

    last = f"{ago(s.last_run_at)}, {s.last_new_ads or 0} new" if s.last_run_at else "never"
    return "\n".join([
        f"{ICONS[s.state]} **{esc(s.name)}** · {s.state}" + (f" · <#{s.channel_id}>" if s.channel_id else ""),
        f"Filters: {esc(clip(s.filter_summary, 400)) or 'none'}",
        f"Price: {range_text(s.min_price_eur, s.max_price_eur)}",
        f"VB without a price: {on(s.allow_vb_without_price)} · Free ads: {on(s.allow_free)}",
        f"Block words ({'title and description' if s.block_in_snippet else 'title only'}): {words(s.block_words)}",
        f"Required words: {words(s.required_words)}",
        f"Last check: {last} · {new_this_week} new in 7 days",
    ])


def on(value: bool) -> str:
    return "on" if value else "off"
