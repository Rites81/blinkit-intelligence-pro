"""Blinkit Integration Layer (Playwright).

Drives the public blinkit.com website the same way a shopper does: opens the site, picks the
delivery location from Blinkit's own location search, then runs searches. It only reads what
the site shows an anonymous visitor.

Deliberate limits (see README "Compliance & limitations"):
  * no login, no cart actions, no calls to private endpoints - responses are only *observed*
    as the page loads them;
  * no CAPTCHA solving, fingerprint spoofing, proxy rotation or other anti-bot evasion. If the
    site shows a challenge or blocks access, the task stops with "Access Restricted";
  * the caller enforces request spacing (rate limiter) before every navigation.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional
from urllib.parse import quote

from ..core.models import LocationInfo, RawProduct, Serviceability
from . import parser

BASE = "https://blinkit.com"
LOC_INPUT = 'input[name="select-locality"]'
SUGGESTION = '[class*="LocationSearchList__LocationListContainer"]'
LOC_BAR = '[class*="LocationBar__Container"]'
LOC_SUBTITLE = '[class*="LocationBar__Subtitle"]'
CARD_JS = """() => [...document.querySelectorAll('div[role="button"][id]')]
  .filter(d => /\\u20b9/.test(d.innerText) && d.innerText.length < 600)
  .map(d => ({id: d.id, text: d.innerText}))"""


class AccessRestricted(Exception):
    """The site presented a challenge/block page. Never bypassed."""


class TemporaryError(Exception):
    pass


@dataclass
class LocationCheck:
    status: Serviceability
    detail: str = ""
    delivery_eta: str = ""
    chosen_suggestion: str = ""
    suggestions: list[str] = field(default_factory=list)


@dataclass
class SearchResult:
    products: list[RawProduct]
    empty: bool
    api_payloads: int
    dom_cards: int
    location_lost: bool = False


def ensure_browser_path():
    """In a frozen build, use the Chromium bundled next to the exe (ms-playwright folder)."""
    if getattr(sys, "frozen", False):
        local = Path(sys.executable).parent / "ms-playwright"
        if local.exists():
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(local))


class BlinkitClient:
    def __init__(self, headless: bool = True, timeout_sec: int = 30, max_scrolls: int = 6,
                 throttle: Optional[Callable[[], Awaitable[None]]] = None,
                 log: Optional[Callable[[str], None]] = None):
        self.headless = headless
        self.timeout_ms = timeout_sec * 1000
        self.max_scrolls = max_scrolls
        self.throttle = throttle
        self.log = log or (lambda m: None)
        self._pw = None
        self._browser = None

    async def start(self):
        ensure_browser_path()
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=self.headless)
        except Exception as e:
            await self._pw.stop()
            if getattr(sys, "frozen", False) and not self.headless:
                raise RuntimeError("Visible-browser mode needs the full Chromium, which the portable build does not "
                                   "bundle (to keep it small). Turn 'Run the browser hidden' back on in Settings.") from e
            raise RuntimeError("Could not start the Chromium browser. From source, run "
                               "'python -m playwright install chromium'. Detail: " + str(e).splitlines()[0]) from e

    async def close(self):
        try:
            if self._browser:
                await self._browser.close()
        finally:
            if self._pw:
                await self._pw.stop()
            self._browser = self._pw = None

    async def new_page(self):
        ctx = await self._browser.new_context(locale="en-IN", timezone_id="Asia/Kolkata",
                                              viewport={"width": 1280, "height": 900})
        page = await ctx.new_page()
        page.set_default_timeout(self.timeout_ms)
        return ctx, page

    async def _wait(self):
        if self.throttle:
            await self.throttle()

    async def _goto(self, page, url: str):
        await self._wait()
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        except Exception as e:
            raise TemporaryError(f"navigation failed: {type(e).__name__}: {str(e)[:150]}") from e
        if resp is not None and resp.status in (403, 429):
            raise AccessRestricted(f"HTTP {resp.status} from {url.split('?')[0]}")
        if resp is not None and resp.status >= 500:
            raise TemporaryError(f"HTTP {resp.status}")
        await self._check_block(page)

    async def _check_block(self, page):
        try:
            txt = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''")
        except Exception:
            return
        if parser.BLOCK_RE.search(txt or ""):
            raise AccessRestricted("Blinkit showed a verification/block page; it is not bypassed. "
                                   "Wait, lower request rate, or run with the browser visible.")

    async def _body_text(self, page, n=4000) -> str:
        try:
            return await page.evaluate(f"() => document.body ? document.body.innerText.slice(0, {n}) : ''")
        except Exception:
            return ""

    async def _header(self, page) -> tuple[str, str]:
        try:
            title = await page.locator(LOC_BAR).first.inner_text(timeout=3000)
        except Exception:
            title = ""
        try:
            sub = await page.locator(LOC_SUBTITLE).first.inner_text(timeout=2000)
        except Exception:
            sub = ""
        return title, sub

    # ------------------------------------------------------------ location
    async def set_location(self, page, loc: LocationInfo, max_alternatives: int = 3) -> LocationCheck:
        pin = loc.pin
        await self._goto(page, BASE + "/")
        inp = page.locator(LOC_INPUT)
        try:
            await inp.wait_for(state="visible", timeout=8000)
        except Exception:
            # modal not shown automatically: open it from the header
            try:
                await page.locator(LOC_BAR).first.click(timeout=5000)
                await inp.wait_for(state="visible", timeout=8000)
            except Exception as e:
                raise TemporaryError("location picker did not appear") from e

        tried: list[str] = []
        all_suggestions: list[str] = []
        unserviceable_hits = 0
        for attempt in range(max_alternatives):
            await inp.fill("")
            await inp.type(pin, delay=80)
            try:
                await page.locator(SUGGESTION).first.wait_for(state="visible", timeout=10000)
            except Exception:
                if attempt == 0:
                    return LocationCheck(Serviceability.VERIFICATION_FAILED, "Blinkit returned no location suggestions for this PIN")
                break
            await asyncio.sleep(0.8)
            texts = [t.replace("\n", " | ") for t in await page.locator(SUGGESTION).all_inner_texts()]
            all_suggestions = texts
            ranked = sorted(((parser.suggestion_matches(pin, t, loc.district, loc.state), i, t)
                             for i, t in enumerate(texts)), key=lambda x: (-x[0], x[1]))
            min_score = 1 if (loc.state or loc.district) else 2
            candidates = [(s, i, t) for s, i, t in ranked if s >= min_score and t not in tried]
            if not candidates:
                break
            score, idx, text = candidates[0]
            tried.append(text)
            self.log(f"PIN {pin}: trying suggestion '{text[:90]}' (match score {score})")
            await page.locator(SUGGESTION).nth(idx).click()
            await asyncio.sleep(3.5)
            body = await self._body_text(page, 3000)
            if parser.UNSERVICEABLE_RE.search(body):
                unserviceable_hits += 1
                self.log(f"PIN {pin}: Blinkit says not available for '{text[:60]}'")
                if await inp.count() == 0 or not await inp.is_visible():
                    try:
                        await page.locator(LOC_BAR).first.click(timeout=4000)
                    except Exception:
                        break
                continue
            title, sub = await self._header(page)
            if pin in sub or pin in title or (text.split(" | ")[-1][:25].lower() in sub.lower()):
                return LocationCheck(Serviceability.SERVICEABLE, f"location set: {sub[:120]}",
                                     parser.header_eta(title), text, all_suggestions)
            self.log(f"PIN {pin}: header did not confirm location (header: '{sub[:80]}')")
        if unserviceable_hits:
            return LocationCheck(Serviceability.UNSERVICEABLE,
                                 f"Blinkit reported 'not available at this location' for {unserviceable_hits} suggestion(s)",
                                 "", tried[-1] if tried else "", all_suggestions)
        if not tried and all_suggestions:
            return LocationCheck(Serviceability.VERIFICATION_FAILED,
                                 "no Blinkit suggestion matched the postal district/state of this PIN", "", "", all_suggestions)
        return LocationCheck(Serviceability.VERIFICATION_FAILED, "location could not be confirmed in the site header",
                             "", tried[-1] if tried else "", all_suggestions)

    # ------------------------------------------------------------ search
    async def search(self, page, keyword: str, pin: str = "") -> SearchResult:
        payloads: list = []

        async def on_response(resp):
            u = resp.url
            if "/v1/layout/search" in u and resp.status == 200:
                try:
                    payloads.append(json.loads(await resp.text()))
                except Exception:
                    pass

        page.on("response", on_response)
        try:
            await self._goto(page, f"{BASE}/s/?q={quote(keyword)}")
            # wait for cards or an empty state
            try:
                await page.wait_for_function(
                    """() => document.querySelectorAll('div[role="button"][id]').length > 0 ||
                             /no results|couldn.?t find|did not find|nothing here|not available at this location/i.test(document.body.innerText)""",
                    timeout=self.timeout_ms)
            except Exception:
                body = await self._body_text(page)
                await self._check_block(page)
                if not body.strip():
                    raise TemporaryError("search page did not render")
            await asyncio.sleep(1.5)
            # lazy loading: scroll until the card count stops growing
            last, stable = -1, 0
            for _ in range(self.max_scrolls):
                n = await page.evaluate("() => document.querySelectorAll('div[role=\"button\"][id]').length")
                if n == last:
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                last = n
                await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(2.0)
            cards = await page.evaluate(CARD_JS)
            body = await self._body_text(page)
            title, sub = await self._header(page)
        finally:
            page.remove_listener("response", on_response)

        api_products: list[RawProduct] = []
        for pl in payloads:
            api_products.extend(parser.parse_search_json(pl))
        dom_products = [p for p in (parser.parse_card_text(c["id"], c["text"]) for c in cards) if p]
        products = parser.merge_products(api_products, dom_products)
        location_lost = bool(parser.UNSERVICEABLE_RE.search(body)) or (bool(pin) and bool(sub) and pin not in sub)
        empty = not products
        return SearchResult(products, empty, len(payloads), len(cards), location_lost)
