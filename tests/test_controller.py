"""Extraction controller: classification flow, retries, partial saves, stop/resume, concurrency."""
import asyncio
import threading
import time

from blinkit_intel.core.models import Serviceability
from blinkit_intel.engine.controller import ExtractionController, RateLimiter, backoff_delay
from blinkit_intel.integration.blinkit import AccessRestricted, TemporaryError

from conftest import FakeResolver, bp


def run(db, settings, client, pins, kws, resolver=None, events=None):
    pid = db.ensure_default_project()
    ctl = ExtractionController(db, settings, resolver or FakeResolver(), on_event=(events.append if events is not None else None),
                               client_factory=client)
    sid = ctl.start(pid, kws, pins)
    ctl.wait(30)
    assert not ctl.is_running
    return ctl, sid


def task_map(db, sid):
    return {(t["pin"], t["keyword"]): dict(t) for t in db.tasks(sid)}


def test_four_states_end_to_end(db, fast_settings, fake_client):
    fake_client.script_location = {"400001": Serviceability.UNSERVICEABLE}
    fake_client.script_search = {
        ("110001", "digital bp machine"): [bp(), bp("Test Digital Thermometer", 200, 250, pid="2")],
        ("110001", "cervical collar"): [bp("Dog Collar", 100, 150, pid="3")],          # only irrelevant
        ("560001", "digital bp machine"): [bp(stock=False)],
        ("560001", "cervical collar"): [],
    }
    events = []
    _, sid = run(db, fast_settings, fake_client, ["110001", "560001", "400001"], ["digital bp machine", "cervical collar"], events=events)
    t = task_map(db, sid)
    assert t[("110001", "digital bp machine")]["availability"] == "In Stock"
    assert t[("110001", "cervical collar")]["availability"] == "Product Unavailable"
    assert t[("560001", "digital bp machine")]["availability"] == "Out of Stock"
    assert t[("560001", "cervical collar")]["availability"] == "Product Unavailable"
    assert t[("400001", "digital bp machine")]["availability"] == "Unserviceable"
    # irrelevant products are stored (for manual review) but not matched
    rows = db.q("SELECT name, is_match FROM products WHERE session_id=? AND pin='110001'", (sid,))
    assert {r["name"]: r["is_match"] for r in rows} == {"Test Digital Blood Pressure Monitor": 1,
                                                       "Test Digital Thermometer": 0, "Dog Collar": 0}
    assert db.session(sid)["status"] == "completed"
    assert any(e["type"] == "progress" for e in events) and events[-1]["type"] == "finished"


def test_network_failure_is_never_unserviceable(db, fast_settings, fake_client):
    fake_client.script_location = {"110001": TemporaryError("net down")}
    _, sid = run(db, fast_settings, fake_client, ["110001"], ["x"])
    t = task_map(db, sid)[("110001", "x")]
    assert t["status"] == "failed"
    assert t["availability"] in (None, "")
    assert t["serviceability"] == "Temporary Platform Error"
    assert db.session(sid)["status"] == "completed_with_errors"


def test_invalid_pin_is_technical_state(db, fast_settings, fake_client):
    _, sid = run(db, fast_settings, fake_client, ["999999"], ["x"], resolver=FakeResolver(invalid={"999999"}))
    t = task_map(db, sid)[("999999", "x")]
    assert t["tech_state"] == "Invalid PIN" and not t["availability"]
    assert fake_client.calls == []


def test_retry_then_success(db, fast_settings, fake_client):
    fake_client.script_search = {("110001", "bp"): [TemporaryError("blip"), TemporaryError("blip2")]}
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TemporaryError("blip")
        return [bp()]
    fake_client.script_search = {("110001", "digital bp machine"): flaky}
    _, sid = run(db, fast_settings, fake_client, ["110001"], ["digital bp machine"])
    t = task_map(db, sid)[("110001", "digital bp machine")]
    assert attempts["n"] == 3 and t["status"] == "done" and t["availability"] == "In Stock"


def test_retry_exhausted_marks_failed_and_logs_error(db, fast_settings, fake_client):
    def always():
        raise TemporaryError("down")
    fake_client.script_search = {("110001", "k"): always}
    _, sid = run(db, fast_settings, fake_client, ["110001"], ["k"])
    assert task_map(db, sid)[("110001", "k")]["status"] == "failed"
    assert db.one("SELECT COUNT(*) n FROM errors WHERE session_id=?", (sid,))["n"] == 1


