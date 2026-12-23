"""Deterministic filter rules. Pure functions; the first reject wins."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from watcher.config import GlobalRules
from watcher.models import AdSummary, PriceType, Search

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_WANTED = re.compile(r"[\W_]*suche(?![^\W_])")


@dataclass(frozen=True)
class Reject:
    rule: str
    detail: str


def evaluate(ad: AdSummary, search: Search, global_rules: GlobalRules) -> Reject | None:
    return (
        wanted_ad(ad, global_rules)
        or price(ad, search)
        or block_words(ad, search, global_rules)
        or required_words(ad, search)
    )


def wanted_ad(ad: AdSummary, global_rules: GlobalRules) -> Reject | None:
    if not global_rules.skip_wanted_ads:
        return None
    if ad.is_wanted:
        return Reject("wanted_ad", "marked as a wanted ad")
    if _WANTED.match(_fold(ad.title)):
        return Reject("wanted_ad", "title starts with Suche")
    return None


def price(ad: AdSummary, search: Search) -> Reject | None:
    if ad.price_type is PriceType.FREE:
        return None if search.allow_free else Reject("price", "free ads are off")
    if ad.price_type is PriceType.UNKNOWN:
        return None
    if ad.price_eur is None:
        if ad.price_type is PriceType.VB and not search.allow_vb_without_price:
            return Reject("price", "VB without a price is off")
        return None
    if search.min_price_eur is not None and ad.price_eur < search.min_price_eur:
        return Reject("price", f"{ad.price_eur} € is below the minimum of {search.min_price_eur} €")
    if search.max_price_eur is not None and ad.price_eur > search.max_price_eur:
        return Reject("price", f"{ad.price_eur} € is above the maximum of {search.max_price_eur} €")
    return None


def block_words(ad: AdSummary, search: Search, global_rules: GlobalRules) -> Reject | None:
    words = (*global_rules.block_title_words, *search.block_words)
    if word := _first_match(words, ad.title):
        return Reject("block_words", f'"{word}" in the title')
    if search.block_in_snippet and (word := _first_match(words, ad.snippet)):
        return Reject("block_words", f'"{word}" in the description')
    return None


def required_words(ad: AdSummary, search: Search) -> Reject | None:
    words = search.required_words
    if not words or _first_match(words, ad.title) or _first_match(words, ad.snippet):
        return None
    return Reject("required_words", f"none of: {', '.join(words)}")


def _fold(text: str) -> str:
    # NFC first: phones may send "a" plus a combining dot pair. casefold turns ß into ss.
    return unicodedata.normalize("NFC", text).casefold().translate(_UMLAUTS)


def _first_match(words: Iterable[str], text: str) -> str | None:
    folded = _fold(text)
    for word in words:
        phrase = r"\s+".join(map(re.escape, _fold(word).split()))
        # Not \b: it would fail next to symbols, as in "c++".
        if phrase and re.search(rf"(?<![^\W_]){phrase}(?![^\W_])", folded):
            return word
    return None
