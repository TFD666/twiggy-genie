import ast
import json
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app.policy import (
    HIGH_VALUE_LIMIT,
    DishFacts,
    Profile,
    Violation,
    check_dish,
    check_max_total,
    normalize_allergens,
    normalize_diet,
    second_confirmation_reasons,
    untracked_allergens,
)

ROOT = Path(__file__).parent.parent
TRACKED = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"]


def profile(diet="nonveg", allergens=()) -> Profile:
    return Profile(diet=diet, allergens=frozenset(allergens), default_budget=None)


def dish(veg_type="veg", jain_friendly=True, allergens=()) -> DishFacts:
    return DishFacts(veg_type=veg_type, jain_friendly=jain_friendly, allergens=frozenset(allergens))


def codes(violations: list[Violation]) -> list[str]:
    return [violation.code for violation in violations]


@pytest.fixture(scope="module")
def dataset() -> list[DishFacts]:
    rows = json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    return [dish(row["veg_type"], row["jain_friendly"], row["allergens"]) for row in rows]


# Diet


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("veg", "veg"),
        ("vegetarian", "veg"),
        (" VEG ", "veg"),
        ("eggetarian", "eggetarian"),
        ("eggitarian", "eggetarian"),
        ("Egg-etarian", "eggetarian"),
        ("nonveg", "nonveg"),
        ("non-veg", "nonveg"),
        ("Non_Veg", "nonveg"),
        ("non vegetarian", "nonveg"),
        ("NON-VEGETARIAN", "nonveg"),
        ("Jain", "jain"),
    ],
)
def test_normalize_diet(text, expected):
    assert normalize_diet(text) == expected


@pytest.mark.parametrize("text", ["vegan", "", "  ", "not veg", "egg", None])
def test_unknown_diet_raises(text):
    with pytest.raises(ValueError):
        normalize_diet(text)
    with pytest.raises(ValueError):
        check_dish(profile(diet=text), dish())


@pytest.mark.parametrize(
    ("diet", "veg_type", "jain_friendly", "allowed"),
    [
        ("veg", "veg", True, True),
        ("veg", "veg", False, True),
        ("veg", "egg", True, False),
        ("veg", "egg", False, False),
        ("veg", "nonveg", True, False),
        ("veg", "nonveg", False, False),
        ("eggetarian", "veg", True, True),
        ("eggetarian", "veg", False, True),
        ("eggetarian", "egg", True, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "nonveg", True, False),
        ("eggetarian", "nonveg", False, False),
        ("nonveg", "veg", True, True),
        ("nonveg", "veg", False, True),
        ("nonveg", "egg", True, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "nonveg", True, True),
        ("nonveg", "nonveg", False, True),
        ("jain", "veg", True, True),
        ("jain", "veg", False, False),
        ("jain", "egg", True, False),
        ("jain", "egg", False, False),
        ("jain", "nonveg", True, False),
        ("jain", "nonveg", False, False),
    ],
)
def test_diet_against_dish(diet, veg_type, jain_friendly, allowed):
    violations = check_dish(profile(diet), dish(veg_type, jain_friendly))
    assert codes(violations) == ([] if allowed else ["DIET"])


@pytest.mark.parametrize("diet", ["veg", "eggetarian", "nonveg", "jain"])
@pytest.mark.parametrize("veg_type", ["vegan", "", "VEG", None])
def test_unknown_veg_type_raises(diet, veg_type):
    with pytest.raises(ValueError):
        check_dish(profile(diet), dish(veg_type))


# Allergens


@pytest.mark.parametrize("allergen", TRACKED)
def test_tracked_allergen(allergen):
    others = [other for other in TRACKED if other != allergen]
    assert codes(check_dish(profile(allergens=[allergen]), dish(allergens=[allergen]))) == ["ALLERGEN"]
    assert check_dish(profile(allergens=[allergen]), dish(allergens=others)) == []
    assert check_dish(profile(allergens=[allergen]), dish()) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("groundnut", {"peanut"}),
        ("milk", {"dairy"}),
        ("lactose", {"dairy"}),
        ("cheese", {"dairy"}),
        ("paneer", {"dairy"}),
        ("ghee", {"dairy"}),
        ("wheat", {"gluten"}),
        ("soya", {"soy"}),
        ("almond", {"tree_nut"}),
        ("cashew", {"tree_nut"}),
        ("walnut", {"tree_nut"}),
        ("pistachio", {"tree_nut"}),
        ("prawn", {"shellfish"}),
        ("shrimp", {"shellfish"}),
        ("crab", {"shellfish"}),
        ("nut", {"peanut", "tree_nut"}),
        # casing, spacing and plurals
        ("Peanuts", {"peanut"}),
        ("  PEANUT ", {"peanut"}),
        ("tree nuts", {"tree_nut"}),
        ("Tree-Nut", {"tree_nut"}),
        ("TREE__NUTS", {"tree_nut"}),
        ("treenuts", {"tree_nut"}),
        ("Ground Nuts", {"peanut"}),
        ("Shell-fish", {"shellfish"}),
        ("shellfishes", {"shellfish"}),
        ("dairies", {"dairy"}),
        ("cheeses", {"dairy"}),
        ("Eggs", {"egg"}),
        ("pistachios", {"tree_nut"}),
        ("pistachioes", {"tree_nut"}),
        ("Nuts", {"peanut", "tree_nut"}),
        # phrases
        ("cashew nuts", {"tree_nut"}),
        ("peanut butter", {"peanut"}),
        ("milk products", {"dairy"}),
        ("peanuts, milk", {"peanut", "dairy"}),
        ("soy sauce", {"soy"}),
        ("gluten-free", {"gluten"}),
        ("pine nuts", {"peanut", "tree_nut"}),
        ("sesame seeds", {"sesame_seed"}),
        # a phrase or list must never lose an allergy
        ("nut butter", {"peanut", "tree_nut", "dairy"}),
        ("nuts, milk", {"peanut", "tree_nut", "dairy"}),
        ("cashews and nuts", {"peanut", "tree_nut"}),
        ("milk, sesame", {"dairy", "sesame"}),
    ],
)
def test_normalize_allergens(text, expected):
    assert normalize_allergens([text]) == expected