def test_access_restricted_halts_and_keeps_tasks_resumable(db, fast_settings, fake_client):
    fake_client.script_location = {"110001": AccessRestricted("HTTP 403")}
    _, sid = run(db, fast_settings, fake_client, ["110001", "560001"], ["k"])
    assert db.session(sid)["status"] == "stopped"
    counts = db.task_counts(sid)
    assert counts.get("pending") == 2 and not counts.get("done")


def test_stop_saves_partial_results_and_resume_finishes(db, fast_settings, fake_client):
    pins = [f"1100{i:02d}" for i in range(10, 20)]
    gate = threading.Event()

    def slow():
        time.sleep(0.05)
        return [bp()]
    fake_client.script_search = {(p, "digital bp machine"): slow for p in pins}
    pid = db.ensure_default_project()
    ctl = ExtractionController(db, fast_settings, FakeResolver(), client_factory=fake_client)
    sid = ctl.start(pid, ["digital bp machine"], pins)
    while db.task_counts(sid).get("done", 0) < 2:
        time.sleep(0.01)
    ctl.stop()
    ctl.wait(10)
    c = db.task_counts(sid)
    assert db.session(sid)["status"] == "stopped"
    assert c.get("done", 0) >= 2 and c.get("pending", 0) >= 1
    saved = db.one("SELECT COUNT(*) n FROM products WHERE session_id=?", (sid,))["n"]
    assert saved == c["done"]  # every finished task's products were committed
    # crash-recovery path: leftovers marked interrupted, then resumed
    db.mark_interrupted()
    assert db.resumable_sessions(pid)[0]["id"] == sid
    ctl.resume_session(sid)
    ctl.wait(30)
    assert db.task_counts(sid) == {"done": 10}
    assert db.one("SELECT COUNT(*) n FROM products WHERE session_id=?", (sid,))["n"] == 10  # no duplicates
    gate.set()


def test_pause_and_resume(db, fast_settings, fake_client):
    fake_client.script_search = {(p, "k"): [bp()] for p in ("110001", "110002", "110003")}
    pid = db.ensure_default_project()
    ctl = ExtractionController(db, fast_settings, FakeResolver(), client_factory=fake_client)
    ctl._paused.set()  # start paused
    sid = ctl.start(pid, ["k"], ["110001", "110002", "110003"])
    ctl._paused.set()
    time.sleep(0.3)
    assert db.task_counts(sid).get("done", 0) == 0
    ctl.resume()
    ctl.wait(10)
    assert db.task_counts(sid).get("done") == 3


def test_concurrent_workers_process_all_tasks_once(db, fast_settings, fake_client):
    fast_settings.concurrency = 3
    pins = [f"5600{i:02d}" for i in range(10, 22)]
    fake_client.script_search = {(p, kw): [bp(pid=p + kw)] for p in pins for kw in ("a", "b")}
    _, sid = run(db, fast_settings, fake_client, pins, ["a", "b"])
    assert db.task_counts(sid) == {"done": 24}
    assert sorted(fake_client.calls) == sorted((p, kw) for p in pins for kw in ("a", "b"))


def test_retry_failed_tasks(db, fast_settings, fake_client):
    state = {"fail": True}

    def maybe():
        if state["fail"]:
            raise TemporaryError("x")
        return [bp()]
    fake_client.script_search = {("110001", "digital bp machine"): maybe}
    ctl, sid = run(db, fast_settings, fake_client, ["110001"], ["digital bp machine"])
    assert db.task_counts(sid) == {"failed": 1}
    state["fail"] = False
    assert ctl.retry_failed(sid) == 1
    ctl.wait(10)
    assert db.task_counts(sid) == {"done": 1}


def test_rate_limiter_spacing():
    async def go():
        rl = RateLimiter(0.1, jitter=0)
        t0 = time.monotonic()
        for _ in range(4):
            await rl.wait()
        return time.monotonic() - t0
    assert asyncio.run(go()) >= 0.29


def test_backoff_grows_and_caps():
    assert backoff_delay(0, 1) < backoff_delay(3, 1) * 1.0 + 0.01
    assert backoff_delay(20, 5, cap=60) <= 72
