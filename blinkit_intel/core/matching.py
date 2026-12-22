"""Product relevance & matching engine.

Scores how well a product title matches the search intent (0-100) using:
  * keyword normalisation (lower-case, punctuation, plural stripping, abbreviations)
  * synonym expansion (BP -> blood pressure, collar -> brace/support ...)
  * concept/category detection with negative concepts (glucose monitor is NOT a BP monitor)
  * negative keywords (dog collar is never a cervical collar)
  * token coverage and fuzzy title similarity (difflib)

It is deterministic and explainable: every score comes with reasons.
Users can override any decision in the UI (stored in match_decisions).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

STOPWORDS = {"the", "a", "an", "for", "of", "with", "and", "&", "in", "on", "to", "by", "set", "pack",
             "new", "best", "combo", "free", "x"}

# Abbreviations / equivalents expanded during normalisation (phrase -> phrase).
ABBREVIATIONS = {
    r"\bbp\b": "blood pressure",
    r"\bb\.p\.?\b": "blood pressure",
    r"\bspo2\b": "oxygen saturation",
    r"\bortho\b": "orthopaedic",
    r"\borthopedic\b": "orthopaedic",
    r"\bsanitizer\b": "sanitiser",
    r"\bcolour\b": "color",
    r"\btooth paste\b": "toothpaste",
    r"\bface wash\b": "facewash",
    r"\bhand wash\b": "handwash",
    r"\bltr\b": "l",
}

# Word-level synonyms (canonical form on the right).
SYNONYMS = {
    "monitor": "monitor", "machine": "monitor", "device": "monitor", "meter": "monitor",
    "apparatus": "monitor", "measuring": "measure", "measurement": "measure", "monitoring": "monitor",
    "automatic": "digital", "electronic": "digital", "auto": "digital",
    "brace": "collar", "belt": "belt", "support": "support",
    "neck": "cervical", "cervical": "cervical",
    "sphygmomanometer": "blood pressure monitor",
    "glucometer": "glucose", "sugar": "glucose",
    "curd": "dahi", "dahi": "dahi", "yoghurt": "yogurt",
    "atta": "flour", "flour": "flour",
    "chilli": "chili", "chillies": "chili",
    "detergent": "detergent", "washing": "wash",
}

# Concept rules. A query that triggers a concept requires the product to share it;
# a product showing a conflicting concept is penalised heavily.
@dataclass
class Concept:
    name: str
    category: str
    triggers: list[str]                       # phrases (after normalisation) that indicate concept
    conflicts: list[str] = field(default_factory=list)  # phrases indicating a different product


CONCEPTS: list[Concept] = [
    Concept("bp_monitor", "Health Devices",
            ["blood pressure", "bp monitor", "sphygmomanometer", "blood pressure monitor"],
            ["glucose", "thermometer", "oximeter", "oxygen saturation", "nebuliser", "nebulizer",
             "weighing scale", "test strip", "strips", "lancet", "pregnancy"]),
    Concept("glucose_monitor", "Health Devices", ["glucose", "glucometer"],
            ["blood pressure", "thermometer", "oximeter"]),
    Concept("thermometer", "Health Devices", ["thermometer"], ["blood pressure", "glucose", "oximeter"]),
    Concept("oximeter", "Health Devices", ["oximeter", "oxygen saturation"], ["blood pressure", "glucose", "thermometer"]),
    Concept("cervical_collar", "Orthopaedic Supports",
            ["cervical collar", "cervical", "neck collar", "neck brace", "cervical support"],
            ["dog", "cat", "pet", "puppy", "leash", "pillow cover", "decorative", "cushion cover", "shirt",
             "kurta", "necklace", "neck pillow", "travel pillow", "collar stay"]),
    Concept("pet", "Pet Supplies", ["dog", "cat", "pet", "puppy", "kitten"], []),
    Concept("knee_support", "Orthopaedic Supports", ["knee cap", "knee support", "knee brace"], ["pet", "dog"]),
    Concept("diaper", "Baby Care", ["diaper", "diapers", "nappy"], ["adult", "pet"]),
]

# Words that, when they appear in a product but not in the query, signal accessory/unrelated items.
GLOBAL_NEGATIVES = ["cover", "case", "stand", "holder", "sticker", "toy", "keychain", "refill only", "spare"]


def _clean(text: str) -> str:
    t = (text or "").lower()
    t = t.replace("&", " and ")
    for pat, rep in ABBREVIATIONS.items():
        t = re.sub(pat, rep, t)
    t = re.sub(r"[^a-z0-9.\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("es") and w[-3] in "sxz":
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokens(text: str) -> list[str]:
    out = []
    for w in _clean(text).split():
        if w in STOPWORDS or re.fullmatch(r"[0-9.]+", w):
            continue
        w = _stem(w)
        syn = SYNONYMS.get(w, w)
        out.extend(syn.split())
    return out


def detect_concepts(text: str) -> set[str]:
    t = _clean(text)
    found = set()
    for c in CONCEPTS:
        if any(re.search(rf"\b{re.escape(tr)}\b", t) for tr in c.triggers):
            found.add(c.name)
    return found


def category_for(text: str) -> str:
    cs = detect_concepts(text)
    for c in CONCEPTS:
        if c.name in cs:
            return c.category
    return ""


@dataclass
class MatchResult:
    score: float
    is_match: bool
    reasons: list[str]
    category: str = ""


class RelevanceMatcher:
    def __init__(self, threshold: float = 55.0, extra_negatives: dict[str, list[str]] | None = None,
                 known_brands: set[str] | None = None):
        self.threshold = threshold
        # per-keyword user-defined negative keywords (normalised keyword -> list)
        self.extra_negatives = {k.lower().strip(): v for k, v in (extra_negatives or {}).items()}
        self.known_brands = {b.lower() for b in (known_brands or set())}

    def score(self, query: str, title: str, brand: str = "") -> MatchResult:
        reasons: list[str] = []
        q_tokens = tokens(query)
        t_text = f"{brand} {title}" if brand and brand.lower() not in title.lower() else title
        p_tokens = tokens(t_text)
        if not q_tokens or not p_tokens:
            return MatchResult(0.0, False, ["empty query or title"])
        q_set, p_set = set(q_tokens), set(p_tokens)
        q_clean, p_clean = _clean(query), _clean(t_text)

        # 1. token coverage: fraction of query concepts present in the title (0-60)
        covered = q_set & p_set
        coverage = len(covered) / len(q_set)
        score = coverage * 60
        reasons.append(f"query term coverage {coverage:.0%}")

        # 2. fuzzy similarity on the normalised strings (0-20)
        fuzzy = SequenceMatcher(None, " ".join(sorted(q_set)), " ".join(sorted(p_set))).ratio()
        partial = max((SequenceMatcher(None, qt, pt).ratio() for qt in q_set for pt in p_set), default=0)
        score += fuzzy * 12 + partial * 8

        # 3. exact phrase bonus (0-15)
        if q_clean and q_clean in p_clean:
            score += 15
            reasons.append("exact phrase in title")

        # 4. concept agreement / conflict
        q_concepts = detect_concepts(query)
        p_concepts = detect_concepts(t_text)
        for c in CONCEPTS:
            if c.name not in q_concepts:
                continue
            if c.name in p_concepts:
                score += 15
                reasons.append(f"same product type ({c.name})")
            conflict = [x for x in c.conflicts if re.search(rf"\b{re.escape(x)}\b", p_clean)
                        and not re.search(rf"\b{re.escape(x)}\b", q_clean)]
            if conflict:
                score -= 60
                reasons.append(f"conflicting product type: {', '.join(conflict)}")
            elif c.name not in p_concepts:
                score -= 20
                reasons.append(f"product type {c.name} not evident")
        # product is a pet item but query is not about pets
        if "pet" in p_concepts and "pet" not in q_concepts:
            score -= 50
            reasons.append("pet product for non-pet query")

        # 5. negative keywords: global accessory words lower the score; user-defined ones exclude
        def hits(words):
            return [n for n in words if re.search(rf"\b{re.escape(_clean(n))}\b", p_clean)
                    and not re.search(rf"\b{re.escape(_clean(n))}\b", q_clean)]
        soft = hits(GLOBAL_NEGATIVES)
        if soft:
            score -= 25 * len(soft)
            reasons.append(f"accessory/negative word: {', '.join(soft)}")
        hard = hits(self.extra_negatives.get(query.lower().strip(), []))
        if hard:
            score -= 100
            reasons.append(f"excluded by user negative keyword: {', '.join(hard)}")

        # 6. brand recognition: query names a brand and product carries it
        if self.known_brands:
            qb = [b for b in self.known_brands if re.search(rf"\b{re.escape(b)}\b", q_clean)]
            if qb:
                if any(re.search(rf"\b{re.escape(b)}\b", p_clean) for b in qb):
                    score += 10
                    reasons.append("brand matches")
                else:
                    score -= 30
                    reasons.append("different brand than requested")

        score = max(0.0, min(100.0, round(score, 1)))
        return MatchResult(score, score >= self.threshold, reasons, category_for(t_text) or category_for(query))


def product_key(name: str, quantity: str, product_id: str = "") -> str:
    """Stable identity used to compare the same product variant across PINs and time."""
    if product_id:
        return f"id:{product_id}"
    from .validation import normalize_quantity
    n = " ".join(sorted(set(tokens(name))))
    return f"nq:{n}|{normalize_quantity(quantity)}"
