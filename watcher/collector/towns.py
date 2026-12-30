"""Towns in Nordrhein-Westfalen and their numbers on the site."""
from __future__ import annotations

import json
from functools import cache
from importlib.resources import files

from .links import fold

Place = tuple[int, str]  # number, name
MAX_MATCHES = 8


@cache
def _towns() -> list[Place]:
    data = json.loads(files("watcher.collector").joinpath("towns_nrw.json").read_text(encoding="utf-8"))
    return [(number, name) for name, number in data if number and name.strip()]  # the list has a blank first entry


def _spellings(name: str) -> set[str]:
    """"köln" -> "koeln" and "koln", because people type either."""
    name = fold(name)
    return {name.translate(str.maketrans({"ä": a, "ö": o, "ü": u})) for a, o, u in (("ae", "oe", "ue"), "aou")}


def find_towns(text: str) -> list[Place]:
    """Towns starting with the text. Raises ValueError with a hint for none or too many."""
    typed = _spellings(text)
    if "" in typed:
        raise ValueError("Type the name of a town.")
    exact, longer = [], []
    for place in _towns():
        names = _spellings(place[1])
        if names & typed:
            exact.append(place)
        elif any(name.startswith(t) for name in names for t in typed):
            longer.append(place)
    found = exact + longer
    if len(found) > MAX_MATCHES:
        if not exact:
            raise ValueError("Many towns start like that. Type more of the name.")
        found = exact  # a full name must stay reachable
    if not found:
        raise ValueError("I don't know that town. Only towns in Nordrhein-Westfalen work here; "
                         "for other places, use a link.")
    return found


def same_town(text: str, name: str) -> bool:
    return bool(_spellings(text) & _spellings(name))


def town_name(number: int) -> str | None:
    return next((name for n, name in _towns() if n == number), None)
