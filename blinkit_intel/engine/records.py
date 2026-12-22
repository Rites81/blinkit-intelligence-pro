"""Turn raw captured products into validated, matched database rows (pure functions)."""
from __future__ import annotations

from typing import Optional

from ..core.matching import RelevanceMatcher, product_key
from ..core.models import LocationInfo, RawProduct
from ..core.validation import calc_discount, validate_product_fields


def build_rows(raw: list[RawProduct], *, session_id: int, task_id: int, project_id: int, pin: str, keyword: str,
               loc: Optional[LocationInfo], matcher: RelevanceMatcher, decisions: dict[tuple[str, str], str],
               observed_at: str, fallback_eta: str = "") -> tuple[list[dict], list[str]]:
    """Returns (rows, rejected-record messages). Invalid records are not saved."""
    rows: list[dict] = []
    issues: list[str] = []
    seen: set[str] = set()
    kw = keyword.lower().strip()
    for p in raw:
        problems = validate_product_fields(p.name, p.mrp, p.selling_price)
        if problems:
            issues.append(f"skipped '{p.name[:50]}': " + "; ".join(i.message for i in problems))
            continue
        key = product_key(p.name, p.quantity, p.product_id)
        if key in seen:
            continue
        seen.add(key)
        m = matcher.score(keyword, p.name, p.brand)
        is_match = m.is_match
        d = decisions.get((kw, key))
        if d == "approved":
            is_match = True
        elif d == "rejected":
            is_match = False
        rows.append(dict(
            session_id=session_id, task_id=task_id, project_id=project_id, pin=pin, keyword=keyword,
            product_key=key, name=p.name.strip(), brand=p.brand, category=p.category or m.category,
            quantity=p.quantity, mrp=p.mrp, selling_price=p.selling_price,
            discount_pct=calc_discount(p.mrp, p.selling_price), in_stock=1 if p.in_stock else 0,
            delivery_eta=p.delivery_eta or fallback_eta, product_id=p.product_id, url=p.url,
            image_url=p.image_url, sponsored=1 if p.sponsored else 0, relevance=m.score,
            is_match=1 if is_match else 0, city=(loc.city if loc else ""), area=(loc.area if loc else ""),
            observed_at=observed_at))
    return rows, issues
