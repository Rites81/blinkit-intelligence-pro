import pytest

from blinkit_intel.core.validation import (calc_discount, extract_quantity, normalize_quantity, parse_keywords,
                                           parse_pins, parse_price, read_tabular_file, split_entries, validate_pin)


@pytest.mark.parametrize("pin,ok", [("110001", True), ("560034", True), ("012345", False), ("11000", False),
                                    ("1100011", False), ("11000a", False), ("", False), ("900001", False)])
def test_validate_pin(pin, ok):
    assert validate_pin(pin)[0] is ok


def test_split_entries_mixed_separators():
    assert split_entries("110001, 400001\n560001;\t600001\r\n") == ["110001", "400001", "560001", "600001"]


def test_parse_pins_duplicates_and_invalid():
    r = parse_pins(["110001", "110001", "abc", "400001", "400001.0", "012345"])
    assert r.valid == ["110001", "400001"]
    assert r.duplicates == ["110001", "400001"]
    assert [v for v, _ in r.invalid] == ["abc", "012345"]


def test_parse_keywords_case_insensitive_duplicates():
    r = parse_keywords(["Digital BP Machine", "digital  bp machine", "Cervical Collar", "!!!", ""])
    assert r.valid == ["Digital BP Machine", "Cervical Collar"]
    assert r.duplicates == ["digital bp machine"]
    assert len(r.invalid) == 1


@pytest.mark.parametrize("raw,val", [("₹1,699", 1699.0), ("Rs. 45.50", 45.5), (45, 45.0), ("₹0", None),
                                     (None, None), ("free", None), (True, None), (-5, None)])
def test_parse_price(raw, val):
    assert parse_price(raw) == val


def test_discount_formula():
    assert calc_discount(2198, 1699) == pytest.approx(22.7, abs=0.01)
    assert calc_discount(100, 100) == 0.0


@pytest.mark.parametrize("mrp,price", [(None, 10), (10, None), (0, 10), (10, 0), ("x", 5)])
def test_discount_safe_on_missing_or_zero(mrp, price):
    assert calc_discount(mrp, price) is None


def test_discount_price_above_mrp_is_zero():
    assert calc_discount(100, 120) == 0.0


def test_quantity_normalisation():
    assert normalize_quantity("1 Kg") == normalize_quantity("1000 g") == "1000g"
    assert normalize_quantity("500 ML") == "500ml"
    assert normalize_quantity("2 x 500 ml") == "1000ml"
    assert normalize_quantity("1 pc") == normalize_quantity("1 unit") == "1pc"
    assert extract_quantity("Amul Butter 500 g pack") == "500 g"


def test_read_csv_with_header_and_injection(tmp_path):
    f = tmp_path / "pins.csv"
    f.write_text("PIN Code,City\n110001,Delhi\n=cmd|' /C calc'!A0,x\n400001,Mumbai\n", encoding="utf-8")
    assert read_tabular_file(f, "pin") == ["110001", "400001"]


def test_read_xlsx(tmp_path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Keyword"])
    ws.append(["Digital BP Machine"])
    ws.append(["Cervical Collar"])
    p = tmp_path / "k.xlsx"
    wb.save(p)
    assert read_tabular_file(p, "keyword") == ["Digital BP Machine", "Cervical Collar"]


def test_read_rejects_other_types(tmp_path):
    f = tmp_path / "x.exe"
    f.write_bytes(b"MZ")
    with pytest.raises(ValueError):
        read_tabular_file(f)
