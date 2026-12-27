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


# A message made only of these words gives nothing to search with. Words such as "surprise", "choose",
# "recommend" and "anything" are missing on purpose: they hand the decision to Genie, so it should act.
WISHES = frozenset(  # at least one is needed, because "very good" alone is praise and "accha" means okay
    "something food meal eat hungry breakfast brunch lunch dinner supper snack snacks "
    "kuch kuchh khana khaana bhook bhookh bhuk कुछ खाना भूख लंच डिनर नाश्ता".split()
)
FILLER = WISHES | frozenset(
    "nice good tasty yummy delicious accha acha achha achchha badhiya अच्छा "
    "hi hello hey genie i im id am we us me my a an some to for get give bring find want wanna need would "
    "like love can could you order please pls plz really very so just feel feeling craving "
    "mujhe mujhko hume humein main mai hai hain hoon hu ho lagi raha rahi chahiye chaiye khaane khane ka "
    "ki ke ko mangwa manga mangao do dena de khila khilao dedo karo kar karna yaar bhai bahut sa "
    "मुझे मैं है हूँ लगी चाहिए खाने का की के को दो दे मंगाओ मंगवा खिला बहुत सा".split()
)


def is_vague(text: str) -> bool:
    """Whether the message says only that the user wants food, such as "something nice"."""
    words = set(_plain(text).split())
    return words <= FILLER and not words.isdisjoint(WISHES)


COUNT = (
    r"(?:[1-9]|[1-4]\d|50|one|two|three|four|five|six|seven|eight|nine|ten|a\s?couple|"
    r"ek|do|teen|char|chaar|paanch|panch|एक|दो|तीन|चार|पांच|पाँच)"
)
IT = r"(?:it|that|this|them|those|these|isko|isse|ise|usko|use|इसे|इसको|उसे)"
KARO = r"(?:kar\s?do|kardo|karo|kar\s?dena|kar\s?dijiye|कर\s?दो|करो)"
CART_EDITS = re.compile(
    rf"(?:make|keep|set)\s{IT}\s(?:to\s)?{COUNT}"  # make it two
    rf"|(?:double|triple)(?:\s{IT})?(?:\s{KARO})?|{IT}\sdouble\s{KARO}"  # double it, double kar do
    rf"|(?:(?:add|get|give\sme|i\swant)\s)?(?:{COUNT}\smore|another|another\sone)(?:\sof\s{IT})?"  # one more
    rf"|(?:aur|और)\s{COUNT}(?:\s(?:add|de|daal|dal|दे))?(?:\s(?:{KARO}|do|dena|दो))?"  # aur ek
    rf"|{COUNT}\s(?:aur|और)(?:\s(?:add|de|daal|dal|दे))?(?:\s(?:{KARO}|do|dena|दो))?"  # ek aur
    rf"|{IT}\s{COUNT}\s{KARO}|{COUNT}\s{KARO}"  # isko do kar do
    rf"|remove\s(?:{IT}|{COUNT})|{COUNT}\s(?:less|fewer)|{COUNT}\s(?:kam|कम)\s{KARO}"  # one less
)


def needs_cart(text: str) -> bool:
    """Whether the message only edits what is in the cart, such as "make it two"."""
    words = re.sub(r"^(?:ok|okay|and|please|pls|actually)\s|\s(?:please|pls|yaar|bhai)$", "", _plain(text))
    return CART_EDITS.fullmatch(words) is not None


# The user gives the choice to Genie. Only then may a dish that was never shown enter the cart.
HANDED_OVER = re.compile(
    r"\bsurprise (?:me|us)\b|\bdealers choice\b|\b(?:your|ur) (?:choice|call|pick)\b|\b(?:its )?up to you\b"
    r"|\b(?:you|u|genie) (?:can |just |please )?(?:choose|pick|decide|select)\b"
    r"|\b(?:choose|pick|decide) (?:something |anything |one |a dish )?for (?:me|us)\b"
    r"|\bwhat ?ever (?:you|u|they) (?:like|want|recommend|suggest|think)\b"
    r"|\banything (?:is fine|works|will do|you like|you want)\b"
    r"|\b(?:aap|tum|tu|genie) (?:hi )?(?:choose|decide|select|pick|chuno|chun lo)\b|\b(?:tumhari|aapki|teri) marzi\b"
    r"|\bjo (?:bhi )?(?:tumhe|aapko|tujhe) (?:accha|acha|theek|sahi) lage\b|\bkuch bhi (?:chalega|le aao|mangwa do|mangao)\b"
)
NEGATED = re.compile(r"\b(?:dont|do not|never|not|no|mat|nahi|nahin|without)\b")


def hands_over(text: str) -> bool:
    """Whether the user lets Genie choose, such as "surprise me". "Don't surprise me" does not."""
    words = _plain(text)
    match = HANDED_OVER.search(words)
    return match is not None and not NEGATED.search(words[: match.start()])


def asks_for_more(text: str) -> bool:
    """Whether the user wants other options than the ones they have seen."""
    return bool(
        re.search(
            r"\b(?:more|other|another|different|new) (?:\w+ ){0,2}(?:options?|choices?|places?|dish(?:es)?|restaurants?|ones)\b"
            r"|\b(?:something|anything|what) else\b|\b(?:show|tell|give) (?:me )?more\b"
            r"|\baur (?:kuch |options? |bhi )?(?:dikhao|dikha do|batao|bata do|options?)\b|\bkuch aur\b|^more$",
            _plain(text),
        )
    )


def drops_limit(text: str) -> bool:
    """Whether the user takes back their price limit, such as "forget the budget"."""
    return bool(
        re.search(
            r"\b(?:no|any|forget|ignore|remove|drop|without)(?: \w+)? (?:limit|budget|price)\b"
            r"|\b(?:price|budget|cost|money) (?:does ?nt|does not|is ?nt|is not|no) (?:matter|a problem|an issue|problem|issue)\b"
            r"|\b(?:paise|paison|budget) ki (?:koi )?(?:tension|chinta|fikar) (?:nahi|mat)\b",
            _plain(text),
        )
    )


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


HINGLISH = frozenset(
    "kuch kuchh khana khane hai hain mein ke ka ki ko se kam andar chahiye mujhe muje nahi nahin aur kya bhi "
    "karo kar kardo dikhao batao wala wali accha acha bhai yaar haan ji mera meri mere abhi jaldi sabse sasta "
    "teekha meetha bhook bhookh lagi raha rahi ho hoon hu koi thoda zyada bahut manga mangwa dedo".split()
)


def language_of(text: str) -> str | None:
    """The language of a message: English, Hinglish or Hindi. None for another script."""
    letters = [char for char in text if char.isalpha()]
    if any("\u0900" <= char <= "\u097f" for char in letters):
        return "Hindi"
    if any(ord(char) > 0x24F for char in letters):
        return None
    return "Hinglish" if set(re.findall(r"[a-z]+", text.lower())) & HINGLISH else "English"
