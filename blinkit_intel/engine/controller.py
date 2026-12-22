"""Extraction Controller.

Runs a session in a background thread with its own asyncio loop so the UI never blocks.
 * Tasks are (PIN x keyword) rows in the DB and act as checkpoints: each finished task is
   committed with its products in one transaction, so a crash/stop keeps everything done so far
   and Resume continues with the pending tasks.
 * PINs are processed by up to `concurrency` workers (one isolated browser context each).
 * A global rate limiter spaces every page navigation by `request_delay_sec` (+/- jitter).
 * Temporary failures are retried with exponential backoff; access restrictions stop the
   session immediately (never bypassed).
 * Stop: no new tasks start; the active task finishes and is saved.
"""
from __future__ import annotations

import asyncio
import json
import random
import threading
import time
import traceback
from collections import OrderedDict
from typing import Callable, Optional

from ..config import Settings
from ..core.classification import classify
from ..core.matching import RelevanceMatcher
from ..core.models import LocationInfo, Serviceability, TechState
from ..db.database import Database, now_iso
from ..integration.blinkit import AccessRestricted, BlinkitClient, TemporaryError
from ..location.resolver import LocationResolver
from .records import build_rows


class RateLimiter:
    def __init__(self, interval: float, jitter: float = 0.25):
        self.interval = interval
        self.jitter = jitter
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self):
        async with self._lock:
            gap = self.interval * (1 + random.uniform(-self.jitter, self.jitter))
            delay = self._last + gap - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


def backoff_delay(attempt: int, base: float, cap: float = 120.0) -> float:
    """Exponential backoff with jitter: base * 2^attempt, capped."""
    return min(cap, base * (2 ** attempt)) * random.uniform(0.8, 1.2)


