from datetime import UTC, datetime
from html import unescape
from html.parser import HTMLParser

import pytest

from tests.helpers import ad
from watcher.models import PriceType
from watcher.notify import cards

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)  # 21:00 in Berlin


class _Text(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.text, self.open = "", []
        self.feed(html)
        self.close()

    def handle_data(self, data):
        self.text += data

    def handle_starttag(self, tag, attrs):
        self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag


def visible(html: str) -> str:
    parsed = _Text(html)
    assert not parsed.open
    return parsed.text


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def test_card_matches_the_spec():
    a = ad(1, title="Messing Stehlampe 70er, Opalglas", price_eur=45, price_type=PriceType.VB,
           location_text="Ehrenfeld", distance_km=6.0, shipping=True, snippet="Schöne  alte\nStehlampe",
           posted_at=datetime(2026, 12, 23, 16, 42, tzinfo=UTC))
    assert cards.card_html("Lamps", a, NOW) == (
        "🔎 Lamps\n<b>Messing Stehlampe 70er, Opalglas</b>\n"
        "45 € VB · Ehrenfeld (6 km) · Heute 17:42 · Versand möglich\nSnippet: Schöne alte Stehlampe")


def test_optional_parts_are_left_out():
    html = cards.card_html("X", ad(1, posted_at=None), NOW)
    assert html == "🔎 X\n<b>Kommode 1</b>\n50 €"


@pytest.mark.parametrize("price, kind, text", [
    (45, PriceType.VB, "45 € VB"), (None, PriceType.VB, "VB"), (None, PriceType.FREE, "Zu verschenken"),
    (None, PriceType.UNKNOWN, "Preis unbekannt"), (12500, PriceType.FIXED, "12.500 €"),
])
def test_price(price, kind, text):
    assert cards.price_text(ad(1, price_eur=price, price_type=kind)) == text


@pytest.mark.parametrize("when, date_only, text", [
    (datetime(2026, 12, 22, 23, 30, tzinfo=UTC), False, "Heute 00:30"),  # already today in Berlin
    (datetime(2026, 12, 22, 16, 42, tzinfo=UTC), False, "Gestern 17:42"),
    (datetime(2026, 12, 20, 23, 0, tzinfo=UTC), True, "21.12."),
    (datetime(2026, 12, 22, 23, 0, tzinfo=UTC), True, "Heute"),
])
def test_date(when, date_only, text):
    assert cards.date_text(when, NOW, date_only=date_only) == text


@pytest.mark.parametrize("filler", ["<&\"'>", "😀", "a" * 7 + " "])
def test_escaping_and_caption_limit(filler):
    long = filler * 1000
    html = cards.card_html(long, ad(1, title=long, location_text=long, snippet=long, distance_km=12.5,
                                    shipping=True, posted_at=NOW), NOW)
    text = visible(html)
    assert units(text) <= 1024
    assert units(text.split("Snippet: ")[1]) <= 160
    assert "<&" not in html and "�" not in text


def test_keyboard():
    row = cards.card_keyboard(ad(7), "down").inline_keyboard[0]
    assert [b.text for b in row] == ["🔗 Open", "👍", "✅ 👎"]
    assert row[0].url == ad(7).url
    assert [b.callback_data for b in row[1:]] == ["fb:7:up", "fb:7:down"]


def test_summary_splits_on_lines():
    items = [("Lamps & <Co>", ad(n, title="<Kommode & Co> " * 10)) for n in range(60)]
    messages = cards.summary_html(items, "60 <more>")
    assert len(messages) > 1
    assert messages[0].startswith("<b>60 &lt;more&gt;</b>\n")
    assert all(units(m) <= 4096 and visible(m) for m in messages)
    joined = "\n".join(messages)
    assert joined.count("<a href=") == 60 and all(ad(n).url in unescape(joined) for n in range(60))


def test_status():
    run = {"started_at": "2026-12-23T16:40:00.000000Z", "finished_at": "2026-12-23T16:42:00.000000Z",
           "outcome": "error", "error": "<boom>"}
    counts = {"new": 9, "passed": 3, "sent": 2}
    html = cards.status_html(run, counts, paused=True, backoff_until=datetime(2026, 12, 23, 21, tzinfo=UTC), now=NOW)
    assert "Paused" in html and "Heute 17:42, error" in html and "&lt;boom&gt;" in html
    assert "23.12. 22:00" in html and "9 new · 3 passed the rules · 2 sent" in html
    idle = cards.status_html(None, counts, paused=False, backoff_until=datetime(2026, 12, 23, 19, tzinfo=UTC), now=NOW)
    assert "none yet" in idle and "Backing off" not in idle
