import pytest

from watcher.config import GlobalRules
from watcher.models import AdSummary, PriceType, Search, SearchState
from watcher.rules import Reject, evaluate

BASE_SEARCH = Search(id=1, name="Kommode", state=SearchState.ACTIVE, link="", source_link="")
FIXED, VB, FREE, UNKNOWN = PriceType.FIXED, PriceType.VB, PriceType.FREE, PriceType.UNKNOWN


def rule(title="Kommode", *, ad=None, glob=None, **search) -> str | None:
    result = evaluate(
        AdSummary(ad_id="1", url="u", title=title, **(ad or {})),
        BASE_SEARCH.with_changes(**search),
        GlobalRules(**(glob or {})),
    )
    return result.rule if result else None


@pytest.mark.parametrize("title, rejected", [
    ("Suche Kommode", True), ("SUCHE: Kommode", True), ("**Suche** Kommode", True), ("Suche", True),
    ("Suchen Sie eine Kommode?", False), ("Suchbild Kommode", False), ("Kommode, suche Käufer", False),
])
def test_wanted_title(title, rejected):
    assert rule(title) == ("wanted_ad" if rejected else None)
    assert rule(title, glob={"skip_wanted_ads": False}) is None


def test_wanted_marker():
    assert rule(ad={"is_wanted": True}) == "wanted_ad"
    assert rule(ad={"is_wanted": True}, glob={"skip_wanted_ads": False}) is None


@pytest.mark.parametrize("kind", [FIXED, VB])
@pytest.mark.parametrize("eur, rejected", [(19, True), (20, False), (100, False), (101, True), (0, True)])
def test_price_limits_are_inclusive(kind, eur, rejected):
    got = rule(ad={"price_type": kind, "price_eur": eur}, min_price_eur=20, max_price_eur=100)
    assert got == ("price" if rejected else None)


def test_price_zero_is_a_number():
    assert rule(ad={"price_type": VB, "price_eur": 0}, allow_vb_without_price=False) is None
    assert rule(ad={"price_type": FIXED, "price_eur": 1}, max_price_eur=0) == "price"


def test_no_limits_passes_any_price():
    assert rule(ad={"price_type": FIXED, "price_eur": 99999}) is None


@pytest.mark.parametrize("ad, toggle", [
    ({"price_type": VB}, "allow_vb_without_price"),
    ({"price_type": FREE}, "allow_free"),
    ({"price_type": FREE, "price_eur": 0}, "allow_free"),
])
def test_vb_without_number_and_free(ad, toggle):
    limits = {"min_price_eur": 20, "max_price_eur": 100}
    assert rule(ad=ad, **limits) is None
    assert rule(ad=ad, **limits, **{toggle: False}) == "price"


def test_unknown_price_passes():
    assert rule(ad={"price_type": UNKNOWN}, min_price_eur=20, max_price_eur=100,
                allow_free=False, allow_vb_without_price=False) is None


def test_block_words_title_only_unless_opted_in():
    ad = {"snippet": "inkl. Leuchtmittel"}
    assert rule("IKEA Stehlampe", ad=ad, block_words=("leuchtmittel",)) is None
    assert rule("IKEA Stehlampe", ad=ad, block_words=("leuchtmittel",), block_in_snippet=True) == "block_words"
    assert rule("Leuchtmittel E27", block_words=("leuchtmittel",)) == "block_words"


def test_global_block_words():
    glob = {"block_title_words": ["defekt"]}
    assert rule("Lampe DEFEKT", glob=glob) == "block_words"
    assert rule("Lampe", ad={"snippet": "defekt"}, glob=glob) is None


@pytest.mark.parametrize("word, title, hit", [
    ("tür", "Tuer weiß", True), ("tuer", "TÜR", True), ("weiß", "Kommode WEISS", True),
    ("weiss", "Kommode weiß", True), ("öl", "O\u0308l Lampe", True), ("tür", "Tur", False),
    ("schrank", "Kleiderschrank", False), ("schrank", "Schrankwand", False),
    ("schrank", "Ikea-Schrank, alt", True), ("schrank", "ikea_schrank", True),
    ("ikea malm", "IKEA  Malm Kommode", True), ("ikea malm", "Ikea Hemnes Malm", False),
    ("c++", "Buch C++ lernen", True), ("c++", "Buch C lernen", False),
    ("a.b", "axb", False), ("(neu", "Lampe (neu)", True), ("", "Lampe", False), ("  ", "Lampe  x", False),
])
def test_word_matching(word, title, hit):
    assert rule(title, block_words=(word,)) == ("block_words" if hit else None)


def test_required_words():
    words = ("kommode", "sideboard")
    assert rule("Sideboard Eiche", required_words=words) is None
    assert rule("Möbel", ad={"snippet": "schöne Kommode"}, required_words=words) is None
    assert rule("Wickelkommode", required_words=words) == "required_words"


def test_first_reject_wins_in_order():
    ad = {"price_type": FIXED, "price_eur": 500}
    search = {"max_price_eur": 100, "block_words": ("defekt",), "required_words": ("lampe",)}
    assert rule("Suche defekt", ad=ad, **search) == "wanted_ad"
    assert rule("defekt", ad=ad, **search) == "price"
    assert rule("defekt", **search) == "block_words"
    assert rule("Tisch", **search) == "required_words"
    assert rule("Lampe", **search) is None


def test_detail_explains_the_reject():
    ad = AdSummary(ad_id="1", url="u", title="Kommode", price_eur=120, price_type=VB)
    assert evaluate(ad, BASE_SEARCH.with_changes(max_price_eur=100), GlobalRules()) == Reject(
        "price", "120 € is above the maximum of 100 €")
