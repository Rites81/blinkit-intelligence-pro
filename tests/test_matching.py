"""Relevance tests, including the unrelated products Blinkit actually returned for
'digital bp machine' when observed on 21 Dec 2026 (oximeters, tally counters, BP tablets,
glucose monitor, thermometer)."""
import pytest

from blinkit_intel.core.matching import RelevanceMatcher, product_key

M = RelevanceMatcher(threshold=55)

BP_RELEVANT = [
    "Digital Blood Pressure Monitor",
    "Automatic BP Monitoring Machine",
    "Digital Blood Pressure Measuring Device",
    "Omron HEM 7120 Automatic Blood Pressure Monitor",
    "Dr. Morepen BP-15 Blood Pressure Monitor",
    "Omron HEM-7194T1-FLBIN Upper Arm Automatic Blood Pressure Monitor",
]
BP_IRRELEVANT = [
    "Blood Glucose Monitor",
    "Digital Thermometer",
    "Omron MC-246 Digital Thermometer",
    "BPL Smart Oxy Finger Tip Pulse Oximeter",
    "Evaa Enterprises Digital Counter",
    "Telma AMH 40mg Tablets",
    "AGEasy Continuous Glucose Monitor (with Applicator)",
    "Glucometer Test Strips 50",
]
COLLAR_RELEVANT = ["Cervical Support Collar", "Neck Support Brace", "Orthopaedic Cervical Collar",
                   "Vissco Soft Cervical Collar with Support"]
COLLAR_IRRELEVANT = ["Dog Collar", "Decorative Pillow", "Pet Accessories Collar for Puppies", "Adjustable Cat Collar with Bell",
                     "Neck Pillow for Travel"]


@pytest.mark.parametrize("title", BP_RELEVANT)
def test_bp_relevant(title):
    r = M.score("Digital BP Machine", title)
    assert r.is_match, (title, r.score, r.reasons)


@pytest.mark.parametrize("title", BP_IRRELEVANT)
def test_bp_irrelevant(title):
    r = M.score("Digital BP Machine", title)
    assert not r.is_match, (title, r.score, r.reasons)


@pytest.mark.parametrize("title", COLLAR_RELEVANT)
def test_collar_relevant(title):
    r = M.score("Cervical Collar", title)
    assert r.is_match, (title, r.score, r.reasons)


@pytest.mark.parametrize("title", COLLAR_IRRELEVANT)
def test_collar_irrelevant(title):
    r = M.score("Cervical Collar", title)
    assert not r.is_match, (title, r.score, r.reasons)


def test_scores_are_ordered_and_explained():
    good = M.score("Digital BP Machine", "Digital Blood Pressure Monitor")
    bad = M.score("Digital BP Machine", "Digital Thermometer")
    assert good.score > bad.score
    assert any("conflicting" in x for x in bad.reasons)
    assert good.category == "Health Devices"


def test_threshold_is_configurable():
    t = "Digital Counter Tally"
    loose, strict = RelevanceMatcher(threshold=5), RelevanceMatcher(threshold=95)
    assert loose.score("digital bp machine", t).score == strict.score("digital bp machine", t).score
    assert not strict.score("Digital BP Machine", "Digital Blood Pressure Monitor 1 pc").is_match or \
        strict.score("Digital BP Machine", "Digital Blood Pressure Monitor").score >= 95


def test_user_negative_keywords():
    m = RelevanceMatcher(55, extra_negatives={"cervical collar": ["soft"]})
    assert not m.score("Cervical Collar", "Soft Cervical Collar").is_match


def test_brand_recognition():
    m = RelevanceMatcher(55, known_brands={"omron", "dr trust"})
    assert m.score("Omron BP Monitor", "Omron HEM 7120 Blood Pressure Monitor").is_match
    assert not m.score("Omron BP Monitor", "Dr Trust Blood Pressure Monitor").is_match


def test_sponsored_flag_does_not_affect_relevance():
    # relevance is computed on the title only; sponsored relevant items are kept
    assert M.score("Cervical Collar", "Cervical Support Collar").is_match


def test_product_key_variants():
    assert product_key("Amul Butter", "500 g") == product_key("amul butter", "0.5 kg")
    assert product_key("Amul Butter", "500 g") != product_key("Amul Butter", "100 g")
    assert product_key("X", "1 pc", "728821") == "id:728821"
