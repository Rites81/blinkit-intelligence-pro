"""Decides whether a product title genuinely answers a search keyword.

A title matches when every *meaningful* word of the keyword is present (after synonyms, plurals, units and
small typos are normalised) and the title is not a different product merely named after it ("milk" / "Milk Bread").
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# Multi-word phrases collapsed to one token. Applied in order.
PHRASES = [
    (r"\bblood pressure\b", "bp"), (r"\bb\.? ?p\.?(?= |$)", "bp"),
    (r"\bsphygmomanometers?\b", "bp machine"), (r"\bglucometers?\b", "glucose machine"),
    (r"\b(blood )?(sugar|glucose) (machine|monitor|meter|testing machine)\b", "glucose machine"),
    (r"\bface ?wash(es)?\b", "facewash"), (r"\bhand ?wash(es)?\b", "handwash"), (r"\bbody ?wash(es)?\b", "bodywash"),
    (r"\bmilk ?shakes?\b", "milkshake"), (r"\bear ?(buds?|phones?|pods?)\b", "earphone"),
    (r"\bhead ?(phones?|sets?)\b", "headphone"), (r"\bpower ?banks?\b", "powerbank"),
    (r"\bwheat flour\b", "atta"), (r"\bgram flour\b", "besan"), (r"\bclarified butter\b", "ghee"),
    (r"\bcottage cheese\b", "paneer"), (r"\bsoft drinks?\b", "colddrink"), (r"\bcold drinks?\b", "colddrink"),
    (r"\bt[- ]?shirts?\b", "tshirt"), (r"\bsun ?screens?\b", "sunscreen"), (r"\bsun ?blocks?\b", "sunscreen"),
    (r"\bband[- ]?aids?\b", "bandage"), (r"\blady'?s? ?fingers?\b", "okra"),
    (r"\bice ?creams?\b", "icecream"), (r"\bpea ?nuts?\b", "peanut"), (r"\btooth ?paste\b", "toothpaste"),
    (r"\btooth ?brush(es)?\b", "toothbrush"),
]
WORDS = {
    "monitor": "machine", "device": "machine", "apparatus": "machine", "meter": "machine", "instrument": "machine",
    "curd": "dahi", "yogurt": "dahi", "yoghurt": "dahi", "turmeric": "haldi", "cumin": "jeera", "potato": "aloo",
    "onion": "pyaz", "tomato": "tamatar", "sugar": "sugar", "cheeni": "sugar", "salt": "salt", "namak": "salt",
    "rice": "rice", "chawal": "rice", "lentil": "dal", "daal": "dal", "dhal": "dal", "milk": "milk", "doodh": "milk",
    "bhindi": "okra", "brinjal": "eggplant", "baingan": "eggplant", "coriander": "dhaniya", "dhania": "dhaniya",
    "detergent": "detergent", "nappy": "diaper", "nappie": "diaper", "biscuit": "biscuit", "cookie": "biscuit",
    "cooky": "biscuit", "chocolate": "chocolate", "cocoa": "cocoa", "chilli": "chili", "chilly": "chili",
    "chile": "chili", "moisturiser": "moisturizer", "perfume": "perfume", "wafer": "chip", "crisp": "chip",
    "ltr": "l", "litre": "l", "liter": "l", "lt": "l", "gm": "g", "gram": "g", "gms": "g", "grm": "g",
    "kilo": "kg", "kilogram": "kg", "kgs": "kg", "mls": "ml", "pcs": "pc", "piece": "pc", "unit": "pc",
}
STOP = {"for", "with", "the", "of", "and", "in", "on", "to", "a", "an", "by", "online", "buy", "best", "new",
        "price", "near", "me", "s", "n"}
# Describe rather than identify: never required, because titles often omit them.
WEAK = {"digital", "automatic", "electronic", "machine", "kit", "product", "item", "pack", "combo", "set"}
# A title whose words after the match include one of these is a different product.
DERIVED = set("""bread biscuit cake rusk chocolate powder whitener creamer milkshake shake soap facewash bodywash handwash
lotion cream shampoo conditioner juice noodle pasta sauce chip namkeen snack bar candy toffee icecream kulfi pickle
flour cooker knife slicer box container bottle cup mug glass bowl jar tray holder stand rack cover case bag toy pillow
cushion maker grinder peeler cutter brush spray cleaner mask scrub serum gel oil vinegar syrup jam spread masala
seasoning mix premix paratha tikka pakoda roll sandwich burger pizza samosa vada poha sweet laddu barfi kheer
vermicelli cereal muesli granola perfume candle diffuser incense agarbatti cable adapter charger battery stabilizer
scented flavored tablet capsule supplement seed plant book sticker umbrella mat towel frother jug dispenser warmer
boiler opener stirrer strip cuff leash protein-bar""".split())
# keyword word -> words that, sitting directly before it, make a different product.
COMPOUND = {"butter": {"peanut", "body", "almond", "cocoa", "shea", "cashew", "lip"},
            "milk": {"coconut", "almond", "soy", "soya", "oat", "cleansing", "body", "condensed", "fermented"},
            "collar": {"dog", "cat", "pet", "puppy"}, "apple": {"custard", "pine"},
            "potato": {"sweet"}, "aloo": {"sweet"}, "cream": {"ice"}, "corn": {"pop"}, "paper": {"sand"}}
_CUT = re.compile(r"\b(?:for|with|by|from|enriched|infused|free|made)\b|[|+–]| - |,")
_UNIT = re.compile(r"(\d+(?:\.\d+)?)\s*(kilograms?|kgs?|kg|grams?|gms?|g|millilit(?:er|re)s?|ml|lit(?:er|re)s?|ltrs?|l)\b")


def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 4 and w.endswith(("shes", "ches", "xes", "sses", "oes")):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    return WORDS.get(w, w)


def tokens(text: str) -> list[str]:
    t = text.casefold().replace("’", "'").replace("&", " and ")
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    for pat, rep in PHRASES:
        t = re.sub(pat, rep, t)

    def unit(m: re.Match) -> str:  # 1 l == 1000 ml, 1 kg == 1000 g
        n, u = float(m[1]), m[2]
        if u.startswith("k"):
            n, u = n * 1000, "g"
        elif u.startswith("l"):
            n, u = n * 1000, "ml"
        else:
            u = "ml" if u.startswith("m") else "g"
        return f" {n:g}{u} "
    t = _UNIT.sub(unit, t)
    return [_stem(w) for w in re.findall(r"[^\W_]+", t)]


def _same(a: str, b: str) -> bool:
    if a == b:
        return True
    # Forgive small typos in longer words ("choclate").
    if min(len(a), len(b)) < 5 or a[0] != b[0] or abs(len(a) - len(b)) > 1 or not (a.isalpha() and b.isalpha()):
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.87


THRESHOLD = 70


def judge(keyword: str, title: str, unit: str = "", brand: str = "", negatives: tuple[str, ...] = ()) -> tuple[int, str]:
    """Return (score 0-100, reason). THRESHOLD and above is a genuine match."""
    full = tokens(f"{title} {unit} {brand}")
    for neg in negatives:
        words = tokens(neg)
        if words and all(w in full for w in words):
            return 0, f"Excluded word: {neg}"
    kw = [w for w in tokens(keyword) if w not in STOP]
    need = [w for w in kw if w not in WEAK] or kw
    if not need:
        return 100, "Keyword has no specific words"
    missing = [w for w in need if not any(_same(w, t) for t in full)]
    if missing:
        return round(60 * (1 - len(missing) / len(need))), f"Missing: {', '.join(missing)}"
    core = tokens(_CUT.split(re.sub(r"\(.*?\)|\[.*?\]", " ", title.casefold()))[0])
    named = [w for w in need if not re.match(r"\d", w)]
    hits = [i for i, t in enumerate(core) if any(_same(w, t) for w in named)]
    if named and not hits:
        head = tokens(re.split(r"\b(?:for|with|free)\b", title.casefold())[0])
        if any(_same(w, t) for w in named for t in head):
            return 75, "All words found, not in the main name"
        return 40, "Only mentioned as a use or feature"
    if hits:
        tail = core[hits[-1] + 1:]
        if "and" in tail:  # "Shampoo and Conditioner" is still a shampoo
            tail = tail[:tail.index("and")]
        other = next((t for t in tail if t in DERIVED and not any(_same(t, w) for w in kw)), None)
        if other:
            return 35, f"Different product: {other}"
        prev = core[hits[-1] - 1] if hits[-1] else ""
        if prev in COMPOUND.get(core[hits[-1]], ()) and not any(_same(prev, w) for w in kw):
            return 35, f"Different product: {prev} {core[hits[-1]]}"
    cover = sum(any(_same(w, t) for t in full) for w in kw) / len(kw)
    return round(85 + 15 * cover), "All words match" if cover == 1 else "All main words match"


def is_relevant(keyword: str, title: str, unit: str = "", brand: str = "") -> bool:
    return judge(keyword, title, unit, brand)[0] >= THRESHOLD
