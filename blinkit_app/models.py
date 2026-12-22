"""Shared types: the 13-column record, statuses, and input parsing."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

COLUMNS = [
    "Platform Name", "PIN Code", "City Name", "Area Name", "Search Keyword",
    "Product Full Name", "Quantity / Unit", "MRP", "Discounted Price",
    "Discount Percentage", "Delivery Time", "In-Stock Status", "Timestamp",
]

IN_STOCK = "In Stock"
OUT_OF_STOCK = "Out of Stock"
UNAVAILABLE = "Product Unavailable"
UNSERVICEABLE = "Unserviceable"
STATUSES = [IN_STOCK, OUT_OF_STOCK, UNAVAILABLE, UNSERVICEABLE]

PIN_RE = re.compile(r"[1-9]\d{5}")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Record:
    pin: str
    city: str
    area: str
    keyword: str
    name: str
    unit: str = ""
    mrp: float | None = None
    price: float | None = None
    discount: float | None = None  # fraction, 0.25 == 25 %
    delivery: str = "N/A"
    status: str = IN_STOCK
    timestamp: str = field(default_factory=now_iso)

    def row(self) -> list:
        return ["Blinkit", int(self.pin), self.city, self.area, self.keyword, self.name,
                self.unit or "N/A", self.mrp, self.price, self.discount,
                self.delivery, self.status, self.timestamp]


def discount_fraction(mrp: float | None, price: float | None) -> float | None:
    if not mrp or price is None:
        return None
    return round(max(0.0, (mrp - price) / mrp), 4)


def parse_keywords(text: str) -> list[str]:
    seen, out = set(), []
    for part in re.split(r"[,\n;]+", text):
        kw = " ".join(part.split())
        if kw and kw.casefold() not in seen:
            seen.add(kw.casefold())
            out.append(kw)
    return out


def parse_pins(text: str) -> tuple[list[str], list[str]]:
    """Return (valid unique PINs, invalid tokens)."""
    valid, invalid = [], []
    for tok in re.split(r"[\s,;]+", text):
        if not tok:
            continue
        bucket = valid if PIN_RE.fullmatch(tok) and tok.isascii() else invalid
        if tok not in bucket:
            bucket.append(tok)
    return valid, invalid
