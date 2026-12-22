"""Extraction engine: drives a normal Edge/Chrome window and reads the data Blinkit's own pages load.

One browser, N workers (each an isolated context pinned to one PIN at a time). Nothing here imports the GUI.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from playwright.async_api import Error as PWError
from playwright.async_api import async_playwright

from . import pincodes
from .export import save_report
from .models import (IN_STOCK, OUT_OF_STOCK, UNAVAILABLE, UNSERVICEABLE, Record, discount_fraction)
from .relevance import THRESHOLD, judge

BASE = "https://blinkit.com"
MAX_PAGES = 40          # ~480 products per keyword
DRY_PAGES = 3           # stop after this many consecutive pages without a match
ATTEMPTS = 3
PAGE_GAP = {"Careful": 2.0, "Normal": 1.0, "Fast": 0.5}  # seconds between result pages, shared by all windows
MAX_GAP = 6.0
COOLDOWN = (30, 60, 120, 240)  # waits after Blinkit answers "too many requests" (429)
MAX_LIMITS = 6                 # give up on one check after this many waits
SPEEDS = {"Careful": 3.0, "Normal": 1.2, "Fast": 0.4}  # pause between searches, seconds


class Blocked(Exception):
    """Blinkit is showing its security check."""


class Retry(Exception):
    """Transient problem; the check may be repeated."""


class Limited(Retry):
    """Blinkit asked for fewer requests (429)."""

    def __init__(self, wait: str | None = None):
        super().__init__("Blinkit is limiting requests (error 429)")
        self.wait = int(wait) if wait and wait.isdigit() else 0


@dataclass
class Config:
    keywords: list[str]
    pins: list[str]
    output: Path | None      # None: results go to the sink only
    workers: int = 2
    speed: str = "Normal"
    background: bool = True
    tasks: list[tuple[str, str]] | None = None   # (pin, keyword) subset, for resume and retry
    threshold: int = THRESHOLD
    max_pages: int = MAX_PAGES
    attempts: int = ATTEMPTS
    negatives: dict[str, tuple[str, ...]] = field(default_factory=dict)   # casefolded keyword (or "*") -> words
    decisions: dict[tuple[str, str], bool] = field(default_factory=dict)  # (casefolded keyword, product id) -> approved
    locate_only: bool = False


@dataclass
class Location:
    pin: str
    city: str
    area: str
    lat: float = 0
    lon: float = 0
    address: str = ""
    serviceable: bool = False
    note: str = ""


@dataclass
class Capture:
    """Responses belonging to the search currently on screen."""
    keyword: str
    pages: list[dict] = field(default_factory=list)
    eta: dict = field(default_factory=dict)
    eta_default: int | None = None
    error: Exception | None = None
    request: object = None   # the page's latest search request
    direct: bool = False     # follow next_url ourselves
    event: asyncio.Event = field(default_factory=asyncio.Event)


FETCH = """async u => { const c = new AbortController(); const t = setTimeout(() => c.abort(), 20000);
  try { const r = await fetch(u, {signal: c.signal}); return [r.status, await r.text()]; }
  catch (e) { return [0, String(e)]; } finally { clearTimeout(t); } }"""


POST = """async ([u, headers, body]) => { const c = new AbortController(); const t = setTimeout(() => c.abort(), 20000);
  try { const r = await fetch(u, {method: 'POST', headers, body, signal: c.signal}); await r.text(); return r.status; }
  catch (e) { return 0; } finally { clearTimeout(t); } }"""
SKIP_HEADERS = {"host", "cookie", "content-length", "user-agent", "origin", "referer", "connection", "accept-encoding"}


def _text(node) -> str:
    return " ".join(str((node or {}).get("text") or "").split()) if isinstance(node, dict) else ""


def _money(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(value or ""))
    return float(m[0].replace(",", "")) if m else None


def parse_product(snippet: dict) -> dict | None:
    """Flatten one product card, or None when the snippet is not a product."""
    d = snippet.get("data") or {}
    if "product_card" not in str(snippet.get("widget_type")) or not (d.get("name") or d.get("display_name")):
        return None
    item = ((d.get("atc_action") or {}).get("add_to_cart") or {}).get("cart_item") or {}
    price = _money(item.get("price")) or _money(_text(d.get("normal_price")))
    mrp = _money(item.get("mrp")) or _money(_text(d.get("mrp"))) or price
    stock = d.get("inventory")
    state = str(d.get("product_state") or "available").lower()
    track = (snippet.get("tracking") or {}).get("common_attributes") or {}
    offer = re.search(r"(\d+(?:\.\d+)?)\s*%", _text((d.get("offer_tag") or {}).get("title")))
    return {
        "id": str(d.get("product_id") or (d.get("identity") or {}).get("id")),
        "name": _text(d.get("display_name")) or _text(d.get("name")),
        "unit": _text(d.get("variant")) or str(item.get("unit") or ""),
        "brand": _text(d.get("brand_name")), "price": price, "mrp": mrp,
        "discount": discount_fraction(mrp, price) or (float(offer[1]) / 100 if offer else 0.0),
        "in_stock": not d.get("is_sold_out") and state == "available" and stock != 0,
        "merchant": str(d.get("merchant_id") or ""), "eta_type": d.get("eta_identifier"),
        "eta_text": _text((d.get("eta_tag") or {}).get("title")),
        "image": str((d.get("image") or {}).get("url") or ""), "sponsored": str(track.get("badge") or "").strip().upper() == "AD",
    }


def delivery_text(p: dict, cap: Capture) -> str:
    if not p["in_stock"]:
        return "Out of Stock"
    mins = ((cap.eta.get(p["merchant"]) or {}).get(p["eta_type"]) or {}).get("eta")
    if mins:
        return f"{mins} MINS"
    if re.search(r"\d", p["eta_text"]):
        return p["eta_text"].upper()
    return f"{cap.eta_default} MINS" if cap.eta_default else "Not shown"


def eta_minutes(text: str) -> int | None:
    m = re.match(r"\d+", text)
    return int(m[0]) if m else None


class Engine:
    """Call run() from a worker thread. `emit(kind, payload)` reports progress; stop() is thread-safe."""

    def __init__(self, cfg: Config, emit: Callable[[str, object], None], sink=None):
        """`sink` (optional) receives location(), task() and failed() calls on the engine thread."""
        self.cfg, self._emit, self.sink = cfg, emit, sink
        self._pause = threading.Event()
        self.fatal: str | None = None
        self._todo: dict[str, list[str]] = {}
        for p, k in cfg.tasks if cfg.tasks is not None else [(p, k) for p in cfg.pins for k in cfg.keywords]:
            self._todo.setdefault(p, []).append(k)
        self._stop = threading.Event()
        self.records: list[Record] = []
        self.failures: list[tuple[str, str, str]] = []
        self.done = 0
        self.total = len(cfg.pins) if cfg.locate_only else sum(map(len, self._todo.values()))
        self.report: Path | None = None
        self._browser = None
        self._browser_lock: asyncio.Lock | None = None
        self._launches = 0
        self._pin_done: set[tuple[str, str]] = set()
        self._saved_at = time.monotonic()
        self._started = datetime.now()
        self._closing = False
        self._gap = PAGE_GAP[cfg.speed]
        self._next_slot = self._cool_until = 0.0
        self._strikes = 0

    # ---- pacing (shared by all windows, because Blinkit limits the whole connection) ----------------------
    async def slot(self):
        """Wait for permission to ask Blinkit for one more page."""
        while True:
            await self._gate()
            now = time.monotonic()
            at = max(self._next_slot, self._cool_until)
            if at <= now:
                self._next_slot = now + self._gap
                return
            await asyncio.sleep(min(at - now, 1))

    def limited(self, e: Limited):
        """Blinkit said "too many requests": every window waits, then continues more slowly."""
        now = time.monotonic()
        if now < self._cool_until:
            return  # another window already reported this limit
        wait = max(e.wait, COOLDOWN[min(self._strikes, len(COOLDOWN) - 1)])
        self._strikes += 1
        self._cool_until = now + wait
        self._gap = min(self._gap * 1.5, MAX_GAP)
        self.log(f"Blinkit is limiting requests. Waiting {wait} seconds, then continuing more slowly; nothing is skipped.", "warn")
        self._emit("task", f"Waiting {wait} s: Blinkit is limiting requests")

    def page_ok(self):
        if self._strikes and time.monotonic() > self._cool_until + 30:
            self._strikes = 0

    # ---- public -------------------------------------------------------------------------------------------
    def stop(self):
        self._stop.set()

    def pause(self, on: bool):
        self._pause.set() if on else self._pause.clear()

    async def _gate(self):
        while self._pause.is_set() and not self._stop.is_set():
            await asyncio.sleep(0.2)

    def run(self) -> Path | None:
        fatal = None
        try:
            self._run_loop()
        except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001 - partial results must still be saved
            fatal = self._explain(e)
            self.log(f"Run ended early: {fatal}", "error")
        self.fatal = fatal
        self._save(final=True, fatal=fatal)
        return self.report

    def _run_loop(self):
        """asyncio.run(), except that cleanup can never wait for ever on a browser that will not exit."""
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self._main())
        finally:
            left = asyncio.all_tasks(loop)
            for t in left:
                t.cancel()
            if left:
                loop.run_until_complete(asyncio.wait(left, timeout=2))
            loop.close()

    def log(self, msg: str, level: str = "info"):
        self._emit("log", (level, msg))

    # ---- helpers ------------------------------------------------------------------------------------------
    @staticmethod
    def _explain(e: Exception) -> str:
        s = str(e).splitlines()[0] if str(e) else type(e).__name__
        for code, msg in {"ERR_INTERNET_DISCONNECTED": "No internet connection", "ERR_NAME_NOT_RESOLVED":
                          "Could not reach blinkit.com (check the internet connection)", "Timeout": "Page took too long to load",
                          "has been closed": "The browser window was closed",
                          "ERR_CONNECTION": "Connection to Blinkit failed"}.items():
            if code in s:
                return msg
        return s[:200]

    def _save(self, final=False, fatal=None):
        if self.cfg.output is None:
            return
        if not self.records and not self.failures:
            if final:
                self.log("Nothing was collected, so no report was created.", "warn")
            return
        result = fatal and f"Ended early: {fatal}" or ("Stopped by user (partial results)" if self._stop.is_set()
                                                      else "Completed" if final else "Running")
        order = {p: i for i, p in enumerate(self.cfg.pins)}
        kws = {k: i for i, k in enumerate(self.cfg.keywords)}
        rows = sorted(self.records, key=lambda r: (order[r.pin], kws[r.keyword]))
        try:
            self.report = save_report(rows, self.report or self.cfg.output, self.failures, {
                "Result": result, "Started": self._started.astimezone().isoformat(timespec="seconds"),
                "Checks completed": f"{self.done} of {self.total}", "PIN codes": ", ".join(self.cfg.pins),
                "Keywords": ", ".join(self.cfg.keywords)})
            self._emit("report", str(self.report))
            if final:
                self.log(f"Report saved: {self.report}", "ok")
        except OSError as e:
            self.log(f"Could not save the report: {e}", "error")
        self._saved_at = time.monotonic()

    def _add(self, recs: list[Record], pin: str, kw: str):
        if (pin, kw) in self._pin_done:
            return
        self._pin_done.add((pin, kw))
        self.records += recs
        self.done += 1
        self._emit("records", recs)
        self._emit("progress", (self.done, self.total))
        if time.monotonic() - self._saved_at > 60:
            self._save()

    def _fail(self, pin: str, kw: str, why: str):
        if (pin, kw) in self._pin_done:
            return
        self._pin_done.add((pin, kw))
        self.failures.append((pin, kw, why))
        if self.sink:
            self.sink.failed(pin, kw, why)
        self.done += 1
        self._emit("progress", (self.done, self.total))
        self._emit("failed", len(self.failures))
        self.log(f"{pin} · {kw}: check failed ({why})", "error")

    # ---- orchestration ------------------------------------------------------------------------------------
    async def _main(self):
        self._browser_lock = asyncio.Lock()
        queue = deque(self.cfg.pins if self.cfg.locate_only else self._todo)
        self.log(f"Starting: {len(queue)} PIN code(s), {self.total} check(s)")
        self._pw = await async_playwright().start()
        work: list[asyncio.Task] = []
        watcher = asyncio.create_task(self._watch_stop())
        try:
            await self._get_browser()
            n = max(1, min(self.cfg.workers, len(queue)))
            work = [asyncio.create_task(self._worker(i + 1, queue)) for i in range(n)]
            pending = set(work)
            while pending and not watcher.done() and not any(
                    t.done() and not t.cancelled() and t.exception() for t in work):
                _, waiting = await asyncio.wait(pending | {watcher}, return_when=asyncio.FIRST_COMPLETED)
                pending = waiting - {watcher}
            if watcher.done():
                self.log("Stopping… saving what was collected.", "warn")
            self._closing = True
            for t in pending:
                t.cancel()  # each worker records the products it already has
            if pending:
                await asyncio.wait(pending, timeout=5)
            for t in work:
                if t.done() and not t.cancelled() and t.exception():
                    raise t.exception()
        finally:
            self._closing = True
            watcher.cancel()
            self._save()  # on disk before the browser is closed
            await self._shutdown()

    async def _shutdown(self):
        driver = getattr(getattr(getattr(self._pw, "_connection", None), "_transport", None), "_proc", None)
        for step in ([self._browser.close()] if self._browser else []) + [self._pw.stop()]:
            t = asyncio.ensure_future(step)
            await asyncio.wait({t}, timeout=3)
            if t.done():
                t.cancelled() or t.exception()
            else:
                t.cancel()
        # The browser is tied to this helper process, so ending it always ends our browser too.
        if driver is not None and driver.returncode is None:
            try:
                driver.kill()
            except (OSError, ProcessLookupError):
                pass

    async def _watch_stop(self):
        while not self._stop.is_set():
            await asyncio.sleep(0.1)

    async def _get_browser(self):
        async with self._browser_lock:
            if self._browser and self._browser.is_connected():
                return self._browser
            if self._launches >= 4:
                raise RuntimeError("The browser window was closed too many times")
            self._launches += 1
            if self._launches > 1:
                self.log("The browser window closed; opening it again.", "warn")
            errors = []
            for channel, label in (("msedge", "Microsoft Edge"), ("chrome", "Google Chrome")):
                try:
                    self._browser = await self._pw.chromium.launch(
                        channel=channel, headless=False, args=["--start-minimized"] if self.cfg.background else [])
                    self.log(f"Using {label} {self._browser.version}")
                    return self._browser
                except PWError as e:
                    errors.append(f"{label}: {self._explain(e)}")
            raise RuntimeError("Microsoft Edge or Google Chrome is required. " + " | ".join(errors))

    async def _worker(self, n: int, queue: deque):
        session = None
        try:
            while queue and not self._stop.is_set():
                await self._gate()
                if self._stop.is_set() or not queue:
                    break
                pin = queue.popleft()
                attempt = limits = 0
                while True:
                    attempt += 1
                    try:
                        if session is None or session.dead:
                            session = await Session.open(self)
                        await self._do_pin(session, pin)
                        break
                    except Blocked:
                        raise
                    except (PWError, Retry) as e:
                        if isinstance(e, Limited) and limits < MAX_LIMITS:
                            limits += 1
                            attempt -= 1
                            self.limited(e)
                            await self.slot()
                            continue
                        why = self._explain(e)
                        if session:
                            await session.close()
                            session = None
                        if attempt >= self.cfg.attempts:
                            for kw in ["location check"] if self.cfg.locate_only else self._todo[pin]:
                                self._fail(pin, kw, why)
                            break
                        else:
                            self.log(f"{pin}: {why}; retrying ({attempt}/{self.cfg.attempts - 1})", "warn")
                            await asyncio.sleep(2 * attempt)
        finally:
            if session and not self._closing:  # otherwise the whole browser is about to close
                await session.close()

    async def _do_pin(self, s: "Session", pin: str):
        todo = [k for k in self._todo.get(pin, []) if (pin, k) not in self._pin_done]
        if not todo and not self.cfg.locate_only:
            return
        self._emit("task", f"{pin} · setting location")
        loc = await s.resolve(pin)
        if self.sink:
            self.sink.location(loc)
        if self.cfg.locate_only:
            self.done += 1
            self._emit("progress", (self.done, self.total))
            self.log(f"{pin} · {loc.area}, {loc.city}: {'serviceable' if loc.serviceable else 'unserviceable. ' + loc.note}",
                     "ok" if loc.serviceable else "warn")
            return
        if not loc.serviceable:
            self.log(f"{pin} · {loc.area}, {loc.city}: unserviceable. {loc.note}", "warn")
            for kw in todo:
                if self.sink:
                    self.sink.task(loc, kw, UNSERVICEABLE, [], False)
                self._add([Record(pin, loc.city, loc.area, kw, "Not serviceable: Blinkit does not deliver to this PIN code",
                                  delivery="Not serviceable", status=UNSERVICEABLE)], pin, kw)
            return
        self.log(f"{pin} → {loc.area}, {loc.city} ({loc.address})")
        await s.set_location(loc)
        for kw in todo:
            await self._gate()
            self._emit("task", f"{pin} · {kw}")
            attempt = limits = 0
            while True:
                attempt += 1
                try:
                    await self._search(s, loc, kw)
                    break
                except Retry as e:
                    if isinstance(e, Limited) and limits < MAX_LIMITS:
                        limits += 1
                        attempt -= 1
                        self.limited(e)
                        continue  # the next search waits for its turn
                    if attempt >= self.cfg.attempts or isinstance(e, Limited):
                        self._fail(pin, kw, str(e))
                        break
                    else:
                        self.log(f"{pin} · {kw}: {e}; retrying ({attempt}/{self.cfg.attempts - 1})", "warn")
                        await asyncio.sleep(4 * attempt)
                        await s.set_location(loc)
            await asyncio.sleep(SPEEDS[self.cfg.speed])

    def _judge(self, kw: str, p: dict) -> tuple[int, str, bool]:
        key, neg = kw.casefold(), self.cfg.negatives
        score, why = judge(kw, p["name"], p["unit"], p["brand"], neg.get("*", ()) + neg.get(key, ()))
        said = self.cfg.decisions.get((key, p["id"]))
        if said is not None:
            return score, "Approved by you" if said else "Rejected by you", said
        return score, why, score >= self.cfg.threshold

    async def _search(self, s: "Session", loc: Location, kw: str):
        products: dict[str, dict] = {}   # genuine matches
        listed: dict[str, dict] = {}     # everything Blinkit showed
        cap = Capture(kw)
        saved = False

        def finish(partial=False):
            nonlocal saved
            if saved or (partial and not products):
                return
            saved = True
            recs = [Record(loc.pin, loc.city, loc.area, kw, p["name"], p["unit"], p["mrp"], p["price"], p["discount"],
                           delivery_text(p, cap), IN_STOCK if p["in_stock"] else OUT_OF_STOCK) for p in products.values()]
            if not recs:
                recs = [Record(loc.pin, loc.city, loc.area, kw, f'No matching product found for "{kw}"',
                               status=UNAVAILABLE)]
            seen = len(listed)
            if self.sink:
                for p in listed.values():
                    p["delivery"] = delivery_text(p, cap)
                    p["eta"] = eta_minutes(p["delivery"])
                self.sink.task(loc, kw, UNAVAILABLE if not products else IN_STOCK if any(p["in_stock"] for p in products.values())
                               else OUT_OF_STOCK, list(listed.values()), partial)
            self._add(recs, loc.pin, kw)
            stock = sum(p["in_stock"] for p in products.values())
            self.log(f"{loc.pin} · {kw}: {len(products)} match(es), {stock} in stock, from {seen} listings on "
                     f"{len(cap.pages)} page(s){' (partial)' if partial else ''}", "ok" if products else "warn")

        try:
            await s.open_search(kw, cap)
            done, dry = 0, 0
            while True:
                while done < len(cap.pages):  # process newly captured pages
                    hits = 0
                    for sn in cap.pages[done].get("snippets") or []:
                        p = parse_product(sn)
                        if not p or p["id"] in listed:
                            continue
                        p["score"], p["reason"], p["match"] = self._judge(kw, p)
                        listed[p["id"]] = p
                        if p["match"]:
                            hits += 1
                            products[p["id"]] = p
                    done += 1
                    dry = 0 if hits else dry + 1
                more = (cap.pages[-1].get("pagination") or {}).get("next_url") and cap.pages[-1].get("snippets")
                if not more or dry >= DRY_PAGES or done >= self.cfg.max_pages:
                    break
                status = await s.next_page(cap, done)
                if status == 200:
                    self.log(f"{loc.pin} · {kw}: Blinkit had no more results after page {done}")
                    break
                if status:  # results are missing: never present them as complete
                    self.log(f"{loc.pin} · {kw}: page {done + 1} could not be loaded (error {status})", "warn")
                    if not products:
                        raise Limited() if status == 429 else Retry(f"Blinkit search answered with error {status}")
                    finish(partial=True)
                    return
            await s.check_location(loc)
            if not cap.eta and not cap.eta_default:
                for _ in range(15):
                    await asyncio.sleep(0.2)
                    if cap.eta or cap.eta_default:
                        break
            finish()
        except asyncio.CancelledError:
            finish(partial=True)
            raise


class Session:
    """One isolated browser window with its own Blinkit location."""

    def __init__(self, engine: Engine):
        self.e = engine
        self.cap: Capture | None = None
        self.loc: Location | None = None
        self.dead = False
        self._tasks: set[asyncio.Task] = set()

    @classmethod
    async def open(cls, engine: Engine) -> "Session":
        self = cls(engine)
        browser = await engine._get_browser()
        self.ctx = await browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-IN")
        # Pictures, fonts and video are not needed: less load for Blinkit and for this PC.
        await self.ctx.route(re.compile(r"\.(png|jpe?g|webp|gif|woff2?|mp4)(\?|$)", re.I), lambda r: r.abort())
        self.page = await self.ctx.new_page()
        self.page.on("close", lambda *_: setattr(self, "dead", True))
        self.page.on("response", self._on_response)
        self.cdp = await self.ctx.new_cdp_session(self.page)
        self.window = (await self.cdp.send("Browser.getWindowForTarget"))["windowId"]
        if engine.cfg.background:
            await self._window("minimized")
        await self._goto(BASE + "/")
        return self

    async def _window(self, state: str):
        await self.cdp.send("Browser.setWindowBounds", {"windowId": self.window, "bounds": {"windowState": state}})

    async def close(self):
        self.dead = True
        try:
            await asyncio.wait_for(self.ctx.close(), 5)
        except Exception:  # noqa: BLE001
            pass

    # ---- navigation ---------------------------------------------------------------------------------------
    async def _goto(self, url: str):
        resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=40000)
        status = resp.status if resp else 0
        if status in (403, 429, 503):
            if await self._challenged():
                await self._ask_user()
            elif status == 429:
                raise Limited(resp.headers.get("retry-after"))
            else:
                raise Retry(f"Blinkit answered with error {status}")
        elif status >= 500:
            raise Retry(f"Blinkit answered with error {status}")

    async def _challenged(self) -> bool:
        try:
            title = (await self.page.title()).lower()
            body = (await self.page.inner_text("body", timeout=3000)).lower()[:600]
        except PWError:
            return False
        return "just a moment" in title or "attention required" in title or "you have been blocked" in body

    async def _ask_user(self):
        """Never solved automatically: show the window and let the person deal with it."""
        self.e.log("Blinkit is showing a security check. Please complete it in the browser window (waiting 3 minutes).", "error")
        self.e._emit("attention", "Blinkit is asking for a security check in the browser window.")
        await self._window("normal")
        await self.page.bring_to_front()
        for _ in range(90):
            await asyncio.sleep(2)
            if not await self._challenged():
                self.e.log("Security check cleared; continuing.", "ok")
                if self.e.cfg.background:
                    await self._window("minimized")
                return
        raise Blocked("Blinkit's security check was not completed. Wait a while, then use fewer workers or Careful speed.")

    # ---- response capture ---------------------------------------------------------------------------------
    def _on_response(self, resp):
        path = urlsplit(resp.url).path
        if self.cap and (path.startswith("/v1/layout/search") or path.startswith("/v1/consumerweb/eta")):
            t = asyncio.ensure_future(self._read(resp, path, self.cap))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    async def _read(self, resp, path: str, cap: Capture):
        try:
            if path.endswith("/eta"):
                j = await resp.json()
                for k, v in (((j.get("update_eta_action") or {}).get("update_eta") or {}).get("eta_map_v2") or {}).items():
                    cap.eta.setdefault(str(k), {}).update(v or {})
                cap.eta_default = j.get("eta_in_minutes") or cap.eta_default
                return
            q = parse_qs(urlsplit(resp.url).query)
            if (q.get("actual_query") or q.get("q") or [""])[0].casefold() != cap.keyword.casefold():
                return
            # The site can silently fall back to another location: reject anything not for this PIN.
            h = resp.request.headers
            if h.get("lat") and self.loc and (abs(float(h["lat"]) - self.loc.lat) > .001 or
                                              abs(float(h["lon"]) - self.loc.lon) > .001):
                raise Retry("Blinkit switched to a different location")
            if resp.status == 429:
                raise Limited(resp.headers.get("retry-after"))
            if resp.status != 200:
                raise Retry(f"Blinkit search answered with error {resp.status}")
            j = await resp.json()
            if not j.get("is_success"):
                raise Retry("Blinkit search returned an error")
            cap.request = resp.request
            cap.pages.append(j["response"])
            self.e.page_ok()
        except Retry as e:
            cap.error = e
        except Exception as e:  # noqa: BLE001
            if not path.endswith("/eta"):
                cap.error = Retry(f"Unreadable search response ({type(e).__name__})")
        cap.event.set()

    async def _wait_page(self, cap: Capture, have: int, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cap.error:
                raise cap.error
            if len(cap.pages) > have:
                return True
            if self.dead:
                raise PWError("The browser window was closed")
            cap.event.clear()
            try:
                await asyncio.wait_for(cap.event.wait(), min(0.5, max(0.05, end - time.monotonic())))
            except asyncio.TimeoutError:
                pass
        return False

    async def open_search(self, kw: str, cap: Capture):
        await self.e.slot()
        self.cap = cap
        await self._goto(f"{BASE}/s/?{urlencode({'q': kw}, quote_via=quote)}")
        if not await self._wait_page(cap, 0, 25):
            if await self._challenged():
                await self._ask_user()
            raise Retry("Search results did not load")

    async def next_page(self, cap: Capture, have: int) -> int:
        """Load one more page. Returns 0 when it arrived, 200 when Blinkit has no more, else the error status."""
        await self.e.slot()
        if not cap.direct:
            await self.page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            try:
                if await self._wait_page(cap, have, 2.5):
                    return 0
            except Limited as e:  # keep the pages collected so far and ask for this one again later
                self.e.limited(e)
                await self.e.slot()
                cap.error = None
            cap.direct = True
        # Blinkit's list sometimes ignores the "next page" link it was given (reproducible for some PINs), which
        # would silently truncate results. Have the page request that same link, exactly as it does itself.
        link = (cap.pages[-1].get("pagination") or {}).get("next_url")
        if not link or not cap.request:
            return 200
        if not link.startswith("/"):
            link = "/" + link
        headers = {k: v for k, v in (await cap.request.all_headers()).items()
                   if not k.startswith((":", "sec-")) and k not in SKIP_HEADERS}
        tries = limits = 0
        while True:
            cap.error = None
            status = await self.page.evaluate(POST, [link, headers, cap.request.post_data])
            if status == 429:
                await asyncio.sleep(0.3)  # let the response reader note how long Blinkit wants us to wait
                limits += 1
                if limits > MAX_LIMITS:
                    return status
                self.e.limited(cap.error if isinstance(cap.error, Limited) else Limited())
                await self.e.slot()
                continue
            if status == 200 and await self._wait_page(cap, have, 5):
                return 0
            tries += 1
            if tries == 3:
                return status or 599
            await asyncio.sleep(2 * tries)
            await self.e.slot()

    # ---- location -----------------------------------------------------------------------------------------
    async def _api(self, url: str) -> dict:
        for attempt in range(3):
            status, body = await self.page.evaluate(FETCH, url)
            if status == 429:
                raise Limited()
            if status == 200:
                try:
                    return json.loads(body)
                except ValueError:
                    pass
            await asyncio.sleep(1.5 * (attempt + 1))
        raise Retry(f"Blinkit location service did not respond (status {status})")

    async def resolve(self, pin: str) -> Location:
        """Find a deliverable point that Blinkit itself places inside `pin`."""
        info = pincodes.lookup(pin)
        loc = Location(pin, info.city if info else "", info.area if info else "")
        lat, lon = info.points[0] if info and info.points else (28.6139, 77.2090)
        matched = False
        checked = 0

        def accept(j: dict) -> bool:
            nonlocal matched
            li = j.get("location_info") or {}
            if str(li.get("postal_code") or "").strip() != pin:
                return False
            matched = True
            city = j.get("city") or li.get("city") or loc.city
            area = j.get("locality") or ""
            if city:
                loc.city = city
            if area and area.casefold() not in (loc.city.casefold(), "") and (j.get("is_serviceable") or not loc.area):
                loc.area = area
            c = j.get("coordinate") or {}
            if not j.get("is_serviceable") or not c.get("lat"):
                return False
            loc.lat, loc.lon, loc.serviceable = float(c["lat"]), float(c["lon"]), True
            loc.address = (j.get("display_address") or {}).get("address_line") or li.get("formatted_address") or ""
            return True

        queries = [pin] + ([f"{pin} {info.area} {info.city}"] if info else [])
        tried = set()
        for q in queries:
            j = await self._api(f"/location/autoSuggest?{urlencode({'query': q, 'lat': lat, 'lng': lon, 'session_token': ''})}")
            for sg in (j.get("ui_data") or {}).get("suggestions") or []:
                meta = sg.get("meta") or {}
                if not meta.get("place_id") or meta["place_id"] in tried:
                    continue
                tried.add(meta["place_id"])
                checked += 1
                args = {"place_id": meta["place_id"], "title": _text(sg.get("title")), "description": _text(sg.get("subtitle")),
                        "is_pin_moved": "false", "session_token": meta.get("session_token") or ""}
                if accept(await self._api(f"/location/info?{urlencode(args, quote_via=quote)}")):
                    return self._finish(loc)
            if matched:
                break  # Blinkit knows this PIN; a second wording will not help
        for la, lo in (info.points if info else ()):  # last resort: the PIN's post offices on the map
            checked += 1
            if accept(await self._api(f"/location/info?lat={la}&lon={lo}&is_pin_moved=false")):
                return self._finish(loc)
        loc.note = (f"Checked {checked} location(s) in this PIN." if matched else
                    f"Blinkit has no location for this PIN ({checked} suggestion(s) belonged to other PINs).")
        return self._finish(loc)

    @staticmethod
    def _finish(loc: Location) -> Location:
        loc.city = loc.city or "Unknown"
        loc.area = loc.area or loc.city
        return loc

    async def set_location(self, loc: Location):
        self.loc = loc
        self.cap = None
        # Leave the shop page first: on unload it writes its previous location back over ours.
        await self.page.goto(BASE + "/robots.txt", timeout=30000)
        vals = {"gr_1_lat": loc.lat, "gr_1_lon": loc.lon, "gr_1_locality": quote(loc.city), "gr_1_landmark": quote(loc.address)}
        await self.ctx.add_cookies([{"name": k, "value": str(v), "domain": "blinkit.com", "path": "/"} for k, v in vals.items()])
        await self.page.evaluate("v => localStorage.setItem('location', v)", json.dumps({"coords": {
            "type": "SET_LOCATION", "lat": loc.lat, "lon": loc.lon, "locality": loc.city, "landmark": loc.address,
            "isDefault": False, "addressId": None, "cityName": loc.city, "id": loc.city}}))

    async def check_location(self, loc: Location):
        now = await self.page.evaluate("() => { try { return JSON.parse(localStorage.location).coords } catch (e) { return null } }")
        if now and now.get("lat") and (abs(float(now["lat"]) - loc.lat) > .001 or abs(float(now["lon"]) - loc.lon) > .001):
            raise Retry("Blinkit switched to a different location")
