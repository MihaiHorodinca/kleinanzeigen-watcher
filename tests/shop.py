"""A small imitation of the site: answers search links with results pages in its format."""
from __future__ import annotations

import json
from dataclasses import replace
from html import escape

import httpx

from watcher.collector.links import COLOUR, CONDITION, MATERIAL, build_link, read_link

B = "https://www.kleinanzeigen.de"
CATEGORIES = {80: "Haus & Garten", 88: "Wohnzimmer", 17: "Familie, Kind & Baby"}


def pack(value):
    """The way the site embeds its data."""
    if isinstance(value, list):
        return [1, [pack(v) for v in value]]
    if isinstance(value, dict):
        return [0, {k: pack(v) for k, v in value.items()}]
    return [0] if value is None else [0, value]


def island(**props) -> str:
    return f'<astro-island props="{escape(json.dumps({k: pack(v) for k, v in props.items()}), quote=True)}"></astro-island>'


class FakeShop:
    """Answers search links with a results page in the site's format."""

    def __init__(self):
        self.asked: list[str] = []
        self.offers = {
            MATERIAL: [("oak", "Eiche", 49), ("wood", "Holz", 677)] + [(f"m{n}", f"Stoff {n}", 1) for n in range(8)],
            COLOUR: [("weiß", "Weiß", 443)],
            CONDITION: [("new", "Neu", 62), ("ok", "Gut", 490)],
        }
        self.missing: dict[int, set[str]] = {}  # category -> values it does not have
        self.ignore: set[str] = set()  # attributes the site silently drops
        self.empty = False
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if self.status != 200:
            return httpx.Response(self.status)
        q = read_link(str(request.url))
        picks = {k: v for k, v in q.picks.items() if k not in self.ignore}
        base = build_link(replace(q, picks={}, attributes=()))
        menus = [] if self.empty else [
            {"localizedName": "?", "menuItems": [{"localizedName": "Alle", "url": base, "count": 5}] if name in picks else
             [{"key": k, "localizedName": n, "count": c, "url": f"{base}+{name}:{k}"} for k, n, c in values
              if k not in self.missing.get(q.category, ())]}
            for name, values in self.offers.items()]
        category_menu = {"menuItems": [], "hiddenMenuItems": []} if self.empty else {
            "menuItems": [{"url": "/s-x/kommode/k0c80l945r10", "count": 1667, "menuItems": [
                {"url": "/s-x/kommode/k0c88l945r10", "count": 1137}]}], "hiddenMenuItems": [{"categoryId": 17, "count": 676}]}
        tree = [{"id": 0, "categoryName": "Alle", "children": []}, {"id": 80, "categoryName": CATEGORIES[80], "children": [
            {"id": 88, "categoryName": CATEGORIES[88], "children": []}]}, {"id": 17, "categoryName": CATEGORIES[17], "children": []}]
        hidden = {"keywords": q.words.replace("-", " "), "categoryId": q.category or "", "locationId": q.place or "",
                  "radius": q.radius or "0", "posterType": "PRIVATE" if "anbieter:privat" in q.filters else "",
                  "buyNowEnabled": "false"}
        body = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in hidden.items())
        body += island(categories=tree, globalFilters={k: ",".join(v) for k, v in picks.items()})
        body += island(browseMenus={"categoryMenu": category_menu, "attributeMenus": menus})
        if self.empty:
            body += '<div id="saved-search-empty-result"></div>'
        else:
            cards = "".join(
                f'<article data-adid="{n}" data-href="/s-anzeige/x/{n}-1-1"><h3><a>Titel &lt;{n}&gt;</a></h3>'
                '<svg data-title="calendarOutline"></svg><span>Heute, 10:00</span></article>' for n in range(1, 5))
            body += f'<h1 id="srp-breadcrumb-summary">1 - 25 von {2431 - 100 * len(picks)} Ergebnissen</h1>'
            body += f'<div id="srchrslt-adtable">{cards}</div>'
        return httpx.Response(200, html=f'<head><link rel="canonical" href="{request.url}"></head>{body}')
