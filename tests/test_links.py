
import pytest

from watcher.collector.links import (
    LinkError,
    extract_url,
    is_allowed_url,
    page_url,
    parse_link,
    with_radius,
)

B = "https://www.kleinanzeigen.de"


@pytest.mark.parametrize("path, expected", [
    ("/s-lampen-licht/koeln/stehlampe/k0c82l945r10",
     "/s-lampen-licht/koeln/sortierung:neuste/stehlampe/k0c82l945r10"),
    ("/s-lampen-licht/koeln/c82l945r10+lampen_licht.versand_s:nein",
     "/s-lampen-licht/koeln/sortierung:neuste/c82l945r10+lampen_licht.versand_s:nein"),
    ("/s-lampen-licht/c82", "/s-lampen-licht/sortierung:neuste/c82"),
    ("/s-koeln/l945r10", "/s-koeln/sortierung:neuste/l945r10"),
    ("/s-kommode/k0", "/s-sortierung:neuste/kommode/k0"),
    ("/s-preis:20:100/kommode/k0", "/s-sortierung:neuste/kommode/k0"),
    ("/s-anbieter:privat/anzeige:angebote/kommode/k0",
     "/s-sortierung:neuste/anbieter:privat/anzeige:angebote/kommode/k0"),
    ("/s-koeln/kommode/sortierung:preis/anbieter:privat/seite:3/k0l945",
     "/s-koeln/kommode/sortierung:neuste/anbieter:privat/k0l945"),
    ("/s-koeln/sortierung:neuste/sortierung:preis/kommode/k0l945/?a=b#c",
     "/s-koeln/sortierung:neuste/kommode/k0l945"),
    ("/s-koeln/kommode-weiß/k0l945", "/s-koeln/sortierung:neuste/kommode-wei%C3%9F/k0l945"),
])
def test_normalises_and_adds_newest_first(path, expected):
    link = parse_link(B + path).link
    assert link == B + expected
    assert parse_link(link).link == link


@pytest.mark.parametrize("segment, low, high", [
    ("preis:20:100", 20, 100), ("preis::100", None, 100), ("preis:20:", 20, None),
    ("preis::", None, None), ("preis:0:50", 0, 50),
])
def test_price_moves_out_of_link(segment, low, high):
    r = parse_link(f"{B}/s-koeln/anbieter:privat/{segment}/kommode/k0l945r10")
    assert (r.min_price, r.max_price) == (low, high)
    assert r.link == f"{B}/s-koeln/sortierung:neuste/anbieter:privat/kommode/k0l945r10"


def test_unreadable_price_is_rejected():
    with pytest.raises(LinkError, match="price"):
        parse_link(f"{B}/s-koeln/preis:abc/kommode/k0l945")


@pytest.mark.parametrize("path, radius, has_location", [
    ("/s-koeln/kommode/k0l945r10+global.material:wood", 10, True),
    ("/s-koeln/kommode/k0l945", None, True),
    ("/s-kommode/k0", None, False),
])
def test_location_and_radius(path, radius, has_location):
    r = parse_link(B + path)
    assert (r.radius_km, r.has_location) == (radius, has_location)


@pytest.mark.parametrize("host", ["http://www.kleinanzeigen.de", "https://m.kleinanzeigen.de",
                                  "kleinanzeigen.de", "https://WWW.Kleinanzeigen.DE:443"])
def test_host_is_normalised(host):
    assert parse_link(f"{host}/s-lampen-licht/c82").link == f"{B}/s-lampen-licht/sortierung:neuste/c82"


@pytest.mark.parametrize("url, hint", [
    (f"{B}/m-suche-verwenden.html?id=1", "Saved searches"),
    (f"{B}/m-meine-suchen.html", "Saved searches"),
    (f"{B}/s-anzeige/kommode/3123456789-88-945", "single ad"),
    (f"{B}/", "not a search"),
    (f"{B}/s-katalog-orte.html?locationId=945", "not a search"),
    (f"{B}/s-kommode", "not a search"),
    (f"{B}/s-koeln/r10", "not a search"),
    ("https://example.com/s-kommode/k0", "not a kleinanzeigen.de link"),
    ("", "not a kleinanzeigen.de link"),
])
def test_rejected_links(url, hint):
    with pytest.raises(LinkError, match=hint):
        parse_link(url)


@pytest.mark.parametrize("url", [
    "https://www.kleinanzeigen.de/x", "http://kleinanzeigen.de", "https://m.kleinanzeigen.de:443/",
])
def test_allowed_urls(url):
    assert is_allowed_url(url)


@pytest.mark.parametrize("url", [
    "https://kleinanzeigen.de.evil.com/", "https://evilkleinanzeigen.de/",
    "https://evil.com/kleinanzeigen.de", "https://evil.com?.kleinanzeigen.de",
    "https://user@kleinanzeigen.de/", "https://kleinanzeigen.de@evil.com/",
    "https://evil.com\\.kleinanzeigen.de/", "https://kleinanzeigen.de:8443/",
    "https://kleinanzeigen.de:80/", "https://kleinanzeigen.de:x/", "https://[::1/",
    "https://evil.com\t.kleinanzeigen.de/", "ftp://kleinanzeigen.de/", "//kleinanzeigen.de/", "",
])
def test_disallowed_urls(url):
    assert not is_allowed_url(url)


@pytest.mark.parametrize("text, url", [
    (f"Schau mal: {B}/s-kommode/k0. Gruß", f"{B}/s-kommode/k0"),
    (f"({B}/s-kommode/k0)!", f"{B}/s-kommode/k0"),
    (f"Kommode in Köln\n{B}/s-koeln/c82l945r10+a.b_s:nein\nvia Chrome",
     f"{B}/s-koeln/c82l945r10+a.b_s:nein"),
    ("auf www.kleinanzeigen.de/s-kommode/k0, ok", f"{B}/s-kommode/k0"),
    ("siehe kleinanzeigen.de.", "https://kleinanzeigen.de"),
    ("https://example.com/a", "https://example.com/a"),
    ("mail an info@kleinanzeigen.de", None),
    ("kleinanzeigen.de.evil.com/s-kommode/k0", None),
    ("evilkleinanzeigen.de/s-kommode/k0", None),
    ("nur Text", None),
])
def test_extract_url(text, url):
    assert extract_url(text) == url


def test_page_url():
    link = f"{B}/s-koeln/sortierung:neuste/anbieter:privat/kommode/k0l945r10"
    assert page_url(link, 1) == link
    page2 = page_url(link, 2)
    assert page2 == f"{B}/s-koeln/sortierung:neuste/anbieter:privat/seite:2/kommode/k0l945r10"
    assert page_url(page2, 3) == page2.replace("seite:2", "seite:3")
    assert parse_link(page2).link == link


def test_with_radius():
    link = f"{B}/s-koeln/sortierung:neuste/kommode/k0c88l945r10+global.material:wood"
    assert with_radius(link, 30) == link.replace("r10", "r30")
    bare = with_radius(link, None)
    assert bare == link.replace("r10", "")
    assert with_radius(bare, 10) == link
    with pytest.raises(LinkError, match="no location"):
        with_radius(f"{B}/s-sortierung:neuste/kommode/k0", 10)


def test_search_terms():
    from watcher.collector.links import search_terms
    assert search_terms("https://www.kleinanzeigen.de/s-koeln/sortierung:neuste/kleine-kommode/k0l945r10") == "kleine kommode"
    assert search_terms("https://www.kleinanzeigen.de/s-lampen-licht/koeln/c82l945r10") is None
