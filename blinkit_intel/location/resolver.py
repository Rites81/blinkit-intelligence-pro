"""Location Intelligence: postal PIN resolution and city -> PIN lookup.

Data sources, in order:
 1. Local postal directory imported from India Post's "All India Pincode Directory"
    (Open Government Data, data.gov.in). Import via Settings or PIN Code Intelligence.
 2. Local cache (locations table) of earlier lookups.
 3. Public postal lookup API api.postalpincode.in (optional, can be disabled).

Postal validity is independent of Blinkit serviceability: a valid postal PIN may still be
unserviceable on Blinkit. Network failures are reported as "unknown", never as invalid.
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

from ..core.models import LocationInfo
from ..core.validation import validate_pin
from ..db.database import Database

POSTAL_API = "https://api.postalpincode.in"

# Header aliases across the different releases of the data.gov.in directory CSV.
COLS = {
    "pin": ["pincode", "pin code", "pin"],
    "office": ["officename", "office name", "office"],
    "office_type": ["officetype", "office type"],
    "taluk": ["taluk", "taluka", "subdistname", "sub-district"],
    "district": ["districtname", "district", "district name"],
    "state": ["statename", "state", "state name"],
}


def _pick(header: list[str], names: list[str]) -> int:
    h = [x.strip().lower() for x in header]
    for n in names:
        if n in h:
            return h.index(n)
    return -1


def import_postal_directory(db: Database, csv_path: str | Path, progress: Optional[Callable[[int], None]] = None) -> int:
    """Import the India Post directory CSV into the local postal table. Returns row count."""
    p = Path(csv_path)
    raw = p.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    reader = csv.reader(io.StringIO(text or ""))
    header = next(reader, [])
    idx = {k: _pick(header, v) for k, v in COLS.items()}
    if idx["pin"] < 0 or idx["office"] < 0 or idx["district"] < 0 or idx["state"] < 0:
        raise ValueError("CSV does not look like the India Post pincode directory "
                         "(needs pincode, officename, district and state columns)")
    rows = []
    for r in reader:
        def g(k):
            i = idx[k]
            return r[i].strip() if 0 <= i < len(r) else ""
        pin = g("pin").split(".")[0]
        if not validate_pin(pin)[0]:
            continue
        district = g("district").title()
        rows.append((pin, g("office").title(), g("office_type"), g("taluk").title(), district,
                     g("state").title(), district))
        if progress and len(rows) % 20000 == 0:
            progress(len(rows))
    if not rows:
        raise ValueError("No valid rows found in the file")
    with db.tx() as c:
        c.execute("DELETE FROM postal_directory")
        c.executemany("INSERT INTO postal_directory(pin,office,office_type,taluk,district,state,city) VALUES(?,?,?,?,?,?,?)", rows)
    return len(rows)


class LocationResolver:
    def __init__(self, db: Database, use_api: bool = True, timeout: float = 10.0, session=None):
        self.db = db
        self.use_api = use_api
        self.timeout = timeout
        self._session = session

    def _http(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
            self._session.headers["User-Agent"] = "BlinkitIntelligencePro/1.0 (postal lookup)"
        return self._session

    def directory_size(self) -> int:
        r = self.db.one("SELECT COUNT(*) n FROM postal_directory")
        return r["n"] if r else 0

    # ------------------------------------------------------------ PIN -> location
    def resolve(self, pin: str, refresh: bool = False) -> LocationInfo:
        ok, why = validate_pin(pin)
        if not ok:
            return LocationInfo(pin=pin, postal_valid=False, source=f"format: {why}")

        rows = self.db.q("SELECT * FROM postal_directory WHERE pin=?", (pin,))
        if rows:
            info = self._from_offices(pin, [dict(r) for r in rows], "India Post directory (local)")
            self._cache(info)
            return info

        cached = self.db.location(pin)
        if cached and not refresh and cached["postal_valid"] is not None:
            return LocationInfo(pin=pin, city=cached["city"], district=cached["district"], state=cached["state"],
                                area=cached["area"], localities=json.loads(cached["localities_json"] or "[]"),
                                postal_valid=bool(cached["postal_valid"]), source=cached["source"] + " (cached)")

        if self.use_api:
            info = self._from_api(pin)
            if info.postal_valid is not None:
                self._cache(info)
            return info
        return LocationInfo(pin=pin, postal_valid=None, source="no postal data available (import directory or enable API)")

    def _from_offices(self, pin: str, offices: list[dict], source: str) -> LocationInfo:
        # Prefer delivery head/sub offices for the display area.
        offices_sorted = sorted(offices, key=lambda o: {"H.O": 0, "HO": 0, "S.O": 1, "SO": 1}.get(o.get("office_type", ""), 2))
        names = [o["office"].replace(" S.O", "").replace(" B.O", "").replace(" H.O", "").strip() for o in offices_sorted]
        district = Counter(o["district"] for o in offices).most_common(1)[0][0]
        state = Counter(o["state"] for o in offices).most_common(1)[0][0]
        taluk = Counter(o.get("taluk") or "" for o in offices).most_common(1)[0][0]
        city = taluk if taluk and taluk.lower() not in ("na", "") else district
        return LocationInfo(pin=pin, city=city, district=district, state=state, area=names[0] if names else "",
                            localities=names, postal_valid=True, source=source)

    def _from_api(self, pin: str) -> LocationInfo:
        try:
            r = self._http().get(f"{POSTAL_API}/pincode/{pin}", timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # network/HTTP failure -> unknown, never invalid
            return LocationInfo(pin=pin, postal_valid=None, source=f"postal API unreachable: {type(e).__name__}")
        if not isinstance(data, list) or not data:
            return LocationInfo(pin=pin, postal_valid=None, source="postal API: unexpected response")
        d = data[0]
        if d.get("Status") == "Success" and d.get("PostOffice"):
            offices = [{"office": po.get("Name", ""), "office_type": po.get("BranchType", ""),
                        "taluk": po.get("Block", "") if po.get("Block") not in (None, "NA") else "",
                        "district": po.get("District", ""), "state": po.get("State", "")} for po in d["PostOffice"]]
            return self._from_offices(pin, offices, "api.postalpincode.in")
        if d.get("Status") in ("Error", "404") and "no records" in str(d.get("Message", "")).lower():
            return LocationInfo(pin=pin, postal_valid=False, source="api.postalpincode.in: no records found")
        return LocationInfo(pin=pin, postal_valid=None, source=f"postal API: {d.get('Message', 'unknown')}")

    def _cache(self, info: LocationInfo):
        self.db.save_location(info.pin, info.city, info.district, info.state, info.area, info.localities,
                              info.postal_valid, info.source)

    # ------------------------------------------------------------ city -> PINs
    def cities(self) -> list[tuple[str, str]]:
        """(district, state) pairs available in the local directory."""
        return [(r["district"], r["state"]) for r in
                self.db.q("SELECT DISTINCT district, state FROM postal_directory ORDER BY district")]

    def pins_for_city(self, city: str) -> list[dict]:
        """All PIN codes whose district, taluk or office name matches the city.

        Each row: pin, area (post office names), district, state, city.
        Uses the local directory; falls back to the postal API's post-office search.
        """
        c = city.strip()
        if not c:
            return []
        rows = self.db.q(
            "SELECT pin, GROUP_CONCAT(office, ', ') offices, district, state, taluk FROM postal_directory "
            "WHERE lower(district)=lower(?) OR lower(taluk)=lower(?) OR lower(district) LIKE lower(?) "
            "GROUP BY pin ORDER BY pin", (c, c, f"%{c}%"))
        if rows:
            return [{"pin": r["pin"], "area": r["offices"], "district": r["district"], "state": r["state"],
                     "city": c.title()} for r in rows]
        if not self.use_api:
            return []
        try:
            r = self._http().get(f"{POSTAL_API}/postoffice/{c}", timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
        except Exception:
            return []
        out: dict[str, dict] = {}
        for d in data or []:
            for po in d.get("PostOffice") or []:
                if c.lower() not in (po.get("District", "") + " " + po.get("Block", "") + " " + po.get("Name", "")).lower():
                    continue
                pin = str(po.get("Pincode", ""))
                if not validate_pin(pin)[0]:
                    continue
                e = out.setdefault(pin, {"pin": pin, "area": [], "district": po.get("District", ""),
                                         "state": po.get("State", ""), "city": c.title()})
                e["area"].append(po.get("Name", ""))
        return [{**v, "area": ", ".join(v["area"])} for v in sorted(out.values(), key=lambda x: x["pin"])]
