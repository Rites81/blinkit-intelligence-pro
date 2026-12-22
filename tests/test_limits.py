"""Rate limits (429): wait and continue, never skip or present partial results as complete."""
import asyncio
import types

import pytest

from blinkit_app import engine as E
from blinkit_app.engine import Capture, Config, Engine, Limited, Location, Session


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(E, "COOLDOWN", (.05, .1))
    monkeypatch.setattr(E, "PAGE_GAP", {k: .001 for k in E.PAGE_GAP})
    monkeypatch.setattr(E, "SPEEDS", {k: 0 for k in E.SPEEDS})


class Sink:
    def __init__(self):
        self.tasks, self.fails = [], []

    def task(self, loc, kw, status, items, partial):
        self.tasks.append((kw, status, len(items), partial))

    def failed(self, pin, kw, why):
        self.fails.append((kw, why))

    def location(self, loc):
        pass


def engine(kws=("milk",)):
    logs = []
    e = Engine(Config(list(kws), ["110001"], None), lambda k, d: logs.append(d) if k == "log" else None, Sink())
    e.logs = logs
    return e


def page(n, more=True):
    return {"snippets": [{"widget_type": "product_card_snippet_type_2", "data": {
        "product_id": f"{n}", "name": {"text": f"Amul Milk {n}"}, "variant": {"text": "1 L"}, "normal_price": {"text": "₹50"},
        "mrp": {"text": "₹60"}, "inventory": 3}}], "pagination": {"next_url": f"/v1/layout/search?p={n}" if more else None}}


class Fake(Session):
    """Real paging code; the browser page is replaced by a list of answers."""

    def __init__(self, e, answers):
        super().__init__(e)
        self.answers, self.page = list(answers), self

    async def evaluate(self, *a):
        got = self.answers.pop(0)
        if isinstance(got, int):
            return got
        self.cap.pages.append(got)
        return 200

    async def resolve(self, pin):
        return Location(pin, "Delhi", "CP", serviceable=True)

    async def set_location(self, loc):
        pass

    async def check_location(self, loc):
        pass

    async def open_search(self, kw, cap):
        await self.e.slot()
        self.cap = cap
        got = self.answers.pop(0)
        if got == 429:
            raise Limited()
        cap.pages.append(got)
        cap.direct, cap.eta_default = True, 10

        async def heads():
            return {}
        cap.request = types.SimpleNamespace(all_headers=heads, post_data="")


def run(e, answers):
    asyncio.run(e._do_pin(Fake(e, answers), "110001"))
    return e.sink


def test_limit_at_search_start_is_waited_out():
    e = engine()
    s = run(e, [429, 429, 429, 429, page(1, False)])  # more limits than there are tries
    assert s.tasks == [("milk", "In Stock", 1, False)] and not s.fails
    assert sum("limiting requests" in m for _, m in e.logs) == 4


def test_limit_while_paging_keeps_earlier_pages():
    s = run(engine(), [page(1), page(2), 429, 429, page(3, False)])
    assert s.tasks == [("milk", "In Stock", 3, False)] and not s.fails


def test_endless_limit_is_partial_not_complete():
    s = run(engine(), [page(1)] + [429] * 20)
    assert s.tasks == [("milk", "In Stock", 1, True)]


def test_endless_limit_without_data_fails_and_moves_on():
    s = run(engine(("milk", "bread")), [429] * 7 + [page(1, False)])
    assert [k for k, _ in s.fails] == ["milk"] and "429" in s.fails[0][1] and [t[0] for t in s.tasks] == ["bread"]


def test_all_windows_share_one_wait():
    async def go():
        e = engine()
        gap = e._gap
        for _ in range(4):
            e.limited(Limited())
        t = asyncio.get_running_loop().time()
        await asyncio.gather(*(e.slot() for _ in range(4)))
        return e, gap, asyncio.get_running_loop().time() - t
    e, gap, took = asyncio.run(go())
    assert e._strikes == 1 and e._gap == gap * 1.5 and took >= .04 and len(e.logs) == 1


def test_retry_after_is_respected():
    e = engine()
    e.limited(Limited("90"))
    assert "90 seconds" in e.logs[0][1] and Limited("soon").wait == 0
