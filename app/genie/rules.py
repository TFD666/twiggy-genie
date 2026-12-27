"""Rules that code decides, never the model. Pure functions."""

import re

YES = frozenset(
    {
        "yes", "y", "yes please", "yeah", "yep", "confirm", "confirm order", "place it",
        "place the order", "go ahead", "haan", "haan ji", "ha", "ji haan", "order kar do",
        "हाँ", "हां", "हाँ जी", "हां जी", "जी हाँ", "जी हां",  # what Hindi speech recognition writes
    }
)
NO = frozenset(
    {
        "no", "n", "nope", "nah", "no thanks", "no thank you", "not now", "stop", "cancel",
        "cancel it", "cancel order", "cancel the order", "dont", "dont order", "do not order",
        "nahi", "nahin", "nahi chahiye", "rehne do", "mat karo",
        "नहीं", "नही", "जी नहीं", "नहीं चाहिए", "रहने दो", "मत करो",
    }
)


def _plain(text: str) -> str:
    """Lowercase, without punctuation or extra spaces."""
    text = re.sub(r"['’]", "", text.lower())
    # \w leaves out the Hindi vowel signs, so the range adds them. It ends before the full stop "।".
    return " ".join(re.sub(r"[^\w\s\u0900-\u0963]|_", " ", text).split())


def is_clear_yes(text: str) -> bool:
    return _plain(text) in YES


def is_clear_no(text: str) -> bool:
    return _plain(text) in NO


def ends_in_question(text: str) -> bool:
    """Also when an emoji, a quote or a bracket follows the question mark."""
    return re.search(r"\?\W*$", text) is not None


def without_last_question(text: str) -> str:
    """The text up to the questions it ends with, which can leave nothing."""
    while ends_in_question(text):
        text = re.sub(r"[^.!?।\n]*\?\W*$", "", text).rstrip()
    return text


CURRENCY = r"(?:₹|(?:rs|inr|rupees?|rupaye|rupaiye)(?![a-z])\.?)"
NUMBER = r"(?<![\d.,])(\d[\d,]*(?:\.\d+)?)(k\b)?"
# A number followed by one of these is a time, distance, rating or quantity, not money.
UNIT = (
    r"\s*-?\s*(?:min|minutes?|mins|minat|hours?|hrs?|ghante|sec|seconds?|days?|km|kms|m|met(?:er|re)s?"
    r"|stars?|ratings?|kcal|cal|calories|g|grams?|ml|people|persons?|log|items?|dish(?:es)?|plates?"
    r"|pieces?|pcs|portions?|servings?|restaurants?|each|per|apiece)\b"
)
BEFORE = r"\b(?:under|below|less\s+than|within|max(?:imum)?|up\s?to)\b[\s:]*(?:of\s+|is\s+)?"
AFTER = r"(?:se\s+kam|ke\s+(?:andar|under)|max(?:imum)?)\b"
LIMITS = (
    # under 300, max ₹300, below 300 rupees
    re.compile(
        rf"{BEFORE}(?P<before>{CURRENCY})?\s*{NUMBER}(?!\d|[.,]\d)"
        rf"(?!(?:\s*{CURRENCY})?{UNIT})(?P<after>\s*{CURRENCY})?"
    ),
    # 300 se kam, ₹300 ke andar, 300 max. In "chicken 65 max 300" the max belongs to the 300.
    re.compile(
        rf"(?P<before>{CURRENCY})?\s*{NUMBER}(?P<after>\s*{CURRENCY})?\s*(?:/-)?\s*"
        rf"{AFTER}(?!\s*{CURRENCY}?\s*\d)"
    ),
)
# Without ₹ or rupees, a number this small is more likely a quantity, rating or time.
# One dish can be ordered at most 50 times, and the cheapest dish costs more than this.
SMALLEST_BARE_LIMIT = 51


def stated_limit(text: str) -> int | None:
    """The price limit in a message, such as "under 300" or "150 se kam". The lowest wins."""
    limits = []
    for pattern in LIMITS:
        for match in pattern.finditer(text.lower()):
            amount = float(match[2].replace(",", "")) * (1000 if match[3] else 1)
            if match["before"] or match["after"] or amount >= SMALLEST_BARE_LIMIT:
                limits.append(int(amount))
    return min((limit for limit in limits if limit > 0), default=None)


def allowed_max_total(requested: object, message: str, cart_limit: int | None) -> object:
    """The max_total to send, whatever the model asked for.

    A limit in the message always applies. Without one, the model may raise the cart's limit only
    to a number the user wrote.
    """
    limit = stated_limit(message)
    if limit is None:
        numbers = {int(number.replace(",", "")) for number in re.findall(r"\d[\d,]*", message)}
        if requested is None or cart_limit is None or requested in numbers:
            return requested
        limit = cart_limit
    if isinstance(requested, int) and requested <= limit:
        return requested
    return limit
