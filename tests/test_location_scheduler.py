from datetime import datetime, timedelta

import pytest

from blinkit_intel.location.resolver import LocationResolver, import_postal_directory
from blinkit_intel.scheduler import scheduler as sch


class Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self._d


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.headers = routes, {}

    def get(self, url, timeout=None):
        for k, v in self.routes.items():
            if url.endswith(k):
                if isinstance(v, Exception):
                    raise v
                return Resp(v)
        raise ConnectionError("offline")


API_OK = [{"Status": "Success", "Message": "Number of pincode(s) found:2", "PostOffice": [
    {"Name": "Connaught Place", "BranchType": "Sub Post Office", "Block": "New Delhi", "District": "Central Delhi", "State": "Delhi"},
    {"Name": "Janpath", "BranchType": "Sub Post Office", "Block": "New Delhi", "District": "Central Delhi", "State": "Delhi"}]}]
API_NONE = [{"Status": "Error", "Message": "No records found", "PostOffice": None}]


def test_resolve_via_api_and_cache(db):
    r = LocationResolver(db, session=FakeHttp({"/pincode/110001": API_OK}))
    info = r.resolve("110001")
    assert info.postal_valid and info.state == "Delhi" and info.district == "Central Delhi"
    assert info.area == "Connaught Place" and "Janpath" in info.localities
    # cached afterwards even when offline
    r2 = LocationResolver(db, session=FakeHttp({}))
    assert r2.resolve("110001").state == "Delhi"


def test_api_no_records_is_invalid(db):
    assert LocationResolver(db, session=FakeHttp({"/pincode/799999": API_NONE})).resolve("799999").postal_valid is False


def test_network_failure_is_unknown_not_invalid(db):
    info = LocationResolver(db, session=FakeHttp({})).resolve("560001")
    assert info.postal_valid is None and "unreachable" in info.source


def test_bad_format_invalid_without_network(db):
    assert LocationResolver(db, session=FakeHttp({})).resolve("12345").postal_valid is False


def test_directory_import_and_city_lookup(db, tmp_path):
    f = tmp_path / "dir.csv"
    f.write_text("circlename,regionname,divisionname,officename,pincode,officetype,delivery,district,statename\n"
                 "Delhi Circle,Delhi,New Delhi Central,Connaught Place S.O,110001,S.O,Delivery,NEW DELHI,DELHI\n"
                 "Delhi Circle,Delhi,New Delhi Central,Baroda House S.O,110001,S.O,Delivery,NEW DELHI,DELHI\n"
                 "Delhi Circle,Delhi,New Delhi Central,Sansad Marg H.O,110002,H.O,Delivery,NEW DELHI,DELHI\n"
                 "Maharashtra,Mumbai,Mumbai GPO,Mumbai G.P.O.,400001,H.O,Delivery,MUMBAI,MAHARASHTRA\n"
                 "bad,row,x,y,0123,z,z,z,z\n", encoding="utf-8")
    assert import_postal_directory(db, f) == 4
    r = LocationResolver(db, use_api=False)
    info = r.resolve("110001")
    assert info.postal_valid and info.state == "Delhi" and info.city == "New Delhi"
    pins = r.pins_for_city("New Delhi")
    assert [p["pin"] for p in pins] == ["110001", "110002"]
    assert "Connaught Place" in pins[0]["area"]
    assert r.resolve("400001").district == "Mumbai"


def test_directory_import_rejects_wrong_file(db, tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        import_postal_directory(db, f)


def test_scheduler_due_and_mark(db):
    pid = db.ensure_default_project()
    t0 = datetime(2026, 12, 21, 10, 0)
    sid = sch.save_schedule(db, pid, "Every 3 hours", start=t0)
    assert [j["id"] for j in sch.due_jobs(db, t0 - timedelta(minutes=1))] == []
    jobs = sch.due_jobs(db, t0)
    assert len(jobs) == 1
    sch.mark_ran(db, jobs[0]["id"], None, now=t0)
    assert sch.due_jobs(db, t0 + timedelta(hours=2)) == []
    assert len(sch.due_jobs(db, t0 + timedelta(hours=3))) == 1
    sch.set_enabled(db, pid, False)
    assert sch.due_jobs(db, t0 + timedelta(days=9)) == []


def test_scheduler_minimum_interval(db):
    pid = db.ensure_default_project()
    with pytest.raises(ValueError):
        sch.save_schedule(db, pid, "Custom", minutes=5)
    sch.save_schedule(db, pid, "Custom", minutes=90)
    assert db.one("SELECT label FROM schedules")["label"] == "Every 90 minutes"
