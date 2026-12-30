"""How far an ad is from the owner's home. The home itself must never be logged or shown."""
from __future__ import annotations

from math import asin, cos, radians, sin, sqrt

Point = tuple[float, float]  # latitude, longitude
CLOSE_KM, MEDIUM_KM = 3, 7


def km_between(a: Point, b: Point) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def step(home: Point, ad: Point) -> str:
    km = km_between(home, ad)
    return "🟢 close" if km <= CLOSE_KM else "🟡 medium" if km <= MEDIUM_KM else "🔴 far"
