"""Build blinkit_app/data/pins.json.gz from the India Post directory in the `indiapins` package."""
import bz2, collections, gzip, json, os, re, sys
import indiapins

src = os.path.join(os.path.dirname(indiapins.__file__), "pins.json.bz2")
rows = collections.defaultdict(list)
with bz2.open(src, "rt", encoding="utf8") as f:
    for line in f:
        if line.strip():
            r = json.loads(line)
            rows[r["Pincode"]].append(r)

RENAME = {"S.A.S Nagar": "Mohali", "Ahmadabad": "Ahmedabad", "Visakhapatanam": "Visakhapatnam",
          "Bengaluru Urban": "Bengaluru", "Gautam Buddha Nagar": "Noida", "Mumbai Suburban": "Mumbai",
          "Medchal Malkajgiri": "Hyderabad", "Kamrup Metro": "Guwahati", "Khordha": "Bhubaneswar",
          "Kanpur Nagar": "Kanpur", "Ntr": "Vijayawada", "Ernakulam": "Kochi"}

def office(name):
    n = re.sub(r"\s*\(.*?\)\s*$", "", name)
    n = re.sub(r"[\s.]*\b(B\.?\s?O|S\.?\s?O|H\.?\s?O|G\.?P\.?O)\.?$", "", n, flags=re.I)
    return n.strip(" .") or name

def point(r):
    try:
        la, lo = float(r["Latitude"]), float(r["Longitude"])
    except (TypeError, ValueError):
        return None
    return [round(la, 5), round(lo, 5)] if 6 < la < 38 and 68 < lo < 98 else None

def common(vals):
    vals = [v for v in vals if v]
    return collections.Counter(vals).most_common(1)[0][0] if vals else ""

out = {}
for pin, rs in sorted(rows.items()):
    rs.sort(key=lambda r: (r["DeliveryStatus"] != "Delivery", {"HO": 0, "PO": 1}.get(r["BranchType"], 2)))
    state = common(r["State"] for r in rs).title()
    district = common(r["District"] for r in rs)
    district = district if district == "S.A.S Nagar" else district.title()
    city = "New Delhi" if state == "Delhi" else RENAME.get(district, district)
    areas = list(dict.fromkeys(office(r["Name"]) for r in rs))[:4]
    pts = [p for p in map(point, rs) if p][:3]
    out[str(pin)] = [city, state, areas, pts, district.title()]
with gzip.open(sys.argv[1], "wt", encoding="utf8", compresslevel=9) as f:
    json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
print(len(out), "PINs", os.path.getsize(sys.argv[1]), "bytes;", len({(v[0], v[1]) for v in out.values()}), "cities;",
      sum(not v[0] for v in out.values()), "without city;", out["110001"], out["194101"], out["380001"])
