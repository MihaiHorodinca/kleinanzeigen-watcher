"""What messages look like. Pure functions; every dynamic text is escaped here."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime

import discord
from discord import ui

from ..distance import Point, step
from ..models import AdSummary, PriceType, Search, SearchState

TEXT_LIMIT = 300  # characters of the description
PHOTOS = 4  # one large, the others small below
OPTIONS = 25  # entries Discord allows in one dropdown
ENOUGH_RATED = 10  # before that, a percentage says nothing
REPORT_LIMIT = 1900  # Discord takes 2,000
LISTED = 40   # searches the panel spells out; more would not fit in one message
RATINGS = {"love": "😍", "like": "🙂", "pass": "😐", "never": "🚫"}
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


def ago(when: datetime) -> str:
    """Discord keeps this current by itself, in the reader's own time zone."""
    return discord.utils.format_dt(when, "R")


# ---------------------------------------------------------------- the card of one ad

_SIDE = r"(\d{1,3}(?:,\d)?)\s*(?:cm)?"
_SIZE = re.compile(rf"(?<!\d){_SIDE}\s*[x×*]\s*{_SIDE}(?:\s*[x×*]\s*{_SIDE})?(?<=cm)", re.IGNORECASE)
_NAMED_SIDE = re.compile(r"\b(Breite|Höhe|Tiefe|Länge|Durchmesser)\W{0,3}(?:ca\W{0,2})?(\d{1,3}(?:,\d)?)\s*cm", re.IGNORECASE)


def size_text(description: str) -> str:
    """`80 × 40 × 90 cm` or `Breite 80, Höhe 90 cm`, if the seller wrote it. Without "cm" it could be anything."""
    if m := _SIZE.search(description):
        return " × ".join(side for side in m.groups() if side) + " cm"
    sides = {name.capitalize(): cm for name, cm in reversed(_NAMED_SIDE.findall(description))}  # the first of each wins
    return ", ".join(f"{name} {cm}" for name, cm in reversed(sides.items())) + " cm" if sides else ""


def photos(ad: AdSummary) -> tuple[str, ...]:
    return (ad.photos or ((ad.thumb_url,) if ad.thumb_url else ()))[:PHOTOS]


def head_text(ad: AdSummary, home: Point | None) -> str:
    """First on the card, so it is also what a phone notification shows."""
    place = re.sub(r"^\d{5}\s*", "", clip(ad.location_text, 100))
    if home and ad.position:
        far = step(home, ad.position)
    else:  # from the middle of the search's own place
        far = "" if ad.distance_km is None else f"{ad.distance_km:g}".replace(".", ",") + " km"
    details = [place, far, "Versand" if ad.shipping else "", "Händler" if ad.commercial else ""]
    lines = [f"## {price_text(ad)}", f"**{esc(clip(ad.title, 200))}**"]
    if ad.score:
        lines.append(f"{'💰 ' if ad.score.bargain else ''}**{ad.score.value}/10** · {esc(ad.score.reason)}")
    return "\n".join([*lines, esc(" · ".join(d for d in details if d))])


def body_text(ad: AdSummary) -> str:
    facts = [ad.attributes.get("Zustand", ""), ad.attributes.get("Material", ""), size_text(ad.description)]
    lines = [esc(clip(" · ".join(f for f in facts if f), 200)), esc(clip(ad.description or ad.snippet, TEXT_LIMIT))]
    return "\n".join(line for line in lines if line)