@pytest.mark.parametrize(
    ("aliases", "expected"),
    [
        ("butter curd yogurt yoghurt cream dahi doodh", "dairy"),
        ("maida atta suji rava semolina", "gluten"),
        ("hazelnut pecan badam kaju akhrot pista", "tree_nut"),
        ("mungfali moongphali", "peanut"),
        ("anda", "egg"),
        ("lobster seafood jhinga", "shellfish"),
    ],
)
def test_more_aliases(aliases, expected):
    for alias in aliases.split():
        assert normalize_allergens([alias]) == {expected}, alias


@pytest.mark.parametrize("user_allergen", ["nuts", "pine nuts"])
@pytest.mark.parametrize("dish_allergen", ["peanut", "tree_nut"])
def test_nuts_blocks_both_kinds(user_allergen, dish_allergen):
    violations = check_dish(profile(allergens=[user_allergen]), dish(allergens=[dish_allergen]))
    assert codes(violations) == ["ALLERGEN"]


def test_dish_allergens_are_normalized_too():
    assert codes(check_dish(profile(allergens=["peanut"]), dish(allergens=["Ground Nuts"]))) == ["ALLERGEN"]


def test_all_violations_are_returned():
    violations = check_dish(
        profile("veg", ["dairy", "tree nuts", "soy"]),
        dish("nonveg", False, ["dairy", "tree_nut", "gluten"]),
    )
    assert violations == [
        Violation("DIET", "This dish does not fit a veg diet."),
        Violation("ALLERGEN", "This dish contains dairy."),
        Violation("ALLERGEN", "This dish contains tree nut."),
    ]


def test_unknown_allergens_are_kept_and_reported():
    allergens = ["Sesame Seeds", "fish", "citrus", "milk products"]
    assert normalize_allergens(allergens) == {"sesame_seed", "fish", "citrus", "dairy"}
    assert untracked_allergens(allergens) == {"sesame_seed", "fish", "citrus"}
    assert untracked_allergens(TRACKED + ["nuts"]) == frozenset()


def test_normalizing_twice_changes_nothing():
    once = normalize_allergens(["Sesame Seeds", "citrus", "radishes", "nuts", "Tree-Nut"])
    assert normalize_allergens(once) == once


def test_blank_allergens_are_ignored():
    assert normalize_allergens(["", "  ", "-"]) == frozenset()


@pytest.mark.parametrize("bad_input", ["peanut", [None]])
def test_malformed_allergens_raise(bad_input):
    with pytest.raises(ValueError):
        normalize_allergens(bad_input)


# Money


@pytest.mark.parametrize(
    ("total", "max_total", "allowed"),
    [(299, 300, True), (300, 300, True), (301, 300, False), (99999, None, True)],
)
def test_max_total(total, max_total, allowed):
    violation = check_max_total(total, max_total)
    if allowed:
        assert violation is None
    else:
        assert violation.code == "MAX_TOTAL"


@pytest.mark.parametrize(
    ("total", "default_budget", "expected"),
    [
        (2000, None, []),
        (2001, None, ["HIGH_VALUE"]),
        (500, 500, []),
        (501, 500, ["OVER_BUDGET"]),
        (2001, 500, ["HIGH_VALUE", "OVER_BUDGET"]),
        (2001, 3000, ["HIGH_VALUE"]),
    ],
)
def test_second_confirmation_reasons(total, default_budget, expected):
    assert HIGH_VALUE_LIMIT == 2000
    assert second_confirmation_reasons(total, default_budget) == expected


# Real dataset


@pytest.mark.parametrize(
    ("diet", "expected"), [("veg", 2032), ("eggetarian", 2225), ("nonveg", 3000), ("jain", 768)]
)
def test_dataset_dishes_allowed_per_diet(dataset, diet, expected):
    assert sum(check_dish(profile(diet), facts) == [] for facts in dataset) == expected


@pytest.mark.parametrize(
    ("allergen", "expected"),
    [
        ("dairy", 860),
        ("gluten", 732),
        ("soy", 375),
        ("peanut", 372),
        ("tree_nut", 348),
        ("egg", 255),
        ("shellfish", 191),
    ],
)
def test_dataset_dishes_refused_per_allergen(dataset, allergen, expected):
    user = profile("nonveg", [allergen])
    assert sum(check_dish(user, facts) != [] for facts in dataset) == expected


# Module shape


def test_types_are_frozen():
    with pytest.raises(FrozenInstanceError):
        profile().diet = "nonveg"
    with pytest.raises(FrozenInstanceError):
        dish().veg_type = "veg"
    with pytest.raises(FrozenInstanceError):
        Violation("DIET", "x").code = "OK"


def test_policy_imports_only_the_standard_library():
    tree = ast.parse((ROOT / "app" / "policy.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative import of project code"
            imported.add(node.module.split(".")[0])
    assert imported <= sys.stdlib_module_names
