"""Alternative data source: import a HAR file saved from the user's own browser session.

Why: during development (21 Dec 2026) Blinkit answered automated headless browser sessions with
HTTP 403. The app does not try to bypass that. Instead, a user can browse blinkit.com normally,
set their delivery location, search for products, then save the network log
(DevTools > Network > "Save all as HAR with content"). This importer reads the
/v1/layout/search responses in that file with the same parser the live engine uses.

Imported data is genuine (it is what Blinkit served the user) and is labelled
"HAR import" in sessions, so it is never confused with automated extraction.
Limitations: delivery ETA per product is not part of the JSON and is left blank; the PIN code
is the one the user states they had selected (the HAR does not reliably contain it).
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..core.classification import classify
from ..core.matching import RelevanceMatcher
from ..core.models import RawProduct, Serviceability
from ..core.validation import validate_pin
from ..db.database import Database, now_iso
from ..engine.records import build_rows
from ..location.resolver import LocationResolver
from . import parser

MAX_HAR_BYTES = 300 * 1024 * 1024


def extract_searches(har: dict) -> dict[str, list[RawProduct]]:
    """keyword -> products, from every /v1/layout/search response with content."""
    out: dict[str, list[RawProduct]] = {}
    for e in (har.get("log") or {}).get("entries") or []:
        url = (e.get("request") or {}).get("url", "")
        if "/v1/layout/search" not in url:
            continue
        qs = parse_qs(urlparse(url).query)
        kw = (qs.get("q") or qs.get("actual_query") or [""])[0].strip()
        if not kw:
            continue
        content = (e.get("response") or {}).get("content") or {}
        text = content.get("text")
        if not text:
            continue
        if content.get("encoding") == "base64":
            try:
                text = base64.b64decode(text).decode("utf-8", "replace")
            except Exception:
                continue
        try:
            payload = json.loads(text)
        except ValueError:
            continue
        out.setdefault(kw, []).extend(parser.parse_search_json(payload))
    return {k: parser.merge_products(v, []) for k, v in out.items()}


def import_har(db: Database, path: str | Path, project_id: int, pin: str, resolver: LocationResolver,
               threshold: float = 55.0) -> tuple[int, dict[str, int]]:
    """Create a session from a HAR file. Returns (session_id, {keyword: products})."""
    ok, why = validate_pin(pin)
    if not ok:
        raise ValueError(f"Invalid PIN code: {why}")
    p = Path(path)
    if p.stat().st_size > MAX_HAR_BYTES:
        raise ValueError("HAR file is larger than 300 MB")
    try:
        har = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except ValueError as e:
        raise ValueError("Not a valid HAR (JSON) file") from e
    searches = extract_searches(har)
    if not searches:
        raise ValueError("No Blinkit search responses with content were found in this HAR file. "
                         "Make sure you saved it 'with content' after searching on blinkit.com.")
    keywords = list(searches)
    sid = db.create_session(project_id, keywords, [pin], trigger="har_import")
    loc = resolver.resolve(pin)
    proj = db.project(project_id)
    negatives = json.loads(proj["negatives_json"] or "{}") if proj else {}
    matcher = RelevanceMatcher(threshold, negatives)
    decisions = db.decisions(project_id)
    db.log_serviceability(sid, pin, Serviceability.SERVICEABLE.value, "products listed in user-supplied HAR file")
    counts = {}
    for t in db.tasks(sid):
        kw = t["keyword"]
        rows, _ = build_rows(searches[kw], session_id=sid, task_id=t["id"], project_id=project_id, pin=pin,
                             keyword=kw, loc=loc, matcher=matcher, decisions=decisions, observed_at=now_iso())
        matched = [r for r in rows if r["is_match"]]
        avail, _ = classify(Serviceability.SERVICEABLE, [bool(r["in_stock"]) for r in matched])
        db.finish_task(t["id"], "done", serviceability=Serviceability.SERVICEABLE.value, availability=avail.value,
                       products_found=len(rows), matched=len(matched), product_rows=rows)
        counts[kw] = len(rows)
    db.log(sid, "INFO", f"Imported HAR '{p.name}' for PIN {pin}: " + ", ".join(f"{k}: {v}" for k, v in counts.items()))
    db.set_session_status(sid, "completed", finished=True)
    return sid, counts
