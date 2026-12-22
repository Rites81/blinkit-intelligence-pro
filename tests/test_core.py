import pytest
from openpyxl import load_workbook

from blinkit_app import pincodes
from blinkit_app.export import save_report
from blinkit_app.models import *
from blinkit_app.relevance import is_relevant

YES = [("cervical collar", "Tynor Soft Cervical Collar with Support (Medium)"),
       ("cervical collar", "Tata 1mg Cervical Collar for Neck Pain & Disc Support"),
       ("cervical collar", "Hansaplast Active Cervical Collar"),
       ("digital bp machine", "Tata 1mg Clinically Validated Digital Blood Pressure Monitor"),
       ("digital bp machine", "Dr. Morepen BP-15 Blood Pressure Monitor"),
       ("milk", "Mother Dairy Cow Milk"), ("milk", "Provilac 25g High Protein Milk (Lactose-Free)"),
       ("milk", "Amul Buffalo Milk (90 Days Shelf Life)"), ("milk", "Amul Slim 'n' Trim Skimmed Milk (Zero Cholesterol)"),
       ("butter", "Amul Salted Butter"), ("peanut butter", "Pintola All Natural Peanut Butter"),
       ("choclate", "Cadbury Dairy Milk Chocolate"), ("wheat flour", "Aashirvaad Shudh Chakki Atta"),
       ("eggs", "Eggoz Nutrition Brown Egg"), ("tomatoes", "Hybrid Tomato"), ("curd", "Amul Masti Dahi"),
       ("face wash", "Himalaya Purifying Neem Facewash"), ("shampoo", "Dove Shampoo & Conditioner Combo"),
       ("bread", "Harvest Gold Milk Bread"), ("dog collar", "Trixie Dog Collar")]
NO = [("cervical collar", "Dr Trust Soft Cervical Pillow with Support (Small)"),
      ("cervical collar", "Heads Up For Tails Dog Collar"), ("cervical collar", "Tynor Knee Support Cap (Beige)"),
      ("digital bp machine", "HashWOW Mini Finger Ring Digital Counter (Red)"),
      ("digital bp machine", "Kapiva BP Xpert Juice"), ("digital bp machine", "Omron MC-246 Digital Thermometer"),
      ("digital bp machine", "Dr Trust Balance Digital Weighing Machine"), ("digital bp machine", "Telma 40mg Tablets"),
      ("milk", "Harvest Gold Milk Bread"), ("milk", "Amul Whole Milk Powder"), ("milk", "Yakult Probiotic Drink"),
      ("milk", "Nestle Milkmaid Mini Sweetened Liquid Condensed"), ("milk", "Nestle Milkmaid Partly Skimmed Sweetened Condensed Milk"), ("butter", "Pintola Peanut Butter"),
      ("butter", "Britannia Good Day Butter Cookies"), ("rice", "Prestige Rice Cooker"), ("apple", "Real Apple Juice")]


@pytest.mark.parametrize("kw,title", YES)
def test_relevant(kw, title): assert is_relevant(kw, title)


@pytest.mark.parametrize("kw,title", NO)
def test_irrelevant(kw, title): assert not is_relevant(kw, title)


def test_size_keyword():
    assert is_relevant("amul milk 1l", "Amul Gold Milk", "1 ltr") and not is_relevant("amul milk 1l", "Amul Gold Milk", "500 ml")


def test_parse():
    assert parse_keywords("milk, Milk\n digital  bp machine,,") == ["milk", "digital bp machine"]
    assert parse_pins("110001,560001\n011111 12345 abc 110001") == (["110001", "560001"], ["011111", "12345", "abc"])


def test_pins():
    i = pincodes.lookup("110001"); assert i.city == "New Delhi" and i.area
    assert pincodes.lookup("999999") is None
    c = pincodes.cities(); assert list(c)[0].startswith("New Delhi") and "110001" in list(c.values())[0]
    for city in pincodes.MAJOR: assert any(k.startswith(city + ",") for k in c), city


def test_export(tmp_path):
    recs = [Record("110001", "New Delhi", "CP", "milk", "=Evil(1) Milk", "1 L", 100.0, 75.0, discount_fraction(100, 75), "10 MINS"),
            Record("799250", "X", "Y", "milk", "Not serviceable", status=UNSERVICEABLE)]
    p = save_report(recs, tmp_path / "r.xlsx", [], {"Result": "Completed"})
    ws = load_workbook(p).worksheets[0]
    assert [c.value for c in ws[1]] == COLUMNS and len(COLUMNS) == 13
    assert ws["F2"].data_type == "s" and ws["J2"].value == .25 and "%" in ws["J2"].number_format and "₹" in ws["H2"].number_format
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:M3" and ws["B2"].value == 110001
    assert ws["L2"].fill.fgColor.rgb != ws["L3"].fill.fgColor.rgb