class ExtractionController:
    def __init__(self, db: Database, settings: Settings, resolver: LocationResolver,
                 on_event: Optional[Callable[[dict], None]] = None,
                 client_factory: Optional[Callable[..., BlinkitClient]] = None):
        self.db = db
        self.settings = settings
        self.resolver = resolver
        self.on_event = on_event or (lambda e: None)
        self.client_factory = client_factory or BlinkitClient
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._paused = threading.Event()
        self.session_id: Optional[int] = None
        self.state = "idle"
        self._stats = {}

    # ------------------------------------------------------------ public API (UI thread)
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, project_id: int, keywords: list[str], pins: list[str], trigger: str = "manual") -> int:
        if self.is_running:
            raise RuntimeError("An extraction is already running")
        sid = self.db.create_session(project_id, keywords, pins, trigger)
        self._launch(sid)
        return sid

    def resume_session(self, sid: int):
        if self.is_running:
            raise RuntimeError("An extraction is already running")
        self.db.exec("UPDATE tasks SET status='pending' WHERE session_id=? AND status='running'", (sid,))
        self.db.set_session_status(sid, "running")
        self._launch(sid)

    def retry_failed(self, sid: int) -> int:
        n = self.db.reset_failed_tasks(sid)
        if n and not self.is_running:
            self.resume_session(sid)
        return n

    def pause(self):
        if self.is_running:
            self._paused.set()
            self._set_state("paused")

    def resume(self):
        if self._paused.is_set():
            self._paused.clear()
            self._set_state("running")

    def stop(self):
        self._stop.set()
        self._paused.clear()
        if self.is_running:
            self._set_state("stopping")

    def wait(self, timeout: Optional[float] = None):
        if self._thread:
            self._thread.join(timeout)

    # ------------------------------------------------------------ internals
    def _launch(self, sid: int):
        self.session_id = sid
        self._stop.clear()
        self._paused.clear()
        self._thread = threading.Thread(target=self._thread_main, args=(sid,), name=f"extract-{sid}", daemon=True)
        self._thread.start()

    def _emit(self, **e):
        try:
            self.on_event(e)
        except Exception:
            pass

    def _set_state(self, s: str):
        self.state = s
        self._emit(type="state", state=s, session_id=self.session_id)

    def _log(self, msg: str, level: str = "INFO"):
        self.db.log(self.session_id, level, msg)
        self._emit(type="log", level=level, message=msg, at=now_iso())

    def _thread_main(self, sid: int):
        self._set_state("running")
        status = "completed"
        try:
            status = asyncio.run(self._main(sid))
        except Exception as e:
            status = "failed"
            self._log(f"Session crashed: {type(e).__name__}: {e}", "ERROR")
            if self.settings.debug_mode:
                self._log(traceback.format_exc(), "DEBUG")
        finally:
            self.db.set_session_status(sid, status, finished=status in ("completed", "completed_with_errors", "failed"))
            try:
                from ..alerts.engine import evaluate_session
                fired = evaluate_session(self.db, sid)
                for a in fired:
                    self._emit(type="alert", message=a)
            except Exception as e:  # alerts must never break saving results
                self._log(f"Alert evaluation failed: {e}", "WARN")
            self._set_state("idle")
            self._emit(type="finished", session_id=sid, status=status, counts=self.db.task_counts(sid))

    async def _pause_point(self) -> bool:
        """Blocks while paused. Returns False if stop was requested."""
        while self._paused.is_set() and not self._stop.is_set():
            await asyncio.sleep(0.3)
        return not self._stop.is_set()

    def _progress(self, **cur):
        counts = self.db.task_counts(self.session_id)
        total = sum(counts.values())
        done = counts.get("done", 0) + counts.get("skipped", 0)
        failed = counts.get("failed", 0)
        elapsed = time.monotonic() - self._t0
        processed_now = done + failed - self._initial_done
        remaining = total - done - failed
        eta = (elapsed / processed_now * remaining) if processed_now > 0 else None
        self._cur.update(cur)
        self._emit(type="progress", total=total, done=done, failed=failed, products=self._products,
                   elapsed=elapsed, eta=eta, **self._cur)

    async def _main(self, sid: int) -> str:
        s = self.settings
        sess = self.db.session(sid)
        project_id = sess["project_id"]
        proj = self.db.project(project_id)
        negatives = json.loads(proj["negatives_json"] or "{}") if proj else {}
        brands = {r["brand"] for r in self.db.q("SELECT DISTINCT brand FROM products WHERE project_id=? AND brand!=''", (project_id,))}
        self.matcher = RelevanceMatcher(s.relevance_threshold, negatives, brands)
        self.decisions = self.db.decisions(project_id)
        self.project_id = project_id
        pending = self.db.tasks(sid, ["pending"])
        by_pin: "OrderedDict[str, list]" = OrderedDict()
        for t in pending:
            by_pin.setdefault(t["pin"], []).append(t)
        c = self.db.task_counts(sid)
        self._initial_done = c.get("done", 0) + c.get("failed", 0) + c.get("skipped", 0)
        self._t0 = time.monotonic()
        self._products = self.db.one("SELECT COUNT(*) n FROM products WHERE session_id=?", (sid,))["n"]
        self._cur = {"pin": "", "keyword": "", "product": ""}
        self._log(f"Session #{sid}: {len(pending)} pending task(s) across {len(by_pin)} PIN code(s); "
                  f"concurrency {s.concurrency}, request interval {s.request_delay_sec:.1f}s")
        self._progress()
        if not pending:
            return "completed"

        self.limiter = RateLimiter(s.request_delay_sec)
        client = self.client_factory(headless=s.headless, timeout_sec=s.page_timeout_sec, max_scrolls=s.max_scrolls,
                                     throttle=self.limiter.wait, log=lambda m: self._log(m, "DEBUG") if s.debug_mode else None)
        self._restricted = False
        try:
            await client.start()
            queue: asyncio.Queue = asyncio.Queue()
            for pin, tasks in by_pin.items():
                queue.put_nowait((pin, tasks))

            async def worker(n: int):
                while not queue.empty() and not self._stop.is_set():
                    pin, tasks = await queue.get()
                    try:
                        await self._process_pin(client, sid, pin, tasks)
                    except Exception as e:
                        self._log(f"PIN {pin}: unexpected error {type(e).__name__}: {e}", "ERROR")
                        for t in tasks:
                            row = self.db.one("SELECT status FROM tasks WHERE id=?", (t["id"],))
                            if row and row["status"] in ("pending", "running"):
                                self.db.finish_task(t["id"], "failed", tech_state=TechState.EXTRACTION_FAILED.value, error=str(e))
                    finally:
                        queue.task_done()

            await asyncio.gather(*(worker(i) for i in range(max(1, s.concurrency))))
        finally:
            try:
                await client.close()
            except Exception:
                pass
        self._progress()
        counts = self.db.task_counts(sid)
        if self._restricted:
            self._log("Session halted: Blinkit restricted access. Partial results are saved; resume later.", "WARN")
            return "stopped"
        if self._stop.is_set() and counts.get("pending", 0):
            self._log(f"Stopped by user. {counts.get('done', 0)} task(s) saved, {counts.get('pending', 0)} left for resume.", "WARN")
            return "stopped"
        return "completed_with_errors" if counts.get("failed") else "completed"

    async def _process_pin(self, client, sid: int, pin: str, tasks):
        if not await self._pause_point():
            return
        s = self.settings
        self._progress(pin=pin, keyword="", product="")
        loop = asyncio.get_running_loop()
        loc: LocationInfo = await loop.run_in_executor(None, self.resolver.resolve, pin)
        if loc.postal_valid is False:
            self._log(f"PIN {pin}: invalid postal PIN ({loc.source}) - skipped", "WARN")
            self.db.log_serviceability(sid, pin, Serviceability.INVALID_PIN.value, loc.source)
            for t in tasks:
                self.db.finish_task(t["id"], "done", serviceability=Serviceability.INVALID_PIN.value,
                                    tech_state=TechState.INVALID_PIN.value, error=loc.source)
            self._progress()
            return
        where = f"{loc.area}, {loc.city}, {loc.state}".strip(", ") if loc.postal_valid else "postal data unavailable"
        self._log(f"PIN {pin}: {where}")

        ctx, page = await client.new_page()
        try:
            check = None
            for attempt in range(s.retry_attempts + 1):
                if self._stop.is_set():
                    return
                try:
                    check = await client.set_location(page, loc)
                    if check.status != Serviceability.VERIFICATION_FAILED or attempt >= 1:
                        break
                    self._log(f"PIN {pin}: {check.detail}; retrying once", "WARN")
                except AccessRestricted as e:
                    self._restricted = True
                    self._stop.set()
                    self._log(f"PIN {pin}: ACCESS RESTRICTED - {e}", "ERROR")
                    self.db.error(sid, None, pin, "", TechState.ACCESS_RESTRICTED.value, str(e))
                    return
                except TemporaryError as e:
                    check = None
                    if attempt < s.retry_attempts:
                        d = backoff_delay(attempt, s.backoff_base_sec)
                        self._log(f"PIN {pin}: temporary error ({e}); retry {attempt + 1}/{s.retry_attempts} in {d:.0f}s", "WARN")
                        await asyncio.sleep(d)
                    else:
                        self.db.error(sid, None, pin, "", TechState.TEMP_ERROR.value, str(e))
            if check is None:
                check_status, detail = Serviceability.TEMP_ERROR, "location could not be set after retries"
            else:
                check_status, detail = check.status, check.detail
            self.db.log_serviceability(sid, pin, check_status.value, detail, check.delivery_eta if check else "")
            self._log(f"PIN {pin}: {check_status.value} - {detail}",
                      "INFO" if check_status == Serviceability.SERVICEABLE else "WARN")

            if check_status == Serviceability.UNSERVICEABLE:
                for t in tasks:
                    avail, tech = classify(check_status, [])
                    self.db.finish_task(t["id"], "done", serviceability=check_status.value, availability=avail.value)
                self._progress()
                return
            if check_status != Serviceability.SERVICEABLE:
                _, tech = classify(check_status, [])
                for t in tasks:
                    self.db.finish_task(t["id"], "failed", serviceability=check_status.value, tech_state=tech.value, error=detail)
                    self.db.error(sid, t["id"], pin, t["keyword"], tech.value, detail)
                self._progress()
                return

            header_eta = check.delivery_eta
            for t in tasks:
                if not await self._pause_point():
                    return
                await self._process_task(client, page, sid, pin, t, loc, header_eta)
        finally:
            try:
                await ctx.close()
            except Exception:
                pass

    async def _process_task(self, client, page, sid, pin, t, loc, header_eta):
        s = self.settings
        kw = t["keyword"]
        self.db.start_task(t["id"])
        self._progress(pin=pin, keyword=kw, product="")
        result = None
        err = ""
        for attempt in range(s.retry_attempts + 1):
            try:
                result = await client.search(page, kw, pin)
                if result.location_lost:
                    self._log(f"PIN {pin}: location no longer confirmed; resetting it", "WARN")
                    chk = await client.set_location(page, loc)
                    if chk.status != Serviceability.SERVICEABLE:
                        raise TemporaryError("location lost during search")
                    result = await client.search(page, kw, pin)
                    if result.location_lost:
                        raise TemporaryError("location could not be kept during search")
                break
            except AccessRestricted as e:
                self._restricted = True
                self._stop.set()
                self.db.requeue_task(t["id"])
                self.db.error(sid, t["id"], pin, kw, TechState.ACCESS_RESTRICTED.value, str(e))
                self._log(f"ACCESS RESTRICTED while searching '{kw}' @ {pin}: {e}", "ERROR")
                return
            except (TemporaryError, Exception) as e:
                err = f"{type(e).__name__}: {e}"
                result = None
                if attempt < s.retry_attempts and not self._stop.is_set():
                    d = backoff_delay(attempt, s.backoff_base_sec)
                    self._log(f"'{kw}' @ {pin}: {err}; retry {attempt + 1}/{s.retry_attempts} in {d:.0f}s", "WARN")
                    await asyncio.sleep(d)
                else:
                    break
        if result is None:
            self.db.finish_task(t["id"], "failed", serviceability=Serviceability.SERVICEABLE.value,
                                tech_state=TechState.EXTRACTION_FAILED.value, error=err)
            self.db.error(sid, t["id"], pin, kw, TechState.EXTRACTION_FAILED.value, err)
            self._log(f"'{kw}' @ {pin}: extraction failed after retries ({err})", "ERROR")
            self._progress()
            return

        rows, issues = build_rows(result.products, session_id=sid, task_id=t["id"], project_id=self.project_id,
                                  pin=pin, keyword=kw, loc=loc, matcher=self.matcher, decisions=self.decisions,
                                  observed_at=now_iso(), fallback_eta=header_eta)
        for msg in issues[:5]:
            self._log(f"'{kw}' @ {pin}: validation {msg}", "DEBUG" if s.debug_mode else "INFO")
        matched = [r for r in rows if r["is_match"]]
        avail, _ = classify(Serviceability.SERVICEABLE, [bool(r["in_stock"]) for r in matched])
        eta = next((r["delivery_eta"] for r in matched if r["in_stock"] and r["delivery_eta"]), header_eta)
        self.db.finish_task(t["id"], "done", serviceability=Serviceability.SERVICEABLE.value, availability=avail.value,
                            delivery_eta=eta, products_found=len(rows), matched=len(matched), product_rows=rows)
        self._products += len(rows)
        if matched:
            self._progress(product=matched[0]["name"])
        self._log(f"'{kw}' @ {pin}: {len(rows)} products captured (api payloads {result.api_payloads}, cards {result.dom_cards}), "
                  f"{len(matched)} relevant -> {avail.value}")
        self._progress()