def card_view(ad: AdSummary, home: Point | None, rating: str | None = None, *, explained: bool = False,
              photo: bool = True) -> ui.LayoutView:
    """`bot.py` handles the buttons by their ID, so they still work after a restart."""
    items: list[ui.Item] = [ui.TextDisplay(head_text(ad, home))]
    if photo and (urls := photos(ad)):
        items.append(_gallery(urls[:1]))
        if urls[1:]:
            items.append(_gallery(urls[1:]))
    if body := body_text(ad):
        items.append(ui.TextDisplay(body))

    def rate(value: str, icon: str) -> ui.Button:
        chosen = discord.ButtonStyle.success if rating == value else discord.ButtonStyle.secondary
        return ui.Button(emoji=icon, style=chosen, custom_id=f"fb:{ad.ad_id}:{value}")

    items.append(ui.ActionRow(ui.Button(label="Open", emoji="🔗", url=ad.url), *(rate(k, icon) for k, icon in RATINGS.items())))
    if rating:
        items.append(ui.ActionRow(ui.Button(label="Why? ✓" if explained else "Why?", custom_id=f"why:{ad.ad_id}")))
    free = ad.price_type is PriceType.FREE
    return fixed(ui.Container(*items, accent_colour=discord.Colour.green() if free else None))


def _gallery(urls: tuple[str, ...]) -> ui.MediaGallery:
    return ui.MediaGallery(*(discord.MediaGalleryItem(url) for url in urls))


def fixed(*items: ui.Item) -> ui.LayoutView:
    """A message whose buttons the library must not keep in memory: there are hundreds a day."""
    view = ui.LayoutView(timeout=None)
    for item in items:
        view.add_item(item)
    view.stop()
    return view


# ---------------------------------------------------------------- the control panel

def status_text(last_run: Mapping | None, counts: Mapping[str, int], *, paused: bool,
                backoff_until: datetime | None, now: datetime, streak: str = "") -> str:
    """`last_run` is a row of `runs`; `counts` comes from repo.day_counts."""
    lines = ["⏸ **Paused.** Nothing is checked or sent." if paused else "▶️ **Running**"]
    if streak:
        lines.append(streak)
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


def report_text(*, last_run: Mapping | None, last_backup: datetime | None, runs: Mapping[str, int], ai: Mapping[str, int],
                taste: bool, spent: float, limit: float, searches: Iterable[Mapping]) -> str:
    """The last 7 days. Lines instead of a table: phones wrap a table."""
    checked = ago(datetime.fromisoformat(last_run["finished_at"] or last_run["started_at"])) if last_run else "none yet"
    lines = [
        "**Health** · 7 days",
        f"Last check {checked} · last backup {ago(last_backup) if last_backup else 'not known yet'}",
        f"{sum(runs.get(k, 0) for k in ('ok', 'error', 'blocked'))} checks · {runs.get('blocked', 0)} blocks · {runs.get('error', 0)} errors",
        "", "**AI** · 7 days" + ("" if taste else " · off, there is no taste description"),
        f"${spent:.2f} of ${limit:g} this month · {ai['scored']} ads scored · {ai['unscored']} without a score"]
    if ai["rated"] >= ENOUGH_RATED:
        lines.append(f"Agrees with you on {ai['agreed'] / ai['rated']:.0%} of {ai['rated']} rated ads")
    else:
        lines.append(f"Agreement with you: after {ENOUGH_RATED} rated ads with a score, now {ai['rated']}")
    lines += ["", "**Searches** · 7 days"]
    rows = [f"**{esc(s['name'])}** · {s['ads']} ads" + (f" · average {s['average']:.1f}" if s["average"] is not None else "")
            + "\n" + " · ".join(f"{icon} {s[k]}" for k, icon in RATINGS.items()) for s in searches]
    text = "\n".join(lines)
    for n, row in enumerate(rows):
        if len(text) + len(row) > REPORT_LIMIT:
            return f"{text}\n… and {len(rows) - n} more"
        text += "\n" + row
    return text if rows else text + "\nNone yet"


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
        ui.Button(label="Check now", emoji="🔎", custom_id="panel:run"), pause,
        ui.Button(label="Taste", emoji="🎨", custom_id="panel:taste"),
        ui.Button(label="Status", emoji="📊", custom_id="panel:status")))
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
        f"Wishes: {esc(clip(s.wishes, 300)) or 'none'}",
        f"Last check: {last} · {new_this_week} new in 7 days",
    ])


def on(value: bool) -> str:
    return "on" if value else "off"
