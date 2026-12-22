"""Shared fixtures. All data here is synthetic TEST data shaped like Blinkit's responses;
it is used only to exercise parsing/logic and never shipped as real results."""
import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from blinkit_intel.config import Settings  # noqa: E402
from blinkit_intel.core.models import LocationInfo, RawProduct, Serviceability  # noqa: E402
from blinkit_intel.db import Database  # noqa: E402
from blinkit_intel.integration.blinkit import AccessRestricted, LocationCheck, SearchResult, TemporaryError  # noqa: E402


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    yield d
    d.close()


@pytest.fixture
def fast_settings():
    # NOT clamped: tests run with zero delays
    return Settings(concurrency=1, request_delay_sec=0.0, retry_attempts=2, backoff_base_sec=0.01,
                    page_timeout_sec=5, relevance_threshold=55.0, headless=True)


class FakeResolver:
    def __init__(self, invalid=()):
        self.invalid = set(invalid)

    def resolve(self, pin, refresh=False):
        if pin in self.invalid:
            return LocationInfo(pin=pin, postal_valid=False, source="test: no records")
        return LocationInfo(pin=pin, city="Test City", district="Test District", state="Test State",
                            area=f"Area {pin}", postal_valid=True, source="test")


def bp(name="Test Digital Blood Pressure Monitor", price=1699.0, mrp=2198.0, stock=True, pid="1", eta="12 mins"):
    return RawProduct(name=name, selling_price=price, mrp=mrp, quantity="1 pc", in_stock=stock, product_id=pid,
                      delivery_eta=eta, brand="TestBrand")


class FakeClient:
    """Scriptable stand-in for BlinkitClient (same async interface)."""
    script_location: dict = {}
    script_search: dict = {}
    calls: list = []
    started = 0

    def __init__(self, **kw):
        self.kw = kw

    async def start(self):
        FakeClient.started += 1

    async def close(self):
        pass

    async def new_page(self):
        class Ctx:
            async def close(self_inner):
                pass
        return Ctx(), object()

    async def set_location(self, page, loc):
        v = self.script_location.get(loc.pin, Serviceability.SERVICEABLE)
        if isinstance(v, list):
            v = v.pop(0) if len(v) > 1 else v[0]
        if isinstance(v, Exception):
            raise v
        return LocationCheck(v, "test", "10 mins")

    async def search(self, page, keyword, pin=""):
        FakeClient.calls.append((pin, keyword))
        await asyncio.sleep(0)
        v = self.script_search.get((pin, keyword), [])
        if callable(v):
            v = v()
        if isinstance(v, list) and v and isinstance(v[0], Exception):
            e = v.pop(0)
            raise e
        if isinstance(v, Exception):
            raise v
        return SearchResult(list(v), not v, 1, len(v))


@pytest.fixture
def fake_client():
    FakeClient.script_location = {}
    FakeClient.script_search = {}
    FakeClient.calls = []
    FakeClient.started = 0
    return FakeClient
