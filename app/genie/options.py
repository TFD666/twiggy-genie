"""Finds dishes for show_options, and turns them into the numbered cards the user picks from.

Everything on a card comes from our MCP server. The model only chooses the filters, the labels and the intro.
"""

import re
from collections import Counter
from collections.abc import Awaitable, Callable

from app.genie.mcp_client import ToolFailed

MAX_SECTIONS = 4
CARDS_PER_SECTION = 6
INSTEAD = "What you can have instead"
FILTERS = ("min_spice", "max_spice", "max_eta_minutes", "min_rating", "max_price", "veg_only")
SORTS: dict[str, Callable[[dict], tuple]] = {
    "best": lambda card: (-card["rating"], card["price"]),
    "cheapest": lambda card: (card["price"], -card["rating"]),
    "fastest": lambda card: (card["eta_minutes"] or 999, -card["rating"]),
}

# Words for a mood. No dish is called "spicy", so searching for one finds nothing.
HOT = frozenset({"spicy", "spice", "hot", "teekha", "tikha", "teekhi", "tikhi", "masaledar"})
MOODS = HOT | frozenset(
    "mild light lighter cheap cheaper tasty good nice best something anything food dish dishe meal snack "
    "breakfast lunch dinner khana".split()
)

Call = Callable[[str, dict], Awaitable[dict]]  # runs one MCP tool


def words(text: str) -> set[str]:
    """Lowercase words without a simple plural s, so "dosas" finds "Dosa"."""
    return {
        word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
        for word in re.findall(r"[^\W_]+", str(text).lower())
    }


