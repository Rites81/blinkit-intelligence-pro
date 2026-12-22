"""Pure parsing of Blinkit web responses (no network / browser code here, fully unit-tested).

Two sources are combined:
 * JSON from the search layout endpoint the web app itself calls (/v1/layout/search).
   Product cards are snippets whose `data` carries name/variant/normal_price/mrp/inventory/
   is_sold_out/product_state/product_id/brand_name and an add-to-cart `cart_item` with numeric
   price and mrp.
 * Rendered product cards in the DOM (div[role=button][id=<product_id>]) whose text holds the
   ETA ("26 MINS"), stock state ("ADD" vs "Out of Stock"/"Coming Soon") and prices. Used for
   delivery estimates and as a fallback if the JSON shape changes.

Structure observed on blinkit.com in December 2026. If Blinkit changes it, parsing degrades to
the DOM fallback and the execution log reports which source was used.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from ..core.models import RawProduct
from ..core.validation import extract_quantity, parse_price

ETA_RE = re.compile(r"^(\d{1,3})\s*(mins?|minutes?|hrs?|hours?)$", re.I)
OOS_RE = re.compile(r"out of stock|sold out|coming soon|currently unavailable|notify me", re.I)
DISCOUNT_RE = re.compile(r"^\d{1,2}%\s*OFF$", re.I)
UNSERVICEABLE_RE = re.compile(
    r"not available at this location|we don.?t deliver|currently unavailable in your area|"
    r"not serviceable|coming soon to your area|outside our delivery area", re.I)
BLOCK_RE = re.compile(r"captcha|are you a robot|verify you are human|access denied|request blocked|unusual traffic", re.I)


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, dict):
        for k in ("text", "title", "value"):
            if k in v:
                return _text(v[k])
    return ""


def slugify(name: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", name.lower())).strip("-")[:80] or "product"


def product_url(product_id: str, name: str) -> str:
    return f"https://blinkit.com/prn/{slugify(name)}/prid/{product_id}" if product_id else ""


def _is_sponsored(obj: Any, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("is_ad", "is_sponsored", "sponsored", "is_ads", "ad_flag") and v in (True, 1, "true", "1"):
                return True
            if kl in ("badge", "tag", "label") and isinstance(v, str) and v.strip().lower() in ("ad", "sponsored"):
                return True
            if isinstance(v, (dict, list)) and _is_sponsored(v, depth + 1):
                return True
    elif isinstance(obj, list):
        return any(_is_sponsored(x, depth + 1) for x in obj[:50])
    return False


def _cart_item(data: dict) -> dict:
    try:
        return data["atc_action"]["add_to_cart"]["cart_item"] or {}
    except (KeyError, TypeError):
        return {}


def _product_from_data(data: dict, snippet: dict) -> Optional[RawProduct]:
    ci = _cart_item(data)
    name = _text(data.get("name")) or _text(data.get("display_name")) or ci.get("display_name") or ci.get("product_name") or ""
    if not name:
        return None
    price = parse_price(ci.get("price")) or parse_price(_text(data.get("normal_price")))
    mrp = parse_price(ci.get("mrp")) or parse_price(_text(data.get("mrp")))
    if price is None and mrp is None:
        return None
    if mrp is None:
        mrp = price  # card shows a single price when there is no markdown
    pid = str(data.get("product_id") or ci.get("product_id") or (data.get("meta") or {}).get("product_id") or "")
    qty = _text(data.get("variant")) or str(ci.get("unit") or "") or extract_quantity(name)

    in_stock: Optional[bool] = True
    if data.get("is_sold_out") is True:
        in_stock = False
    state = str(data.get("product_state") or "").lower()
    if state and state != "available":
        in_stock = False
    inv = data.get("inventory", ci.get("inventory"))
    if isinstance(inv, (int, float)) and inv <= 0:
        in_stock = False

    image = ""
    if isinstance(data.get("image"), dict):
        image = data["image"].get("url", "")
    image = image or ci.get("image_url", "")

    return RawProduct(
        name=name, selling_price=price, mrp=mrp, quantity=qty, in_stock=in_stock,
        brand=_text(data.get("brand_name")) or str(ci.get("brand") or ""),
        product_id=pid, url=product_url(pid, name), image_url=image,
        sponsored=_is_sponsored(snippet.get("tracking")) or _is_sponsored({k: v for k, v in data.items() if k not in ("atc_action", "rfc_action", "stepper_data_v2")}),
        source="api",
    )


def parse_search_json(payload: Any) -> list[RawProduct]:
    """Extract products from one /v1/layout/search response body."""
    out: list[RawProduct] = []
    if not isinstance(payload, dict):
        return out
    resp = payload.get("response", payload)
    snippets = resp.get("snippets") if isinstance(resp, dict) else None
    if not isinstance(snippets, list):
        # unknown shape: walk the tree for product-like dicts
        return list(_walk_for_products(payload))
    for sn in snippets:
        if not isinstance(sn, dict):
            continue
        data = sn.get("data")
        if not isinstance(data, dict):
            continue
        wt = str(sn.get("widget_type", ""))
        if "product" in wt or "normal_price" in data or "atc_action" in data:
            p = _product_from_data(data, sn)
            if p:
                out.append(p)
        else:
            # containers (e.g. listing_container) may nest product snippets
            for inner in _walk_for_products(data):
                out.append(inner)
    return out


def _walk_for_products(obj: Any, depth: int = 0) -> Iterable[RawProduct]:
    if depth > 12:
        return
    if isinstance(obj, dict):
        if ("normal_price" in obj or "atc_action" in obj) and ("name" in obj or "display_name" in obj):
            p = _product_from_data(obj, {})
            if p:
                yield p
                return
        for v in obj.values():
            yield from _walk_for_products(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_for_products(v, depth + 1)


def parse_card_text(product_id: str, text: str) -> Optional[RawProduct]:
    """Parse a rendered product card's innerText, e.g.
    '22% OFF\\n26 MINS\\nTata 1mg ... Monitor\\n1 pc\\n₹1,699\\n₹2,198\\nADD'"""
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
    if not lines:
        return None
    eta = ""
    prices: list[float] = []
    name = ""
    qty = ""
    oos = False
    has_add = False
    sponsored = False
    rest: list[str] = []
    for l in lines:
        if ETA_RE.match(l):
            eta = l.upper()
        elif l.startswith("₹"):
            v = parse_price(l)
            if v is not None:
                prices.append(v)
        elif DISCOUNT_RE.match(l):
            continue
        elif OOS_RE.search(l):
            oos = True
        elif l.upper() == "ADD" or l.upper() == "ADD+" or re.fullmatch(r"\d+\s*options?", l, re.I):
            has_add = True
        elif l.lower() in ("ad", "sponsored"):
            sponsored = True
        else:
            rest.append(l)
    if rest:
        name = rest[0]
        if len(rest) > 1:
            qty = rest[1]
    if not name or not prices:
        return None
    price = prices[0]
    mrp = max(prices) if len(prices) > 1 else price
    return RawProduct(name=name, selling_price=price, mrp=mrp, quantity=qty or extract_quantity(name),
                      in_stock=(has_add and not oos), product_id=str(product_id or ""),
                      url=product_url(str(product_id or ""), name), delivery_eta=eta, sponsored=sponsored,
                      source="dom")


def normalize_eta(eta: str) -> str:
    """'26 MINS' -> '26 mins'."""
    m = ETA_RE.match((eta or "").strip())
    if not m:
        return (eta or "").strip()
    unit = "mins" if m.group(2).lower().startswith("m") else "hrs"
    return f"{int(m.group(1))} {unit}"


def eta_minutes(eta: str) -> Optional[int]:
    m = re.match(r"^\s*(\d{1,3})\s*(mins?|minutes?|hrs?|hours?)", eta or "", re.I)
    if not m:
        return None
    v = int(m.group(1))
    return v * 60 if m.group(2).lower().startswith("h") else v


def header_eta(header_text: str) -> str:
    m = re.search(r"delivery in\s+(\d{1,3})\s*(minutes?|mins?|hours?|hrs?)", header_text or "", re.I)
    return normalize_eta(f"{m.group(1)} {m.group(2)}") if m else ""


def merge_products(api: list[RawProduct], dom: list[RawProduct]) -> list[RawProduct]:
    """Combine JSON and DOM captures: JSON is authoritative for price/stock, DOM supplies ETA and
    any cards the JSON did not contain. De-duplicates by product id (or name+qty)."""
    by_id: dict[str, RawProduct] = {}
    order: list[str] = []

    def key(p: RawProduct) -> str:
        return p.product_id or f"{p.name.lower()}|{p.quantity.lower()}"

    for p in api:
        k = key(p)
        if k not in by_id:
            by_id[k] = p
            order.append(k)
    for d in dom:
        k = key(d)
        if k in by_id:
            a = by_id[k]
            if not a.delivery_eta:
                a.delivery_eta = d.delivery_eta
            if d.in_stock is False and a.in_stock:  # rendered card explicitly says unavailable
                a.in_stock = False
            a.sponsored = a.sponsored or d.sponsored
        else:
            by_id[k] = d
            order.append(k)
    out = [by_id[k] for k in order]
    for p in out:
        p.delivery_eta = normalize_eta(p.delivery_eta)
    return out


def suggestion_matches(pin: str, suggestion_text: str, district: str = "", state: str = "") -> int:
    """Score a location suggestion against the target PIN and its postal district/state.
    Higher is better; <= 0 means the suggestion should not be used."""
    t = (suggestion_text or "").lower()
    score = 0
    if pin in t:
        score += 2
    if state:
        if state.lower() in t:
            score += 3
        else:
            # suggestion mentions a different state? (e.g. '110001 Sector-29, Rohtak, Haryana')
            score -= 4
    if district:
        d = district.lower().replace(" district", "")
        if d in t or any(part in t for part in d.split() if len(part) > 3):
            score += 2
    return score
