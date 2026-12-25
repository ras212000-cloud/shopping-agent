"""Shared helpers for matching watchlist items to quick-commerce catalogue products.

Blinkit and Swiggy Instamart have no purchase history in the watchlist, so their
products are found by searching / indexing the platform catalogue and matching on:

- product-name tokens, weighted by how distinctive each word is (IDF), so a
  brand or product noun counts far more than a common word;
- the leading token (usually the brand; for fresh produce the product itself)
  must be present in the candidate, so "Amul" never matches "Mother Dairy";
- every identifying token of the watchlist item must appear in the candidate.
  Words that describe marketing rather than the product ("premium", "new",
  "pack", "flavoured", ...) are weak and may be absent; a missing brand, flavour
  or product word ("mango", "paneer", "brown", "500") rejects the candidate.
  This is what stops "brown bread" matching "white bread" or "vita paneer"
  matching "vita marie biscuits";
- pack sizes (grams / millilitres / pieces, including multi-packs such as
  "1 ltr x 4" or "2 x 200 ml"). A candidate whose pack size clearly conflicts
  with the watchlist size is rejected, so prices are compared like-for-like;
- product-type words (juice, oil, biscuits, shampoo, ...): a candidate that is
  a different kind of product from the watchlist item is rejected, so "Amla"
  never matches "Amla Juice" (powder/seed are treated as benign forms);
- polarity ("peeled" vs "unpeeled", "salted" vs "unsalted") is a conflict;
- a precision floor so a short query like "Amla" cannot match a long unrelated
  product title that merely mentions amla somewhere.

The module is pure Python (no network) so it is easy to unit test.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

# Minimum historical price treated as real. Some purchase-export rows carry
# placeholder prices (Rs 1, Rs 7.5, Rs 8 …) that must not steer ranking or
# plausibility. Anything under Rs 10 is ignored as a reference price.
MIN_HISTORY_PRICE = 10.0


def usable_history(price) -> float | None:
    """Return the historical price when it looks real, else None."""
    try:
        value = float(price)
    except (TypeError, ValueError):
        return None
    return value if value >= MIN_HISTORY_PRICE else None


# ============================================================================
# Pack sizes
# ============================================================================

_UNIT_TO_BASE: dict[str, tuple[str, float]] = {
    "g": ("g", 1.0), "gm": ("g", 1.0), "gms": ("g", 1.0),
    "gram": ("g", 1.0), "grams": ("g", 1.0),
    "kg": ("g", 1000.0), "kgs": ("g", 1000.0),
    "kilogram": ("g", 1000.0), "kilograms": ("g", 1000.0),
    "ml": ("ml", 1.0), "millilitre": ("ml", 1.0), "millilitres": ("ml", 1.0),
    "milliliter": ("ml", 1.0), "milliliters": ("ml", 1.0),
    "l": ("ml", 1000.0), "ltr": ("ml", 1000.0), "ltrs": ("ml", 1000.0),
    "litre": ("ml", 1000.0), "litres": ("ml", 1000.0),
    "liter": ("ml", 1000.0), "liters": ("ml", 1000.0),
    "pc": ("pcs", 1.0), "pcs": ("pcs", 1.0), "piece": ("pcs", 1.0),
    "pieces": ("pcs", 1.0), "nos": ("pcs", 1.0),
}

_UNIT_PAT = (
    r"(?:kilograms?|kgs?|grams?|gms?|g|millilit(?:re|er)s?|ml|"
    r"ltrs?|litres?|liters?|l|pieces?|pcs?|nos)"
)
# "1 ltr x 4" / "138 g x 2" / "200 ml x 3"  (size first, then pack count)
_SIZE_X_COUNT_RE = re.compile(
    rf"(?<![\w.])(\d+(?:\.\d+)?)\s*({_UNIT_PAT})\s*[x×*]\s*(\d+)\b", re.I
)
# "2 x 200 ml" / "2 x 200g"  (pack count first, then size)
_COUNT_X_SIZE_RE = re.compile(
    rf"(?<![\w.])(\d+)\s*[x×*]\s*(\d+(?:\.\d+)?)\s*({_UNIT_PAT})\b", re.I
)
# single size "500 g", "1L", "70.5g", "100gm"
_SIZE_RE = re.compile(rf"(?<![\w.])(\d+(?:\.\d+)?)\s*({_UNIT_PAT})\b\.?", re.I)
# "Pack of 4"
_PACK_OF_RE = re.compile(r"\bpack\s+of\s+(\d+)\b", re.I)
# "Pack of 4, 272 g": total weight declared separately from pack count
_PACK_OF_THEN_SIZE_RE = re.compile(
    rf"\bpack\s+of\s+(\d+)\b[^,;|]*?(\d+(?:\.\d+)?)\s*({_UNIT_PAT})\b", re.I
)


@dataclass(frozen=True)
class Size:
    """One pack size, normalised to a total base amount."""

    base: float          # total in base units (g, ml, or pcs)
    kind: str            # "g" | "ml" | "pcs"
    packs: int = 1       # e.g. 4 for "1 ltr x 4" / "2 x 200 ml"
    text: str = ""       # original snippet, for notes

    @property
    def display(self) -> str:
        if self.kind == "g":
            return f"{self.base / 1000:g} kg" if self.base >= 1000 else f"{self.base:g} g"
        if self.kind == "ml":
            return f"{self.base / 1000:g} L" if self.base >= 1000 else f"{self.base:g} ml"
        return f"{self.base:g} pc" + ("" if self.base == 1 else "s")


def parse_sizes(text: str) -> list[Size]:
    """Extract pack sizes from a product name / variant string."""
    if not text:
        return []
    text = str(text)
    found: list[Size] = []
    seen: set[tuple[float, str, int]] = set()

    def add(base: float, kind: str, packs: int, snippet: str) -> None:
        if base <= 0:
            return
        key = (round(base, 3), kind, packs)
        if key not in seen:
            seen.add(key)
            found.append(Size(base=base, kind=kind, packs=packs, text=snippet.strip()))

    def consume(regex: re.Pattern, handler, source: str) -> str:
        def repl(m: re.Match) -> str:
            handler(m)
            return " "
        return regex.sub(repl, source)

    def on_size_count(m: re.Match) -> None:
        base_kind = _UNIT_TO_BASE.get(m.group(2).lower())
        if base_kind:
            kind, mult = base_kind
            count = int(m.group(3) or 1)
            add(float(m.group(1)) * mult * count, kind, max(1, count), m.group(0))

    def on_count_size(m: re.Match) -> None:
        base_kind = _UNIT_TO_BASE.get(m.group(3).lower())
        if base_kind:
            kind, mult = base_kind
            count = int(m.group(1) or 1)
            add(float(m.group(2)) * mult * count, kind, max(1, count), m.group(0))

    def on_size(m: re.Match) -> None:
        base_kind = _UNIT_TO_BASE.get(m.group(2).lower())
        if base_kind:
            kind, mult = base_kind
            add(float(m.group(1)) * mult, kind, 1, m.group(0))

    # "Pack of 4, 272 g" (declared total) -> one size of 272 g with 4 packs.
    for m in _PACK_OF_THEN_SIZE_RE.finditer(text):
        base_kind = _UNIT_TO_BASE.get(m.group(3).lower())
        if base_kind:
            kind, mult = base_kind
            add(float(m.group(2)) * mult, kind, max(1, int(m.group(1))), m.group(0))

    text2 = consume(_SIZE_X_COUNT_RE, on_size_count, text)
    text2 = consume(_COUNT_X_SIZE_RE, on_count_size, text2)
    text2 = consume(_SIZE_RE, on_size, text2)
    for m in _PACK_OF_RE.finditer(text2):
        n = int(m.group(1))
        if n > 1:
            add(float(n), "pcs", n, m.group(0))
    return found


def sizes_compatible(wanted: list[Size], candidate: list[Size]) -> bool:
    """True when the candidate pack is the same size as (one of) the wanted pack(s).

    No size on either side is treated as "unknown" (compatible). If both sides
    declare sizes, at least one pair must be within roughly the same pack
    (0.75x - 1.33x of the total base amount). This rejects e.g. a 500 ml carton
    when the watchlist buys 1 L, or a 4-pack when it buys a single pack.
    """
    if not wanted or not candidate:
        return True
    for w in wanted:
        for c in candidate:
            if w.kind != c.kind or w.base <= 0 or c.base <= 0:
                continue
            ratio = c.base / w.base
            if 0.75 <= ratio <= 1.33:
                return True
    return False


def size_key(sizes: list[Size]) -> tuple[tuple[float, str], ...]:
    """Hashable description of the parsed sizes (useful for caching)."""
    return tuple(sorted((round(s.base, 2), s.kind) for s in sizes))


def size_distance(wanted: list[Size], candidate: list[Size]) -> float:
    """Log-distance between the closest compatible size pair (0 when unknown)."""
    best = 0.0
    found = False
    for w in wanted:
        for c in candidate:
            if w.kind != c.kind or w.base <= 0 or c.base <= 0:
                continue
            d = abs(math.log(c.base / w.base))
            if not found or d < best:
                best = d
                found = True
    return best if found else 0.0


# ============================================================================
# Text normalisation, synonyms, tokens
# ============================================================================

# Generic words that add no identifying value (packaging, marketing, grammar).
_STOPWORDS = frozenset({
    "the", "a", "an", "of", "and", "or", "with", "for", "in", "on", "by", "to",
    "from", "at", "is", "it", "as", "its", "no", "not", "without", "na",
    "pack", "packs", "pouch", "bottle", "jar", "carton", "box", "deal",
    "tetra", "pet", "can", "standee", "sealed", "plastic", "fresh", "new",
    "crop", "may", "vary", "weight", "approx", "approximately", "buy", "get",
    "free", "save", "saver", "value", "packaged", "package", "flipkart",
    "grocery", "amazon", "brand", "made", "now", "only", "style", "taste",
    "tasty", "yummy", "delicious", "home", "garden", "kg", "gm", "ml", "ltr",
})

# Descriptive filler: kept for ranking but with a strongly reduced weight, and
# allowed to be absent from the candidate product name.
_WEAK_TOKENS = frozenset({
    "premium", "classic", "original", "regular", "pure", "natural", "select",
    "super", "advanced", "special", "rich", "plain", "local", "authentic",
    "traditional", "genuine", "imported", "unpolished", "polished", "organic",
    "organically", "grown", "split", "whole", "crispy", "crunchy", "healthy",
    "soft", "softest", "extra", "ultra", "max", "plus", "assorted", "perfect",
    "quality", "best", "fluffy", "long", "flavourful", "flavorful", "flavor",
    "flavored", "ripened", "ripe", "favourite", "favorite", "choicest",
    "flowing", "salted", "pale", "big", "vegetarian", "veggies", "slurpy",
    "saucy", "desi", "chinese", "aroma", "oils", "milky", "premuim", "pouch",
    "shower", "showered", "instant", "veg", "bar", "biscuit", "sandwich",
    "flour", "spices", "spice", "block", "juicer", "solid", "fluid", "grain",
    "grains", "combo", "anti", "bacterial", "round", "leaves", "unpeeled",
    "roots", "purani", "delhi", "removes", "stains", "wash", "washes",
})

# Words that make a candidate a multi-product bundle. They stay in the token
# set (so they lower precision) and add a score penalty; a plain product beats
# a "combo" that happens to share every query word. Doritos/nachos mark a
# dip-and-chips combo when the watchlist only asks for the dip.
_PENALTY_TOKENS = frozenset({"combo", "variety", "doritos", "nachos"})

# Flavour / ingredient words. When a candidate adds one of these that the
# watchlist item did not ask for ("plain makhana" vs "makhana cream onion"),
# it is weighted extra heavily in precision so the wrong flavour is rejected
# or outranked even if the shared product name is identical.
_FLAVOR_TOKENS = frozenset({
    "cream", "onion", "cheese", "mango", "chocolate", "garlic", "masala",
    "tomato", "mint", "pudina", "strawberry", "vanilla", "butterscotch",
    "coffee", "caramel", "orange", "lemon", "lime", "chilli", "pepper",
    "ginger", "honey", "elaichi", "cardamom", "kesar", "saffron", "rose",
    "banana", "apple", "pineapple", "coconut", "almond", "badam", "kaju",
    "cashew", "pista", "pistachio", "raisin", "blueberry", "cranberry",
    "lychee", "litchi", "peach", "watermelon", "jalapeno", "peri", "barbecue",
    "tangy", "spicy", "sour", "ketchup", "mint", "coriander", "cumin",
})

# Product-form words. If a candidate contains one of these but the watchlist
# name does not, the candidate is a different kind of product (e.g. "Amla" vs
# "Amla Juice") and is rejected. Soft forms (powder, seed) are the same product
# in another shape, so they are not treated as conflicts.
_TYPE_WORDS = frozenset({
    "juice", "chips", "crisps", "wafers", "biscuit", "ketchup", "sauce",
    "chutney", "pickle", "jam", "spread", "mayonnaise", "shampoo",
    "soap", "detergent", "cleaner", "tea", "coffee",
    "chocolate", "chocolates", "candy", "candies", "cake", "noodles", "pasta",
    "soup", "ghee", "cheese", "paneer", "milk", "buttermilk", "lassi", "dahi",
    "atta", "dal", "rice", "sugar", "salt", "honey", "cereal", "muesli", "oats",
    "cornflakes", "popcorn", "namkeen", "bhujia", "mixture", "khakhra", "papad",
    "spray", "perfume", "sunscreen", "lotion", "gel", "serum", "samosa",
    "kachori", "mathri", "papdi", "tikki", "paratha", "naan", "bhature",
    "laddoo", "barfi", "gujia", "rasgulla", "sev", "chivda", "chiwda",
    "makhana", "brittle", "brownie", "muffin", "croissant", "rusk", "toast",
    "buns", "bread", "pav", "cracker", "crackers", "vermicelli", "semolina",
    "sooji", "rava", "dalia", "poha", "besan", "vinegar", "soda", "cola",
    "drink", "shake", "smoothie", "yogurt", "butter", "margarine", "dip",
    "salsa", "sausage", "nuggets", "fries", "patties", "patty", "burger",
    "pizza", "sandwich", "egg", "eggs", "pork", "bacon", "ham", "fingers",
    "wedges", "smileys", "smilies", "kebab", "momos", "cutlet", "oil",
    "squeezer", "broom", "towel", "bedsheet", "curtains", "mop",
    "scrubber", "sponge", "kettle", "boiler", "candle", "incense",
    "grass", "paste", "ale",
})
_SOFT_TYPE_WORDS = frozenset({"powder", "seed", "seeds", "whole", "ground", "sugar", "salt"})

# Related product forms that may legitimately appear as extra words: a
# candidate "Veggie Burger Patty" is still a veggie burger. The query's own
# word must still be present (missing-token check), these groups only stop a
# harmless extra form word from counting as a contradiction.
_TYPE_GROUPS = {
    "fries": "fried", "wedges": "fried", "smileys": "fried", "smilies": "fried",
    "nuggets": "fried", "fingers": "fried", "patty": "fried", "patties": "fried",
    "burger": "fried", "cutlet": "fried", "kebab": "fried", "tikki": "fried",
    "samosa": "fried", "kachori": "fried", "mathri": "fried", "papdi": "fried",
    "shampoo": "hair", "serum": "skin", "lotion": "skin", "gel": "skin",
    "sunscreen": "skin", "bread": "bread", "buns": "bread", "pav": "bread",
    "rava": "sooji", "sooji": "sooji",
}

# Generic product nouns that commonly complete a brand-only watchlist name
# ("Amul Taaza" -> "Amul Taaza Toned Milk", "Thums Up" -> "Thums Up Soft
# Drink"): allowed as extra candidate words without being a contradiction.
_GENERIC_TYPE_WORDS = frozenset({
    "milk", "drink", "soda", "cola", "water", "biscuit", "namkeen", "mixture",
})

# Weak in a query (a watchlist "Chocolate Bar" may be sold as "Mini Treats
# Pack"), but as a candidate-only word it signals a different product form:
# "Hershey's Almonds Bar" is a chocolate bar, not a pack of almonds. "Zero",
# "diet" and "milano" are different variants unless the watchlist asks for them.
_EXTRA_CONFLICT_WORDS = frozenset({
    "bar", "stem", "zero", "diet", "milano", "baby", "sweet",
})

# Word-level canonicalisation.
_SPELLING = {
    "flavour": "flavor", "flavoured": "flavored", "flavourful": "flavorful",
    "colour": "color", "colours": "colors",
    "yoghurt": "yogurt", "yoghurts": "yogurts",
    "barbeque": "barbecue",
    "mccains": "mccain",
    "cookies": "biscuit", "cookie": "biscuit",
    "biscuits": "biscuit",
    "creme": "cream", "crme": "cream",
    "daliya": "dalia",
    "idli": "idly",
    "choco": "chocolate", "navrattan": "navratan",
    "moisturizing": "moisturizer",
    "sabut": "whole", "dhuli": "split",
}

# Phrase-level synonyms (applied to lowercased text before tokenisation).
_PHRASE_SYNONYMS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\blady'?s?[\s-]*fingers?\b|\bladys[\s-]+fingers?\b|\bokras?\b", re.I), "bhindi"),
    (re.compile(r"\bbottle[\s-]+gourd\b|\blauki\b|\blaukee\b|\bdoodhi\b|\bghiya\b", re.I), "lauki"),
    (re.compile(r"\blemongrass\b", re.I), "lemon grass"),
    (re.compile(r"\bjuicer\s+drink\b", re.I), "juice"),
    (re.compile(r"\bmota\b", re.I), "thick"),
    (re.compile(r"\b(?:made\s+from\s+)?pure\s+cow\s+milk\b", re.I), " "),
    (re.compile(r"\bbutter[\s-]+milk\b", re.I), "buttermilk"),
    (re.compile(r"\bshimla[\s-]+mirch\b", re.I), "capsicum"),
    (re.compile(r"\bgreenpeas\b", re.I), "green peas"),
    (re.compile(r"\bice[\s-]*cream\b", re.I), "ice cream"),
    (re.compile(r"\bmirch(?:i)?\b", re.I), "chilli"),
    (re.compile(r"\bpale[\s-]+white\b", re.I), " "),
    (re.compile(r"\byellow\s+(?=(?:toor|arhar|moong)\b)", re.I), " "),
    (re.compile(r"\bfox[\s-]*nuts?\b", re.I), "makhana"),
    (re.compile(r"\bsweet[\s-]+lassi\b", re.I), "lassi"),
    (re.compile(r"\bgel[\s-]+cream\b", re.I), "gel"),
    (re.compile(r"\boil[\s-]+free\b", re.I), " "),
    (re.compile(r"\bavare\b|\bchikadi\b|\bchikkadi\b|\bchakadi\b", re.I), " "),
    (re.compile(r"\btomato[\s-]+local\b", re.I), "tomato desi"),
    (re.compile(r"\b(?:red|desi)[\s-]+carrot\b|\bcarrot[\s-]+red\b", re.I), "ooty carrot"),
    (re.compile(r"\broasted[\s-]+dalia\b", re.I), "dalia"),
    (re.compile(r"\bbroken[\s-]+wheat\b", re.I), "dalia"),
    (re.compile(r"\bdhani?ya\b|\bdhania\b", re.I), "coriander"),
    (re.compile(r"\bmosambi\b", re.I), "sweet lime"),
    (re.compile(r"\bmethi\b", re.I), "fenugreek"),
    (re.compile(r"\bsaunf\b", re.I), "fennel"),
    (re.compile(r"\bjeera\b", re.I), "cumin"),
    (re.compile(r"\bhing\b|\bheeng\b", re.I), "asafoetida"),
    (re.compile(r"\bhaldi\b", re.I), "turmeric"),
    (re.compile(r"\bnamak\b", re.I), "salt"),
    (re.compile(r"\bpyaz\b|\bpyaaz\b", re.I), "onion"),
    (re.compile(r"\baloo\b", re.I), "potato"),
    (re.compile(r"\btamatar\b", re.I), "tomato"),
    (re.compile(r"\badrak\b", re.I), "ginger"),
    (re.compile(r"\barvi\b", re.I), "colocasia"),
    (re.compile(r"\bcurd\b", re.I), "dahi"),
]


def _normalise(text: str) -> str:
    t = str(text or "").lower()
    # Strip accents: "crème" -> "creme".
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = t.replace("’", "'").replace("`", "'").replace("–", "-").replace("—", "-")
    # "Kellogg's" -> "kelloggs", "Let's" -> "lets", "Haldiram's" -> "haldirams"
    t = re.sub(r"(?<=[a-z0-9])'s\b", "s", t)
    t = re.sub(r"\bbuy\s+\d+\s+get\s+\d+(?:\s+free)?\b", " ", t)
    for pat, repl in _PHRASE_SYNONYMS:
        t = pat.sub(repl, t)
    return t


def slug_to_text(slug: str) -> str:
    """Convert a URL slug such as 'kellogg-s-corn-flakes' to readable text."""
    s = (slug or "").lower()
    # Slugs split possessives as "-s" ("kellogg-s", "wall-s", "lady-s") and
    # accented words as "cr-me" ("crème").
    s = re.sub(r"(?<=-)cr-me(?=-|$)", "creme", s)
    s = re.sub(r"(?<=[a-z0-9])-s(?=-|$)", "s", s)
    return s.replace("-", " ")


def _strip_noise(normalised: str) -> str:
    """Remove pack sizes, parentheticals and 'pack of N' before tokenising."""
    t = re.sub(r"\([^)]*\)", " ", normalised)
    t = _PACK_OF_RE.sub(" ", t)
    t = _SIZE_X_COUNT_RE.sub(" ", t)
    t = _COUNT_X_SIZE_RE.sub(" ", t)
    t = _SIZE_RE.sub(" ", t)
    return t


def tokens_of(text: str) -> list[str]:
    """Informative tokens of a normalised text, in order, de-duplicated."""
    normalised = _normalise(text)
    # Parenthetical product form ("Masoor Dal (Split)", "Moong (Sabut)") is
    # dropped by noise stripping; keep its form word so whole/split dals do
    # not match each other. Sabut/dhuli also mean whole/split.
    paren_forms: list[str] = []
    for note in re.findall(r"\(([^)]*)\)", normalised):
        for tok in re.findall(r"[a-z0-9]+", note):
            tok = _SPELLING.get(tok, tok)
            if tok in ("whole", "split") and tok not in paren_forms:
                paren_forms.append(tok)
    t = _strip_noise(normalised)
    out: list[str] = []
    seen: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", t):
        if tok in _STOPWORDS:
            continue
        if tok.isalpha() and len(tok) < 2:
            continue
        tok = _SPELLING.get(tok, tok)
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    for form in paren_forms:
        if form not in seen:
            seen.add(form)
            out.append(form)
    return out


def name_tokens(text: str) -> frozenset[str]:
    """Identifying tokens of a free-text product name."""
    return frozenset(tokens_of(text))


def slug_tokens(slug: str) -> frozenset[str]:
    """Identifying tokens of a product URL slug (or slug-like text)."""
    return frozenset(tokens_of(slug_to_text(slug)))


def clean_name(name: str) -> str:
    """Readable identifying head of a long marketplace product name.

    Drops marketing tails after '|' or ';', parenthetical notes and the
    "by Flipkart Grocery" seller phrase (without eating the product name that
    can precede it, e.g. "Classic Roasted Dalia by Flipkart Grocery Broken
    Wheat").
    """
    t = str(name or "").strip()
    t = re.split(r"\s*[|;]\s*", t, maxsplit=1)[0]
    t = re.sub(r"\([^)]*\)", " ", t)
    t = re.sub(r"\s*[-–—]?\s*\bby\s+flipkart\s+grocery\b", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" -,/")
    return t


def core_name(name: str) -> str:
    """Backwards-compatible alias for clean_name()."""
    return clean_name(name)


def _is_weak(tok: str) -> bool:
    return tok in _WEAK_TOKENS or tok.isdigit()


def query_tokens(name: str) -> list[str]:
    """Ordered informative tokens used to match a watchlist item.

    A leading "classic" (Flipkart Grocery's private label) is dropped when
    other words follow, so "Classic Almonds" matches any almonds product.
    """
    toks = tokens_of(clean_name(name))
    if not toks:
        toks = tokens_of(name)
    # Parenthetical product form ("Classic Masoor Dal (Whole)") is stripped by
    # clean_name; keep it so whole and split lentils do not match each other.
    raw_toks = tokens_of(name)
    for form in ("whole", "split"):
        if form in raw_toks and form not in toks:
            toks.append(form)
    if len(toks) > 1 and toks[0] == "classic":
        toks = toks[1:]
    # Product-line names are often listed without the parent brand on quick-
    # commerce catalogues ("Yippee Magic Masala..." / "Hide & Seek Choco Chip
    # Cookies"); the distinctive line name still identifies the product.
    if len(toks) > 1 and toks[0] == "parle" and "hide" in toks and "seek" in toks:
        toks = toks[1:]
    if len(toks) > 1 and toks[0] == "sunfeast" and "yippee" in toks:
        toks = toks[1:]
    if toks[:3] == ["britannia", "nice", "time"] and "brown" in toks:
        toks = [t for t in toks if t != "brown"]
    # "Cadbury Fuse Peanut & Caramel ... Mini Treats": quick-commerce often
    # lists the Mini Treats pack without the flavour words in the title.
    if "fuse" in toks:
        drop = {"peanut", "caramel", "filled"}
        if "mini" in toks and "treats" in toks:
            drop.add("bars")
        toks = [t for t in toks if t not in drop]
    return toks


def query_for_search(name: str, max_tokens: int = 6) -> str:
    """Short, clean search query for a marketplace search box."""
    toks = query_tokens(name)
    return " ".join(toks[:max_tokens])


# ============================================================================
# Token similarity
# ============================================================================

def _polarity(q: str, c: str) -> bool:
    return q == "un" + c or c == "un" + q


def fuzzy_factor(q: str, c: str) -> float:
    """How well two tokens match: 1.0 exact, 0.75 stem, 0.7 substring, 0 opposite."""
    if q == c:
        return 1.0
    if _polarity(q, c):
        return 0.0
    # Simple plural: bar/bars, nut/nuts, seed/seeds (short words included).
    if q + "s" == c or c + "s" == q:
        return 0.85
    # Prefix / plural stem: "milk" ~ "milky", "biscuit" ~ "biscuits",
    # "lecta" ~ "dlecta". The shorter word must be at least 4 letters and at
    # least 60% of the longer one, so "car" never matches "carrot".
    if len(q) >= 4 and len(c) >= 3 and c.startswith(q):
        return 0.75
    if len(q) >= 5 and len(c) >= 4 and q.startswith(c) and len(c) >= 0.6 * len(q):
        return 0.75
    if len(q) >= 4 and q in c:
        return 0.7
    if len(c) >= 5 and c in q and len(c) >= 0.6 * len(q):
        return 0.7
    return 0.0


def token_hit(q: str, c: str) -> float:
    """Compatibility wrapper around fuzzy_factor()."""
    return fuzzy_factor(q, c)


# ============================================================================
# IDF / weight models
# ============================================================================

class IdfModel:
    """Token weights from document frequencies over a token-set collection.

    Tokens present in the collection get a classic IDF weight (common tokens
    ~1, rare tokens up to ~10). Tokens absent from the collection get a low
    weight: an unseen word in a marketplace title is usually marketing filler
    or a typo, not the most important word. In that case "missing strong token"
    checks use a slightly higher bar so a real brand/type word that is simply
    absent from the catalogue cannot be silently ignored.
    """

    def __init__(self, docs: Iterable[frozenset[str]] | None = None,
                 absent_weight: float = 0.4):
        self.n = 0
        df: dict[str, int] = {}
        for doc in docs or ():
            self.n += 1
            for tok in doc:
                df[tok] = df.get(tok, 0) + 1
        self.df = df
        self.absent_weight = float(absent_weight)

    def weight(self, tok: str) -> float:
        d = self.df.get(tok)
        if not d or not self.n:
            return self.absent_weight
        return math.log((self.n + 1) / (d + 1)) + 1.0

    idf = weight

    def is_known(self, tok: str) -> bool:
        return bool(self.n and self.df.get(tok))


class CandidateModel(IdfModel):
    """IDF model built from a small list of candidates (e.g. one search page)."""

    def __init__(self, token_sets: Iterable[frozenset[str]], absent_weight: float = 0.35):
        super().__init__(token_sets, absent_weight=absent_weight)


# ============================================================================
# Matching
# ============================================================================

@dataclass
class NameMatch:
    score: float
    coverage: float
    precision: float
    brand_ok: bool
    matched: tuple[str, ...]
    conflicts: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    eligible: bool = False


@dataclass
class MatchSpec:
    """Pre-computed query description for one watchlist item name."""

    name: str
    tokens: list[str]
    sizes: list[Size]
    anchor: str | None
    weak: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_name(cls, name: str) -> "MatchSpec":
        toks = query_tokens(name)
        weak = frozenset(t for t in toks if _is_weak(t))
        strong = [t for t in toks if t not in weak]
        anchor = strong[0] if strong else None
        return cls(name=name, tokens=toks, sizes=parse_sizes(name), anchor=anchor, weak=weak)

    def reweighted(self, model: IdfModel) -> dict[str, float]:
        out: dict[str, float] = {}
        for tok in self.tokens:
            w = model.weight(tok)
            out[tok] = w * 0.3 if tok in self.weak else w
        return out


WeightModel = IdfModel  # alias for type hints


def _cand_weight(tok: str, base: float) -> float:
    """Weight of a candidate token when computing precision.

    Weak filler words count for little, flavour words the watchlist item did
    not ask for count extra, and bundle markers ("combo") count double.
    """
    if tok in _PENALTY_TOKENS:
        return base * 2.0
    if tok in _FLAVOR_TOKENS:
        return base * 1.8
    if _is_weak(tok):
        return base * 0.35
    return base


def _soft_form_conflict(c: str, q_tokens: tuple[str, ...] | list[str]) -> bool:
    """Reject a different product form: powder/ground vs whole/seeds,
    seeds/powder vs fresh leaves, or whole vs split lentils."""
    if c in ("powder", "ground") and any(q in ("whole", "seed", "seeds") for q in q_tokens):
        return True
    if c in ("seed", "seeds", "powder", "ground") and any(q in ("leaves", "leaf", "leafy") for q in q_tokens):
        return True
    if c == "split" and "whole" in q_tokens and "split" not in q_tokens:
        return True
    if c == "whole" and "split" in q_tokens and "whole" not in q_tokens:
        return True
    return False


def _type_conflict(c: str, q_groups: set[str], q_tokens: tuple[str, ...] | list[str] = ()) -> bool:
    """True when candidate-only token c contradicts the kind of product wanted."""
    if c in _EXTRA_CONFLICT_WORDS:
        return not any(fuzzy_factor(q, c) > 0 for q in q_tokens)
    if c in ("conditioner", "softener", "fabric"):
        # "Fabric Conditioner" is not a perfume, but a detergent may legitimately
        # mention "with added fabric conditioner".
        return not any(q in ("conditioner", "softener", "fabric", "detergent",
                             "cleaner", "soap", "shampoo", "wash", "washing")
                       for q in q_tokens)
    if _soft_form_conflict(c, q_tokens):
        return True
    if c not in _TYPE_WORDS or c in _SOFT_TYPE_WORDS or _is_weak(c) or c in _GENERIC_TYPE_WORDS:
        return False
    group = _TYPE_GROUPS.get(c)
    if group is not None and group in q_groups:
        return False
    return True


def _query_groups(spec: MatchSpec) -> set[str]:
    return {_TYPE_GROUPS[t] for t in spec.tokens if t in _TYPE_GROUPS}


def _candidate_conflicts(spec: MatchSpec, c_list: list[str],
                         hits_by_q: dict[str, dict[str, float]]) -> tuple[list[str], dict[str, float]]:
    """Best hit for every candidate token + hard conflicts.

    Returns (conflicts, c_hit) where c_hit[c] = best hit factor over query
    tokens. A candidate token causes a conflict when it does not match any
    query token and is either a product-type word that contradicts the wanted
    product (Amla vs Amla Juice), the opposite polarity of a query token
    (peeled vs unpeeled), or a bundle marker.
    """
    conflicts: list[str] = []
    c_hit: dict[str, float] = {}
    q_groups = _query_groups(spec)
    for c in c_list:
        best = 0.0
        for q in spec.tokens:
            h = hits_by_q[q].get(c, 0.0) if c in hits_by_q[q] else fuzzy_factor(q, c)
            if h > best:
                best = h
                if best >= 1.0:
                    break
        c_hit[c] = best
        if best > 0:
            continue
        if any(_polarity(q, c) for q in spec.tokens):
            conflicts.append(c)
        elif c in _PENALTY_TOKENS:
            conflicts.append(c)
        elif _type_conflict(c, q_groups, spec.tokens):
            conflicts.append(c)
    return conflicts, c_hit


def evaluate_tokens(spec: MatchSpec, c_tokens: Iterable[str], model: IdfModel,
                    min_coverage: float = 0.62, min_score: float = 0.62,
                    min_precision: float = 0.3) -> NameMatch:
    """Score how well a candidate's token set matches the watchlist item."""
    c_list = list(dict.fromkeys(c_tokens))
    if not spec.tokens or not c_list or not spec.anchor:
        return NameMatch(0.0, 0.0, 0.0, False, (), (), tuple(spec.tokens), False)
    qw = spec.reweighted(model)
    total_w = sum(qw.values()) or 1.0

    # hits_by_q[q][c] = match factor of candidate token c for query token q
    hits_by_q: dict[str, dict[str, float]] = {}
    q_hit: dict[str, float] = {}
    matched: list[str] = []
    matched_w = 0.0
    for q in spec.tokens:
        row = {c: fuzzy_factor(q, c) for c in c_list}
        hits_by_q[q] = row
        best = max(row.values()) if row else 0.0
        q_hit[q] = best
        if best > 0:
            matched.append(q)
            matched_w += qw[q] * best
    coverage = matched_w / total_w
    missing = tuple(q for q in spec.tokens if q_hit.get(q, 0.0) <= 0 and q not in spec.weak)

    conflicts, c_hit = _candidate_conflicts(spec, c_list, hits_by_q)
    cw_total = 0.0
    cw_matched = 0.0
    for c in c_list:
        w = _cand_weight(c, model.weight(c))
        cw_total += w
        cw_matched += w * c_hit.get(c, 0.0)
    precision = cw_matched / cw_total if cw_total else 0.0

    brand_ok = bool(spec.anchor and q_hit.get(spec.anchor, 0.0) > 0)
    score = 0.72 * coverage + 0.28 * precision
    eligible = bool(
        brand_ok
        and not conflicts
        and not missing
        and coverage >= min_coverage
        and precision >= min_precision
        and score >= min_score
    )
    return NameMatch(
        score=round(score, 4),
        coverage=round(coverage, 4),
        precision=round(precision, 4),
        brand_ok=brand_ok,
        matched=tuple(matched),
        conflicts=tuple(conflicts),
        missing=missing,
        eligible=eligible,
    )


def evaluate_candidate(spec: MatchSpec, candidate_text: str, model: IdfModel,
                       min_coverage: float = 0.62, min_score: float = 0.62,
                       min_precision: float = 0.3) -> NameMatch:
    """Score a candidate given as free text."""
    return evaluate_tokens(spec, tokens_of(candidate_text), model,
                           min_coverage=min_coverage, min_score=min_score,
                           min_precision=min_precision)


def score_name(query: str, candidate: str, idf: IdfModel | None = None,
               **kwargs) -> NameMatch:
    """Score a single candidate text against a watchlist name."""
    model = idf or IdfModel()
    return evaluate_candidate(MatchSpec.from_name(query), candidate, model, **kwargs)


class CatalogIndex:
    """Inverted index over catalogue entries to quickly shortlist name matches.

    `entries` is an iterable of (key, token_frozenset). For a watchlist item,
    `top()` returns eligible matches sorted by score without scanning every
    catalogue entry.
    """

    def __init__(self, entries: Iterable[tuple[str, frozenset[str]]],
                 absent_weight: float = 0.4):
        self.tokens: dict[str, frozenset[str]] = dict(entries)
        self.model = IdfModel(self.tokens.values(), absent_weight=absent_weight)
        self.postings: dict[str, list[str]] = {}
        for key, toks in self.tokens.items():
            for tok in toks:
                self.postings.setdefault(tok, []).append(key)
        self._vocab_by_first: dict[str, list[str]] | None = None
        self._lookup_cache: dict[str, dict[str, float]] = {}

    def _vocab_map(self) -> dict[str, list[str]]:
        """Vocabulary grouped by first character (cheap candidate pruning)."""
        if self._vocab_by_first is None:
            m: dict[str, list[str]] = {}
            for tok in self.postings:
                m.setdefault(tok[:1], []).append(tok)
            self._vocab_by_first = m
        return self._vocab_by_first

    def lookup(self, q: str) -> dict[str, float]:
        """Candidate key -> match factor for one query token (cached)."""
        cached = self._lookup_cache.get(q)
        if cached is not None:
            return cached
        hits: dict[str, float] = {}
        for key in self.postings.get(q, ()):  # exact hits
            hits[key] = 1.0
        if len(q) >= 4:
            # Fuzzy candidates must share a substring with q. For substring /
            # prefix relations one of the two strings appears inside the other,
            # so it is enough to scan vocabulary tokens containing any 3-gram of
            # q plus tokens that are part of q.
            grams = {q[i:i + 3] for i in range(len(q) - 2)}
            cand_toks: set[str] = set()
            for g in grams:
                for tok in self._gram_postings.get(g, ()):  # type: ignore[attr-defined]
                    cand_toks.add(tok)
            for tok in self._vocab_map().get(q[:1], ()):  # q.startswith(tok)
                if len(tok) >= 4 and q.startswith(tok):
                    cand_toks.add(tok)
            for tok in cand_toks:
                if tok == q:
                    continue
                factor = fuzzy_factor(q, tok)
                if not factor:
                    continue
                for key in self.postings.get(tok, ()):
                    if hits.get(key, 0.0) < factor:
                        hits[key] = factor
        self._lookup_cache[q] = hits
        return hits

    @property
    def _gram_postings(self) -> dict[str, list[str]]:
        gp = getattr(self, "_gp_cache", None)
        if gp is None:
            gp = {}
            for tok in self.postings:
                if len(tok) < 3:
                    continue
                seen: set[str] = set()
                for i in range(len(tok) - 2):
                    g = tok[i:i + 3]
                    if g not in seen:
                        seen.add(g)
                        gp.setdefault(g, []).append(tok)
            self._gp_cache = gp
        return gp

    def top(self, query: str, limit: int = 5, min_coverage: float = 0.62,
            min_score: float = 0.62, min_precision: float = 0.3) -> list[tuple[str, NameMatch]]:
        """Eligible catalogue keys that best match a watchlist item name."""
        if not query_tokens(query):
            return []
        return self.top_spec(MatchSpec.from_name(query), limit=limit,
                             min_coverage=min_coverage, min_score=min_score,
                             min_precision=min_precision)

    def top_spec(self, spec: MatchSpec, limit: int = 5, min_coverage: float = 0.62,
                 min_score: float = 0.62, min_precision: float = 0.3) -> list[tuple[str, NameMatch]]:
        if not spec.tokens or not spec.anchor:
            return []
        model = self.model
        qw = spec.reweighted(model)
        total_w = sum(qw.values()) or 1.0

        # Candidate key -> {query token: factor}
        hits: dict[str, dict[str, float]] = {}
        for q in spec.tokens:
            for key, factor in self.lookup(q).items():
                hits.setdefault(key, {})[q] = factor

        # Queries that are unknown to the vocabulary (rare brand names, typos)
        # have a low weight; they still must be matched, so check per key.
        weak = spec.weak
        q_groups = _query_groups(spec)
        scored: list[tuple[str, NameMatch]] = []
        for key, qhits in hits.items():
            if spec.anchor not in qhits:
                continue
            missing = tuple(q for q in spec.tokens if q not in qhits and q not in weak)
            if missing:
                continue
            matched_w = sum(qw[q] * f for q, f in qhits.items())
            coverage = matched_w / total_w
            if coverage < min_coverage:
                continue
            c_tokens = self.tokens[key]
            # A candidate token is explained if it matches any query token.
            # Query tokens missing from qhits simply do not occur in this key.
            conflicts: list[str] = []
            cw_total = 0.0
            cw_matched = 0.0
            for c in c_tokens:
                w = _cand_weight(c, model.weight(c))
                cw_total += w
                hit = 0.0
                for q in qhits:
                    h = fuzzy_factor(q, c)
                    if h > hit:
                        hit = h
                        if hit >= 1.0:
                            break
                cw_matched += w * hit
                if hit > 0:
                    continue
                if any(_polarity(q, c) for q in spec.tokens):
                    conflicts.append(c)
                elif c in _PENALTY_TOKENS:
                    conflicts.append(c)
                elif _type_conflict(c, q_groups, spec.tokens):
                    conflicts.append(c)
            if conflicts:
                continue
            precision = cw_matched / cw_total if cw_total else 0.0
            score = 0.72 * coverage + 0.28 * precision
            if precision < min_precision or score < min_score:
                continue
            nm = NameMatch(
                score=round(score, 4),
                coverage=round(coverage, 4),
                precision=round(precision, 4),
                brand_ok=True,
                matched=tuple(q for q in spec.tokens if q in qhits),
                conflicts=(),
                missing=(),
                eligible=True,
            )
            scored.append((key, nm))
        scored.sort(key=lambda x: (x[1].score, x[1].coverage, x[1].precision), reverse=True)
        return scored[:limit]


# ============================================================================
# Picking the best candidate among platform search results
# ============================================================================

@dataclass
class Candidate:
    """One product candidate from a platform's search results."""

    text: str
    sizes: list[Size] = field(default_factory=list)
    price: float | None = None
    in_stock: bool = True
    order: int = 0
    payload: dict = field(default_factory=dict)
    match: NameMatch | None = None
    compatible: bool = True


def evaluate_candidates(spec: MatchSpec, candidates: list[Candidate],
                        historical_price: float | None = None,
                        min_coverage: float = 0.62, min_score: float = 0.62,
                        min_precision: float = 0.3,
                        score_tie: float = 0.035) -> list[Candidate]:
    """Score candidates whose name and pack size fit the watchlist item.

    Returns eligible candidates (name match + compatible pack size), in-stock
    and priced ones first, then confident matches that are out of stock. Within
    a score band the price closest to the watchlist's historical average wins
    (useful when the watchlist name has no size and several packs match), then
    the platform's own result order.
    """
    token_sets = [frozenset(tokens_of(c.text)) for c in candidates]
    model = CandidateModel(token_sets)
    hist = usable_history(historical_price)
    eligible: list[Candidate] = []
    for cand in candidates:
        m = evaluate_candidate(spec, cand.text, model, min_coverage=min_coverage,
                               min_score=min_score, min_precision=min_precision)
        if cand.sizes:
            cand.compatible = sizes_compatible(spec.sizes, cand.sizes) if spec.sizes else True
        else:
            cand.compatible = sizes_compatible(spec.sizes, parse_sizes(cand.text))
        cand.match = m
        if m.eligible and cand.compatible:
            eligible.append(cand)

    def hist_dist(c: Candidate) -> float:
        if not hist or not c.price or c.price <= 0:
            return 1e9
        return abs(math.log(c.price / hist))

    def bucket(c: Candidate) -> int:
        return -int(round((c.match.score if c.match else 0.0) / max(score_tie, 1e-6)))

    def size_pen(c: Candidate) -> float:
        return size_distance(spec.sizes, c.sizes or parse_sizes(c.text)) if spec.sizes else 0.0

    # Sort key: score band, in-stock + priced first, size closeness, price
    # closeness to history, platform order.
    def key(c: Candidate):
        ready = 0 if (c.in_stock and c.price is not None) else 1
        return (ready, bucket(c), round(size_pen(c), 2), hist_dist(c), c.order)

    eligible.sort(key=key)
    return eligible


def rank_candidates(spec: MatchSpec, candidates: list[Candidate],
                    historical_price: float | None = None,
                    min_coverage: float = 0.62, min_score: float = 0.62,
                    min_precision: float = 0.3,
                    score_tie: float = 0.035) -> list[Candidate]:
    """Backwards-compatible helper: in-stock, priced, eligible candidates only."""
    ranked = evaluate_candidates(spec, candidates, historical_price, min_coverage,
                                 min_score, min_precision, score_tie)
    return [c for c in ranked if c.in_stock and c.price is not None]