def base_name(name: str) -> str:
    """The dish without its size: "Masala Dosa (Large)" is a Masala Dosa."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name)


def without_moods(section: dict) -> dict:
    """The section with only food in its query. "Spicy noodles" searches noodles, with some spice."""
    asked = re.findall(r"[^\W_]+", str(section.get("query") or ""))
    food = [word for word in asked if not words(word) & MOODS]
    if len(food) == len(asked):
        return section
    is_hot = any(words(word) & HOT for word in asked)
    return section | {"query": " ".join(food)} | ({"min_spice": section.get("min_spice") or 3} if is_hot else {})


def whole_number(value: object, default: int, highest: int) -> int:
    return min(max(int(value), 1), highest) if isinstance(value, (int, float)) else default


def _card(dish: dict, place: dict) -> dict:
    return {
        "id": dish["id"],
        "name": dish["name"],
        "restaurant_id": place["id"],
        "restaurant": place["name"],
        "cuisine": place["cuisine"],
        "price": dish["price"],
        "veg_type": dish["veg_type"],
        "spice_level": dish["spice_level"],
        "rating": dish["rating"],
        "eta_minutes": dish.get("eta_minutes"),
        "allergens": dish["allergens"],
    }


def _filters(section: dict, wishes: dict, quantity: int) -> dict:
    """The section's own filters, with the user's wishes for everything it does not set.

    The model often fills in 0 for what it does not need, so 0 counts as not set.
    """
    filters = {key: value for key in FILTERS if (value := section.get(key) or wishes.get(key))}
    if limit := wishes.get("max_total"):  # the limit is for the whole order
        filters["max_price"] = max(1, min(filters.get("max_price") or limit, limit // quantity))
    return filters


def _fits(card: dict, filters: dict, query: str) -> bool:
    """The same filters for a menu, which our server cannot filter."""
    return (
        words(query) <= words(card["name"])
        and card["price"] <= filters.get("max_price", card["price"])
        and filters.get("min_spice", 0) <= card["spice_level"] <= filters.get("max_spice", 5)
        and (card["veg_type"] == "veg" or not filters.get("veg_only"))
    )


async def _find(call: Call, section: dict, filters: dict) -> tuple[list[dict], str]:
    """The cards one section could show, and what to say when there are none."""
    query = str(section.get("query") or "").strip()
    if id := section.get("restaurant_id"):
        menu = await call("get_menu", {"restaurant_id": str(id)})
        name = menu["restaurant"]["name"]
        if not menu["restaurant"]["is_open"]:
            return [], f"{name} is closed right now."
        cards = [_card(dish, menu["restaurant"]) for dish in menu["dishes"]]
        return [card for card in cards if _fits(card, filters, query)], f"{name} has nothing else that fits."

    subject = {key: section[key] for key in ("query", "cuisine") if section.get(key)}
    found = await call("search_restaurants", subject | filters | {"limit": 20})
    # A query such as "biryani" also finds "Biryani Cafe 72", which may not cook any. Only a full
    # restaurant name counts, and those have a number.
    by_name = any(char.isdigit() for char in query)
    cards = [
        _card(dish, place)
        for place in found["restaurants"]
        for dish in place["dishes"]
        if dish["matched_on"] != "RESTAURANT_NAME" or by_name
    ]
    if cards or not subject:
        return cards, "Nothing in the city fits all of that right now."
    wanted = query or section["cuisine"]
    everything = await call("search_restaurants", subject | {"limit": 20}) if filters else found
    exists = [d for p in everything["restaurants"] for d in p["dishes"] if d["matched_on"] != "RESTAURANT_NAME"]
    removed = everything["removed"]
    if exists:
        return [], f"There is {wanted} in {found['city']}, but none that fits everything you asked for."
    if removed["allergen"]:
        return [], f"Every {wanted} in {found['city']} has something you are allergic to."
    if removed["diet"]:
        return [], f"No {wanted} in {found['city']} fits your diet."
    if removed["closed"]:
        return [], f"The places with {wanted} are closed right now."
    return [], f"No menu in {found['city']} has {wanted}."


def _choose(cards: list[dict], shown: dict[str, dict], more: bool, named: bool) -> list[dict]:
    """Up to 6 different dishes. One dish from several places only when the user named it."""
    if more:  # nothing twice, and dishes they have not seen from anyone come first
        seen = {base_name(dish["name"]) for dish in shown.values()}
        cards = [card for card in cards if card["id"] not in shown]
        cards.sort(key=lambda card: base_name(card["name"]) in seen)
    picked, rest, bases = [], [], set()
    for card in cards:
        base = base_name(card["name"])
        (rest if base in bases else picked).append(card)
        bases.add(base)
    if named:
        places = {(base_name(card["name"]), card["restaurant_id"]) for card in picked}
        for card in rest:
            place = base_name(card["name"]), card["restaurant_id"]
            if place not in places:
                picked.append(card)
                places.add(place)
    return picked[:CARDS_PER_SECTION]


def _is_avoided(card: dict, avoid: list[set[str]]) -> bool:
    return any(bad and bad <= words(card["name"]) | words(card["cuisine"]) for bad in avoid)


async def _alternatives(call: Call, wishes: dict, avoid: list[set[str]], quantity: int) -> list[dict]:
    """Other dishes this user can have. A wish for spice or speed may go, a limit or a diet never."""
    limits = {key: wishes[key] for key in ("max_total", "max_price", "veg_only") if wishes.get(key)}
    for kept in (wishes, limits):
        found = await call("search_restaurants", _filters({}, kept, quantity) | {"limit": 20})
        cards = [_card(dish, place) for place in found["restaurants"] for dish in place["dishes"]]
        cards = [card for card in cards if not _is_avoided(card, avoid)]
        if cards:
            return sorted(cards, key=lambda card: (card["cuisine"] == "Desserts", *SORTS["best"](card)))
    return []


async def find_options(
    call: Call,
    sections: list[dict],
    wishes: dict,
    shown: dict[str, dict],
    more: bool,
    said: str,
    instead: bool = True,
) -> list[dict]:
    """Search for every section. When none has a dish, a last section shows what the user can have instead.

    Raises NOTHING_FOUND when there is nothing at all, or when `instead` is off.

    `said` is what the user wrote so far. A dish is named only when its words are in there.
    """
    avoid = [words(name) for name in wishes.get("avoid", [])]
    found = []
    for section in map(without_moods, sections[:MAX_SECTIONS]):
        quantity = whole_number(section.get("quantity"), 1, 50)
        cards, problem = await _find(call, section, _filters(section, wishes, quantity))
        cards = [card for card in cards if not _is_avoided(card, avoid)]
        found.append((section, quantity, cards, problem))

    # A cart holds one restaurant, so places that can serve more of the sections come first.
    with_food = [cards for _, _, cards, _ in found if cards]
    serves = Counter(id for cards in with_food for id in {card["restaurant_id"] for card in cards})
    result, number = [], 0
    for section, quantity, cards, problem in found:
        query = words(section.get("query") or "")
        named = bool(query) and query <= words(said) and any(query <= words(base_name(c["name"])) for c in cards)
        order = SORTS.get(section.get("sort"), SORTS["best"])
        # "Dinner" or "surprise me" means a meal, so sweets come last unless the section asks for them.
        is_open = not any(section.get(key) for key in ("query", "cuisine", "restaurant_id"))
        cards.sort(
            key=lambda card: (
                is_open and card["cuisine"] == "Desserts",
                -serves[card["restaurant_id"]],
                *order(card),
            )
        )
        chosen = _choose(cards, shown, more, named)
        dishes = []
        for card in chosen:
            number += 1
            has_all = len(with_food) > 1 and serves[card["restaurant_id"]] == len(with_food)
            dishes.append(card | {"number": number, "quantity": quantity, "has_all": has_all})
        if cards and not chosen:
            problem = "There is nothing new to show for this right now."
        label = " ".join(str(section.get("label") or section.get("query") or "Options").split())[:60]
        result.append({"label": label, "dishes": dishes, "note": None if dishes else problem})
    if not number:
        quantity = max(quantity for _, quantity, _, _ in found)
        others = await _alternatives(call, wishes, avoid, quantity) if instead else []
        dishes = [
            card | {"number": number, "quantity": quantity, "has_all": False}
            for number, card in enumerate(_choose(others, shown, more, named=False), 1)
        ]
        if not dishes:
            problems = " ".join(dict.fromkeys(section["note"] for section in result))
            raise ToolFailed(f"NOTHING_FOUND: {problems} No other dish fits either.")
        result.append({"label": INSTEAD, "dishes": dishes, "note": None})
    return result
