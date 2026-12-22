from blinkit_intel.core.classification import classify
from blinkit_intel.core.models import Availability, Serviceability, TechState
from blinkit_intel.integration import parser


def snippet(pid, name, price, mrp, inventory=3, sold_out=False, state="available", tracking=None):
    """Synthetic snippet with the field layout observed on blinkit.com search responses."""
    return {"widget_type": "product_card_snippet_type_2", "tracking": tracking or {},
            "data": {"name": {"text": name}, "variant": {"text": "1 pc"}, "normal_price": {"text": f"₹{price:,}"},
                     "mrp": {"text": f"₹{mrp:,}"}, "inventory": inventory, "is_sold_out": sold_out,
                     "product_state": state, "product_id": pid, "brand_name": {"text": "TestBrand"},
                     "image": {"url": "https://example.invalid/img.png"},
                     "atc_action": {"add_to_cart": {"cart_item": {"product_id": int(pid), "price": price, "mrp": mrp,
                                                                  "unit": "1 pc", "inventory": inventory, "brand": "TestBrand"}}}}}


PAYLOAD = {"is_success": True, "response": {"snippets": [
    {"widget_type": "image_text_vr_type_header", "data": {"title": {"text": "Showing results"}}},
    snippet("101", "Test Digital Blood Pressure Monitor", 1699, 2198),
    snippet("102", "Test Thermometer", 232, 266, inventory=0, sold_out=True, state="out_of_stock"),
    snippet("103", "Test Sponsored Cervical Collar", 499, 999, tracking={"impression_map": {"is_ad": True}}),
]}}


def test_parse_search_json():
    ps = parser.parse_search_json(PAYLOAD)
    assert [p.product_id for p in ps] == ["101", "102", "103"]
    a = ps[0]
    assert (a.selling_price, a.mrp, a.quantity, a.in_stock, a.brand) == (1699.0, 2198.0, "1 pc", True, "TestBrand")
    assert a.url.endswith("/prid/101")
    assert ps[1].in_stock is False
    assert ps[2].sponsored is True and ps[0].sponsored is False


def test_parse_unknown_shape_walks_tree():
    nested = {"foo": {"bar": [snippet("9", "Nested Item", 10, 12)["data"]]}}
    assert parser.parse_search_json(nested)[0].product_id == "9"


def test_parse_card_text_in_and_out_of_stock():
    a = parser.parse_card_text("101", "22% OFF\n26 MINS\nTest Digital BP Monitor\n1 pc\n₹1,699\n₹2,198\nADD")
    assert (a.name, a.quantity, a.selling_price, a.mrp, a.in_stock, a.delivery_eta) == \
        ("Test Digital BP Monitor", "1 pc", 1699.0, 2198.0, True, "26 MINS")
    b = parser.parse_card_text("102", "12% OFF\nComing Soon\n26 MINS\nTest Thermometer\n1 pc\n₹232\n₹266")
    assert b.in_stock is False
    c = parser.parse_card_text("103", "8 MINS\nTest Tablets\n15 tabs\n₹343\nADD")
    assert c.mrp == c.selling_price == 343.0


def test_merge_prefers_api_and_takes_dom_eta():
    api = parser.parse_search_json(PAYLOAD)
    dom = [parser.parse_card_text("101", "26 MINS\nTest Digital Blood Pressure Monitor\n1 pc\n₹1,699\n₹2,198\nADD"),
           parser.parse_card_text("555", "8 MINS\nDOM Only Item\n1 pc\n₹10\nADD")]
    merged = parser.merge_products(api + api, dom)  # duplicates from repeated responses
    assert [p.product_id for p in merged] == ["101", "102", "103", "555"]
    assert merged[0].delivery_eta == "26 mins"


def test_eta_helpers():
    assert parser.header_eta("Delivery in 9 minutes\n110001, ...") == "9 mins"
    assert parser.eta_minutes("26 mins") == 26 and parser.eta_minutes("2 hrs") == 120 and parser.eta_minutes("") is None


def test_suggestion_ranking_rejects_other_state():
    # Blinkit really suggested "110001 Sector-29, Rohtak, Haryana" for a Delhi PIN.
    good = parser.suggestion_matches("110001", "110001 | Mahadev Road, Sansad Marg Area, New Delhi, Delhi, India", "New Delhi", "Delhi")
    bad = parser.suggestion_matches("110001", "110001 | Sector-29, Rohtak, Haryana, India", "New Delhi", "Delhi")
    assert good > 0 >= bad


def test_unserviceable_and_block_text():
    assert parser.UNSERVICEABLE_RE.search("Oops! Blinkit is not available at this location at the moment.")
    assert parser.BLOCK_RE.search("Please verify you are human")
    assert not parser.UNSERVICEABLE_RE.search("Delivery in 9 minutes")


# ---------------------------------------------------------------- classification
def test_four_state_classification():
    S = Serviceability
    assert classify(S.SERVICEABLE, [True, False]) == (Availability.IN_STOCK, None)
    assert classify(S.SERVICEABLE, [False, False]) == (Availability.OUT_OF_STOCK, None)
    assert classify(S.SERVICEABLE, []) == (Availability.PRODUCT_UNAVAILABLE, None)
    assert classify(S.UNSERVICEABLE, [True]) == (Availability.UNSERVICEABLE, None)


def test_technical_errors_never_become_business_states():
    S = Serviceability
    assert classify(S.TEMP_ERROR, []) == (None, TechState.TEMP_ERROR)
    assert classify(S.VERIFICATION_FAILED, []) == (None, TechState.VERIFICATION_PENDING)
    assert classify(S.INVALID_PIN, []) == (None, TechState.INVALID_PIN)
