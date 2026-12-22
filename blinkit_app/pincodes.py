"""Offline PIN directory (India Post, all ~19,500 PINs)."""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "pins.json.gz"
MAJOR = ["New Delhi", "Mumbai", "Bengaluru", "Hyderabad", "Chennai", "Kolkata", "Pune", "Gurugram", "Noida",
         "Ghaziabad", "Faridabad", "Ahmedabad", "Jaipur", "Lucknow", "Chandigarh", "Mohali", "Panchkula",
         "Ludhiana", "Kanpur", "Indore", "Bhopal", "Nagpur", "Surat", "Vadodara", "Thane", "Kochi"]


@dataclass(frozen=True)
class PinInfo:
    pin: str
    city: str
    state: str
    areas: tuple[str, ...]
    points: tuple[tuple[float, float], ...]
    district: str = ""

    @property
    def area(self) -> str:
        return next((a for a in self.areas if a.casefold() != self.city.casefold()),
                    self.areas[0] if self.areas else "")


@lru_cache(maxsize=1)
def _load() -> dict:
    with gzip.open(DATA, "rt", encoding="utf8") as f:
        return json.load(f)


def lookup(pin: str) -> PinInfo | None:
    r = _load().get(pin)
    if not r:
        return None
    return PinInfo(pin, r[0] or r[1], r[1], tuple(r[2]), tuple(map(tuple, r[3])), r[4])


def search(text: str, limit: int = 500) -> list[str]:
    """PINs whose number, area, city, district or state contains the text."""
    out = []
    for pin, r in _load().items():
        if pin.startswith(text) or any(text in v.casefold() for v in (r[0], r[1], r[4], *r[2])):
            out.append(pin)
            if len(out) >= limit:
                break
    return out


@lru_cache(maxsize=1)
def cities() -> dict[str, list[str]]:
    """'City, State' -> PINs, major Blinkit cities first."""
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for pin, r in _load().items():
        if r[0]:
            groups[(r[0], r[1])].append(pin)
    rank = {c: i for i, c in enumerate(MAJOR)}
    # Same-named districts exist in several states; only the largest one is "major".
    biggest = {}
    for (c, s), pins in groups.items():
        if c in rank and len(pins) > len(groups.get(biggest.get(c), ())):
            biggest[c] = (c, s)
    keys = sorted(groups, key=lambda k: (rank[k[0]] if biggest.get(k[0]) == k else 999, k))
    return {f"{c}, {s}": groups[(c, s)] for c, s in keys}
