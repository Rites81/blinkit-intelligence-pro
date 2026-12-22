"""Input parsing, PIN validation, price/discount maths and record validation."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

PIN_RE = re.compile(r"^[1-9][0-9]{5}$")
# First digit of an Indian PIN is the postal zone 1-8 (9 = Army Postal Service).
VALID_ZONES = set("12345678")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_ROWS = 50_000


@dataclass
class ParseResult:
    valid: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    invalid: list[tuple[str, str]] = field(default_factory=list)  # (value, reason)


def split_entries(text: str) -> list[str]:
    """Split comma/semicolon/newline/tab separated input into trimmed entries."""
    parts = re.split(r"[,\n;\t\r]+", text or "")
    return [p.strip() for p in parts if p.strip()]


def validate_pin(pin: str) -> tuple[bool, str]:
    p = (pin or "").strip()
    if not p.isdigit():
        return False, "PIN must contain digits only"
    if len(p) != 6:
        return False, "PIN must be exactly 6 digits"
    if not PIN_RE.match(p):
        return False, "PIN cannot start with 0"
    if p[0] not in VALID_ZONES:
        return False, "PIN zone 9 is the Army Postal Service, not a delivery area"
    return True, ""


def parse_pins(entries: Iterable[str]) -> ParseResult:
    res = ParseResult()
    seen: set[str] = set()
    for raw in entries:
        p = str(raw).strip()
        if p.endswith(".0"):  # Excel numeric cells
            p = p[:-2]
        ok, why = validate_pin(p)
        if not ok:
            res.invalid.append((p, why))
        elif p in seen:
            res.duplicates.append(p)
        else:
            seen.add(p)
            res.valid.append(p)
    return res


def normalize_keyword(k: str) -> str:
    return re.sub(r"\s+", " ", (k or "").strip()).lower()


def parse_keywords(entries: Iterable[str]) -> ParseResult:
    res = ParseResult()
    seen: set[str] = set()
    for raw in entries:
        k = re.sub(r"\s+", " ", str(raw).strip())
        if not k:
            continue
        if len(k) > 120:
            res.invalid.append((k[:40] + "...", "Keyword longer than 120 characters"))
            continue
        if not re.search(r"[A-Za-z0-9]", k):
            res.invalid.append((k, "Keyword has no letters or digits"))
            continue
        n = normalize_keyword(k)
        if n in seen:
            res.duplicates.append(k)
        else:
            seen.add(n)
            res.valid.append(k)
    return res


def read_tabular_file(path: str | Path, column_hint: str = "") -> list[str]:
    """Read values from a CSV or XLSX upload.

    Uses the column whose header contains `column_hint` (case-insensitive), else the
    first column. Validates size and row limits; never evaluates formulas.
    """
    p = Path(path)
    if not p.exists():
        raise ValueError(f"File not found: {p}")
    if p.stat().st_size > MAX_UPLOAD_BYTES:
        raise ValueError("File is larger than 10 MB")
    ext = p.suffix.lower()
    rows: list[list[str]] = []
    if ext in (".csv", ".txt"):
        raw = p.read_bytes()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        rows = [r for r in csv.reader(io.StringIO(text))]
    elif ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(p, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        for i, r in enumerate(ws.iter_rows(values_only=True)):
            if i > MAX_UPLOAD_ROWS:
                break
            rows.append(["" if v is None else str(v) for v in r])
        wb.close()
    else:
        raise ValueError("Only .csv, .txt and .xlsx files are supported")
    rows = [r for r in rows if any(c.strip() for c in r)][:MAX_UPLOAD_ROWS + 1]
    if not rows:
        return []
    col = 0
    header = [c.strip().lower() for c in rows[0]]
    has_header = False
    if column_hint:
        for i, h in enumerate(header):
            if column_hint.lower() in h:
                col, has_header = i, True
                break
    if not has_header and header and not any(ch.isdigit() for ch in header[0]) and column_hint.lower() == "pin":
        has_header = True
    if not has_header and column_hint.lower() == "keyword" and header and header[0] in ("keyword", "keywords", "search keyword", "product"):
        has_header = True
    data = rows[1:] if has_header else rows
    out = []
    for r in data:
        if col < len(r):
            v = r[col].strip()
            # Guard against CSV/formula injection payloads
            if v[:1] in ("=", "+", "@") or v.startswith("-="):
                continue
            if v:
                out.append(v)
    return out


# ---------------------------------------------------------------- prices
PRICE_RE = re.compile(r"(?:₹|rs\.?|inr)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.I)


def parse_price(value) -> Optional[float]:
    """Parse '₹1,299', 'Rs. 45.50', 45, '45' -> float. Returns None if unparseable or <= 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
    else:
        m = PRICE_RE.search(str(value))
        if not m:
            return None
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            return None
    if v <= 0 or v > 10_000_000:
        return None
    return round(v, 2)


def calc_discount(mrp: Optional[float], price: Optional[float]) -> Optional[float]:
    """Discount % = ((MRP - Price) / MRP) * 100. None when it cannot be computed safely."""
    if mrp is None or price is None:
        return None
    try:
        mrp = float(mrp)
        price = float(price)
    except (TypeError, ValueError):
        return None
    if mrp <= 0 or price <= 0:
        return None
    if price > mrp:
        return 0.0  # selling above MRP is a data anomaly; report no discount
    return round((mrp - price) / mrp * 100, 2)


QTY_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*(?:x\s*\d+(?:\.\d+)?\s*)?(?:kg|g|gm|gms|mg|ml|l|ltr|litre|liters?|pcs?|pieces?|units?|pack|n|tabs?|tablets?|capsules?|sachets?|rolls?|sheets?|pairs?|m|cm)\b)",
    re.I,
)


def extract_quantity(text: str) -> str:
    m = QTY_RE.search(text or "")
    return m.group(1).strip() if m else ""


def normalize_quantity(q: str) -> str:
    """Canonical pack size for variant matching: '1 Kg' -> '1000g', '500 ML' -> '500ml'."""
    s = (q or "").lower().replace(" ", "")
    m = re.match(r"^(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?([a-z]+)", s)
    if not m:
        return s
    a = float(m.group(1))
    b = float(m.group(2)) if m.group(2) else None
    unit = m.group(3)
    conv = {"kg": ("g", 1000), "g": ("g", 1), "gm": ("g", 1), "gms": ("g", 1), "mg": ("g", 0.001),
            "l": ("ml", 1000), "ltr": ("ml", 1000), "litre": ("ml", 1000), "liter": ("ml", 1000),
            "liters": ("ml", 1000), "ml": ("ml", 1)}
    if unit in conv:
        u, f = conv[unit]
        total = (a * b if b else a) * f
        return f"{total:g}{u}"
    unit = {"pc": "pc", "pcs": "pc", "piece": "pc", "pieces": "pc", "unit": "pc", "units": "pc", "n": "pc"}.get(unit, unit)
    return f"{(a * b if b else a):g}{unit}"


@dataclass
class ValidationIssue:
    field: str
    message: str


def validate_product_fields(name: str, mrp: Optional[float], price: Optional[float]) -> list[ValidationIssue]:
    issues = []
    if not name or len(name.strip()) < 2:
        issues.append(ValidationIssue("name", "missing product name"))
    if price is None:
        issues.append(ValidationIssue("selling_price", "missing or invalid selling price"))
    if mrp is not None and price is not None and price > mrp * 1.01:
        issues.append(ValidationIssue("mrp", "selling price above MRP"))
    return issues
