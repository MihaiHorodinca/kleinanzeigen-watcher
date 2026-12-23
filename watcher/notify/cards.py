"""Message formatting for Telegram. Pure functions; every dynamic text is HTML-escaped here."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from html import escape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from ..config import BERLIN
from ..models import AdSummary, PriceType

MESSAGE_LIMIT = 4096
SNIPPET_LIMIT = 160
SAMPLE_AD_ID = "sample"


def _units(text: str) -> int:
    """Length the way Telegram counts it: UTF-16 code units, so an emoji is 2."""
    return len(text.encode("utf-16-le")) // 2


def clip(text: str, limit: int) -> str:
    """Collapse whitespace and cut to `limit` units. Call before escaping, never after."""
    text = " ".join(text.split())
    if _units(text) <= limit:
        return text
    cut = text.encode("utf-16-le")[: (limit - 1) * 2].decode("utf-16-le", "ignore")
    return cut.rstrip() + "…"


def euros(n: int) -> str:
    return f"{n:,}".replace(",", ".") + " €"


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


def card_html(search_name: str, ad: AdSummary, now: datetime) -> str:
    # The per-field cuts add up to under 1,000, so the caption stays within Telegram's 1,024.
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
        f"🔎 {escape(clip(search_name, 60))}",
        f"<b>{escape(clip(ad.title, 300))}</b>",
        escape(" · ".join(d for d in details if d)),
    ]
    if snippet := clip(ad.snippet, SNIPPET_LIMIT):
        lines.append(f"Snippet: {escape(snippet)}")
    return "\n".join(lines)


def rating_keyboard(ad_id: str, url: str, rating: str | None = None) -> InlineKeyboardMarkup:
    def button(value: str, icon: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(f"✅ {icon}" if rating == value else icon, callback_data=f"fb:{ad_id}:{value}")

    return InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Open", url=url), button("up", "👍"), button("down", "👎")]])


def card_keyboard(ad: AdSummary, rating: str | None = None) -> InlineKeyboardMarkup:
    return rating_keyboard(ad.ad_id, ad.url, rating)


def summary_html(items: list[tuple[str, AdSummary]], heading: str) -> list[str]:
    """One line per ad under a plain-text heading, as many messages as it takes."""
    lines = [f"<b>{escape(clip(heading, 200))}</b>"]
    lines += [
        f'• <a href="{escape(ad.url)}">{escape(clip(ad.title, 120))}</a> · '
        f"{escape(price_text(ad))} · {escape(clip(name, 60))}"
        for name, ad in items
    ]
    messages = [lines[0]]
    for line in lines[1:]:
        # Counts the markup too, which is stricter than Telegram.
        if _units(messages[-1]) + 1 + _units(line) > MESSAGE_LIMIT:
            messages.append(line)
        else:
            messages[-1] += "\n" + line
    return messages


def status_html(
    last_run: Mapping | None, counts: Mapping[str, int], *, paused: bool, backoff_until: datetime | None, now: datetime
) -> str:
    """`last_run` is a row of `runs`; `counts` comes from repo.day_counts."""
    lines = ["⏸ <b>Paused</b> (/resume to continue)" if paused else "▶️ <b>Running</b>"]
    if backoff_until and backoff_until > now:
        until = backoff_until.astimezone(BERLIN)
        lines.append(f"⚠️ Backing off after a block until {until:%d.%m. %H:%M} (/resume to clear)")
    if last_run is None:
        lines.append("Last run: none yet")
    else:
        when = datetime.fromisoformat(last_run["finished_at"] or last_run["started_at"])
        lines.append(f"Last run: {date_text(when, now)}, {escape(str(last_run['outcome']))}")
        if last_run["error"]:
            lines.append(f"Error: {escape(clip(str(last_run['error']), 300))}")
    lines.append(f"Today: {counts['new']} new · {counts['passed']} passed the rules · {counts['sent']} sent")
    return "\n".join(lines)


def sample_ad(now: datetime) -> AdSummary:
    return AdSummary(
        ad_id=SAMPLE_AD_ID,
        url="https://www.kleinanzeigen.de/",
        title="Messing Stehlampe 70er, Opalglas",
        price_eur=45,
        price_type=PriceType.VB,
        location_text="50823 Ehrenfeld",
        distance_km=6,
        posted_at=now,
        snippet="Schöne alte Stehlampe aus Messing, funktioniert einwandfrei. <Beispiel & Test>",
        shipping=True,
    )
