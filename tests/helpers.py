"""Fakes shared by the pipeline tests. Nothing here touches the network."""
from __future__ import annotations

from datetime import timedelta

from watcher.config import Settings
from watcher.models import AdSummary, FetchResult, NewSearch, ParsedPage, PriceType
from watcher.notify.base import SendError
from watcher.storage import repo

def ad_html(title: str, text: str = "Schöne Kommode", details: dict[str, str] | None = None,
            position: tuple[float, float] | None = (50.94, 6.96)) -> str:
    """An ad's own page, reduced to what the parser reads, in the site's markup."""
    geo = "".join(f'<meta property="og:{k}" content="{v}">' for k, v in zip(("latitude", "longitude"), position or ()))
    rows = "".join(f'<li class="addetailslist--detail">\n {k}\n <span class="addetailslist--detail--value">\n {v}</span></li>'
                   for k, v in (details or {}).items())
    return (f'<head>{geo}</head><div id="viewad-main"><h1 id="viewad-title" class="boxedarticle--title">\n {title}</h1>'
            f'<div id="viewad-details"><div class="addetailslist">{rows}</div></div>'
            f'<p id="viewad-description-text" class="text-force-linebreak">{text}</p></div>')


LINK = "https://www.kleinanzeigen.de/s-koeln/sortierung:neuste/{}/k0l945r10"


def ad(n: int, minutes_ago: float = 1, **kw) -> AdSummary:
    base = dict(ad_id=str(n), url=f"https://www.kleinanzeigen.de/s-anzeige/x/{n}-1-1", title=f"Kommode {n}",
                price_eur=50, price_type=PriceType.FIXED, posted_at=repo.now_utc() - timedelta(minutes=minutes_ago))
    return AdSummary(**base | kw)


class FakeSite:
    """Pages per search keyword; `status` overrides everything. Parsing is replaced by a lookup."""

    def __init__(self, monkeypatch):
        self.pages: dict[str, list[list[AdSummary]]] = {}
        self.status = 200
        self.error: Exception | None = None
        self.requests: list[str] = []  # searches only
        self.ad_requests: list[str] = []
        self.ad_pages: dict[str, str | int | Exception] = {}  # by ad ID: HTML, a status or an error
        self.parse_errors = 0
        self.hook = None
        monkeypatch.setattr("watcher.collector.collect.parse_page", self._parse)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def get(self, url: str) -> FetchResult:
        if "/s-anzeige/" in url:
            ad_id = url.split("/")[-1].split("-")[0]
            self.ad_requests.append(ad_id)
            answer = self.ad_pages.get(ad_id, ad_html(f"Kommode {ad_id}"))
            if isinstance(answer, Exception):
                raise answer
            return FetchResult(answer, "", url) if isinstance(answer, int) else FetchResult(200, answer, url)
        self.requests.append(url)
        if self.hook:
            await self.hook(url)
        if self.error:
            raise self.error
        return FetchResult(self.status, url, url)

    def _parse(self, url: str, now) -> ParsedPage:
        key = next(k for k in self.pages if f"/{k}/" in url)
        n = int(url.split("seite:")[1].split("/")[0]) if "seite:" in url else 1
        pages = self.pages[key]
        cards = pages[n - 1] if n <= len(pages) else []
        total = 25 * (len(pages) - 1) + len(pages[-1]) if pages else 0
        return ParsedPage(cards, self.parse_errors, total, [], is_empty=not cards)


class FakeNotifier:
    def __init__(self):
        self.cards: list[str] = []
        self.ads: list[AdSummary] = []
        self.texts: list[str] = []
        self.refreshed = 0
        self.fail: SendError | None = None
        self.attempts = 0

    async def _send(self, box, item) -> int:
        self.attempts += 1
        if self.fail:
            raise self.fail
        box.append(item)
        return self.attempts

    async def send_card(self, search_id, ad):
        message_id = await self._send(self.cards, ad.ad_id)
        self.ads.append(ad)
        return message_id

    async def send_text(self, search_id, text, *, silent=False):
        self.silent = silent
        return await self._send(self.texts, text)

    async def refresh(self):
        self.refreshed += 1


async def add(db, key: str = "kommode", **kw):
    return await repo.add_search(db, NewSearch(**dict(name=key.title(), link=LINK.format(key), source_link="x",
                                                      initial_lookback=10) | kw))


async def statuses(db, search_id: int = 1) -> dict[str, str]:
    return {r["ad_id"]: r["status"] for r in await db.all("SELECT * FROM ad_matches WHERE search_id=?", (search_id,))}


SETTINGS = Settings()
