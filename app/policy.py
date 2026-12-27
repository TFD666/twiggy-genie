"""Business rules as pure functions. Standard library only, no I/O."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

HIGH_VALUE_LIMIT = 2000  # rupees; orders above this need a second confirmation

TRACKED_ALLERGENS = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)

# Keys are written without spaces, hyphens or underscores.
DIET_NAMES = {
    "veg": "veg",
    "vegetarian": "veg",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "nonveg": "nonveg",
    "nonvegetarian": "nonveg",
    "jain": "jain",
}

NUT_ALLERGENS = frozenset({"peanut", "tree_nut"})

ALLERGEN_ALIASES = {
    alias: {allergen}
    for allergen, aliases in {
        "dairy": "milk lactose cheese paneer ghee butter curd yogurt yoghurt cream dahi doodh",
        "gluten": "wheat maida atta suji rava semolina",
        "soy": "soya",
        "peanut": "groundnut peanutbutter mungfali moongphali",
        "tree_nut": "almond cashew walnut pistachio hazelnut pecan badam kaju akhrot pista",
        "egg": "anda",
        "shellfish": "prawn shrimp crab lobster seafood jhinga",
    }.items()
    for alias in aliases.split()
}
ALLERGEN_ALIASES["nut"] = set(NUT_ALLERGENS)  # ambiguous, so block both
ALLERGEN_NAMES = ALLERGEN_ALIASES | {a.replace("_", ""): {a} for a in TRACKED_ALLERGENS}


@dataclass(frozen=True)
class Profile:
    diet: str
    allergens: frozenset[str]
    default_budget: int | None


@dataclass(frozen=True)
class DishFacts:
    veg_type: str
    jain_friendly: bool
    allergens: frozenset[str]


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


def _clean(text: str, separator: str) -> str:
    """Lowercase the text and join its words with the separator."""
    if not isinstance(text, str):
        raise ValueError(f"Expected text, got {text!r}")
    return separator.join(re.findall(r"[^\s_-]+", text.lower()))


def singular(word: str) -> str:
    """Undo simple English plurals: peanuts, dairies, radishes."""
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("shes", "ches", "sses", "xes", "oes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def normalize_diet(text: str) -> str:
    diet = DIET_NAMES.get(_clean(text, ""))
    if diet is None:
        raise ValueError(f"Unknown diet: {text!r}")
    return diet


def _match_phrase(phrase: str) -> set[str]:
    """Tracked allergens named by one phrase, such as "tree nuts" or "soy sauce"."""
    whole = ALLERGEN_NAMES.get(singular(_clean(phrase, "")))
    if whole:
        return whole
    words = {singular(word) for word in re.findall(r"[^\W\d_]+", phrase.lower())}
    matches = set().union(*(ALLERGEN_NAMES.get(word, set()) for word in words - {"nut"}))
    # "cashew nuts" names its nut, so the generic word adds nothing. "nut butter" does not.
    if "nut" in words and not matches & NUT_ALLERGENS:
        matches |= NUT_ALLERGENS
    return matches


def normalize_allergens(allergens: Iterable[str]) -> frozenset[str]:
    """Map names to tracked allergens. Unknown names are kept, blanks are ignored."""
    if isinstance(allergens, str):
        # Looping over "peanut" letter by letter would lose the allergy.
        raise ValueError("Expected a list of allergens, not a single text")
    result: set[str] = set()
    for text in allergens:
        if not isinstance(text, str):
            raise ValueError(f"Expected text, got {text!r}")
        # One entry can hold a list. Split it so "milk, sesame" does not lose the sesame.
        for phrase in re.split(r"[,;/&+\n]|\band\b|\bor\b", text, flags=re.IGNORECASE):
            unknown_name = singular(_clean(phrase, "_"))
            if unknown_name:
                result |= _match_phrase(phrase) or {unknown_name}
    return frozenset(result)


def untracked_allergens(allergens: Iterable[str]) -> frozenset[str]:
    """Allergens the dataset does not label, so callers can warn the user."""
    return normalize_allergens(allergens) - TRACKED_ALLERGENS


def _diet_allows(diet: str, dish: DishFacts) -> bool:
    if dish.veg_type not in ("veg", "egg", "nonveg"):
        raise ValueError(f"Unknown veg_type: {dish.veg_type!r}")
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    return dish.veg_type == "veg"


def check_dish(profile: Profile, dish: DishFacts) -> list[Violation]:
    """Return every reason this user must not be served this dish."""
    violations = []
    diet = normalize_diet(profile.diet)
    if not _diet_allows(diet, dish):
        violations.append(Violation("DIET", f"This dish does not fit a {diet} diet."))
    matches = normalize_allergens(profile.allergens) & normalize_allergens(dish.allergens)
    for allergen in sorted(matches):
        name = allergen.replace("_", " ")
        violations.append(Violation("ALLERGEN", f"This dish contains {name}."))
    return violations


def check_max_total(total: int, max_total: int | None) -> Violation | None:
    """Hard limit the user stated in the request, such as "under 300"."""
    if max_total is None or total <= max_total:
        return None
    return Violation("MAX_TOTAL", f"The total of ₹{total} is above your limit of ₹{max_total}.")


def second_confirmation_reasons(total: int, default_budget: int | None) -> list[str]:
    """Reasons to ask the user to confirm again. These do not block the order."""
    reasons = []
    if total > HIGH_VALUE_LIMIT:
        reasons.append("HIGH_VALUE")
    if default_budget is not None and total > default_budget:
        reasons.append("OVER_BUDGET")
    return reasons
