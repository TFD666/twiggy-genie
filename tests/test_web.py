"""The real page in a real browser, with the scripted model. No Gemini calls.

Needs requirements-dev.txt. Windows uses the installed Edge, other systems need
"playwright install chromium" once.
"""

import re
import sys
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage
from playwright.sync_api import Page, expect, sync_playwright
from sqlalchemy import all_, func, select

from app import api, chat, main
from app.commerce import cart
from app.commerce.simulator import advance_due_orders
from app.db import transaction
from app.models import Dish, Order, Restaurant, User
from tests.test_genie import (  # noqa: F401  (model and server are fixtures)
    ADD_DOSA,
    CHICKEN,
    DOSA,
    IDLI,
    PREVIEW,
    REASON,
    calls,
    model,
    server,
)

pytestmark = pytest.mark.usefixtures("seeded_db")

expect.set_options(timeout=15_000)  # a busy computer can be slow, and passing checks do not wait

DOSA_NAME = "Mysore Masala Dosa"
PARTY = ("add_to_cart", {"dish_id": DOSA, "quantity": 8, "mode": "set"})  # 2,744, so two yeses
INJECTION = "<script>window.hacked = 1</script><img src=x onerror='window.hacked = 1'>"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge" if sys.platform == "win32" else None)
        yield browser
        browser.close()


@pytest.fixture
def open_page(browser, server, model, monkeypatch):  # noqa: F811
    """Opens the start page in a fresh browser profile. Afterwards, checks that nothing broke."""
    monkeypatch.setattr(api, "ORDER_POLL_SECONDS", 0.1)
    contexts, problems = [], []

    def create(width=1440, height=900, **options) -> Page:
        context = browser.new_context(viewport={"width": width, "height": height}, **options)
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(15_000)
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on(
            "console",
            lambda message: problems.append(message.text)
            # The browser also logs every refused request, such as the 401 before a login.
            if message.type == "error" and "Failed to load resource" not in message.text
            else None,
        )
        page.goto(server.url)
        return page

    yield create
    for context in contexts:
        context.close()
    assert problems == []  # script errors and everything the security policy blocked


@pytest.fixture
def page(open_page):
    """Logged in with the Bengaluru demo: veg, peanut allergy."""
    return log_in(open_page())


def log_in(page: Page, profile="bengaluru") -> Page:
    page.locator(f"[data-profile={profile}]").click()
    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator("#cart")).to_contain_text("Nothing here yet")
    return page


def ask(page: Page, message: str) -> None:
    page.get_by_label("Message to Genie").fill(message)
    page.get_by_role("button", name="Send").click()
    wait_for_reply(page)


def wait_for_reply(page: Page) -> None:
    expect(page.locator("#send")).to_be_enabled()


def show_preview(page: Page, model, *changes) -> None:  # noqa: F811
    model.script = [calls(*(changes or [ADD_DOSA]), PREVIEW)]
    ask(page, "a dosa please")
    expect(waiting_card(page)).to_be_visible()


def waiting_card(page: Page):
    return page.locator(".preview:not(.closed)")


def user_messages(page: Page) -> list[str]:
    return [text.removeprefix("You: ") for text in page.locator(".from-user").all_text_contents()]


def user_id(page: Page):
    return page.evaluate("fetch('/api/me').then((r) => r.json()).then((me) => me.id)")


def count_orders(page: Page) -> int:
    with transaction() as session:
        query = select(func.count()).select_from(Order).where(Order.user_id == user_id(page))
        return session.scalar(query)


def advance(page: Page, steps=1) -> None:
    """Move this user's orders on, as the simulator would."""
    for _ in range(steps):
        with transaction() as session:
            query = select(func.max(Order.next_transition_at)).where(Order.user_id == user_id(page))
            advance_due_orders(session, session.scalar(query) + timedelta(seconds=1))


# Logging in


def test_demo_login_keeps_the_token_away_from_scripts(open_page):
    page = log_in(open_page(), "mumbai")
    expect(page.locator("#profile-text")).to_have_text("Demo user: Mumbai, Jain, no allergies")
    [cookie] = page.context.cookies()
    assert cookie["name"] == api.COOKIE_NAME and cookie["httpOnly"]
    stored = page.evaluate("[document.cookie, JSON.stringify(localStorage), JSON.stringify(sessionStorage)]")
    assert stored[0] == "" and cookie["value"] not in "".join(stored)
    page.goto(page.url.replace("/app", "/"))  # logged in already, so the start page moves on
    expect(page.locator("#empty")).to_be_visible()


def test_sign_up_with_location_then_log_in(open_page):
    page = open_page(geolocation={"latitude": 12.98, "longitude": 77.6}, permissions=["geolocation"])
    email, password = f"{datetime.now().timestamp()}@example.com", "correct horse battery"
    page.get_by_role("button", name="Create an account").click()
    form = page.locator("#signup")
    form.get_by_label("Email").fill(email)
    form.get_by_label("Password").fill(password)
    form.get_by_label("Name").fill("Asha")
    form.get_by_label("Non-veg").check()
    form.get_by_label("Soy").check()
    form.get_by_label("Other allergies").fill("sesame, mustard")
    form.get_by_role("button", name="Use my location").click()
    expect(form.get_by_text("Location added")).to_be_visible()
    form.get_by_label("Address").fill("12 MG Road")
    form.get_by_label("Usual budget").fill("600")
    form.get_by_role("button", name="Create account").click()
    expect(page.locator("#profile-text")).to_have_text("Asha: Bengaluru, Non-veg, no mustard, sesame, soy")
    me = page.evaluate("fetch('/api/me').then((r) => r.json())")
    assert (me["lat"], me["lng"], me["address"], me["default_budget"]) == (12.98, 77.6, "12 MG Road", 600)

    page.locator("#edit-profile").click()
    page.get_by_role("button", name="Log out").click()
    expect(page.get_by_role("heading", name="Log in")).to_be_visible()
    login = page.locator("#login")
    login.get_by_label("Email").fill(email)
    login.get_by_label("Password").fill("wrong password")
    login.get_by_role("button", name="Log in").click()
    expect(page.locator("#notice")).to_contain_text("password")
    login.get_by_label("Password").fill(password)
    login.get_by_role("button", name="Log in").click()
    expect(page.locator("#profile-text")).to_contain_text("Asha")


def test_editing_the_profile_disables_a_waiting_preview(page, model):  # noqa: F811
    show_preview(page, model)
    page.locator("#edit-profile").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Peanut")).to_be_checked()
    dialog.get_by_label("Egg", exact=True).check()
    dialog.get_by_label("Address").fill("5 Church Street")
    dialog.get_by_role("button", name="Save").click()
    expect(page.locator("#profile-text")).to_have_text("Demo user: Bengaluru, Veg, no egg, peanut")
    expect(page.locator(".preview")).to_contain_text("Your profile changed")
    expect(page.get_by_role("button", name="Yes, place order")).to_be_disabled()

    page.locator("#edit-profile").click()  # another city clears the address of the old one
    dialog.get_by_label("City").select_option("Pune")
    expect(dialog.get_by_label("Address")).to_have_value("")
    dialog.get_by_role("button", name="Save").click()
    expect(page.locator("#profile-text")).to_contain_text("Pune")


# Ordering


def test_order_with_steps_dish_button_yes_and_tracker(page, model):  # noqa: F811
    model.script = [
        calls(("search_restaurants", {"query": "dosa"}), text="Let me look."),
        calls(("get_menu", {"restaurant_id": "R001"})),
        calls(("ask_user", {"question": "Which one?", "dish_ids": [DOSA, IDLI]})),
    ]
    ask(page, "something South Indian")
    steps = page.locator(".steps")
    expect(steps).not_to_have_attribute("open", re.compile(".*"))  # folded away, but still there
    steps.locator("summary").click()
    expect(steps.locator("li").first).to_have_text(
        re.compile(r"^Searched for dosa: 71 matching dishes, showing \d+ restaurants, (\d+\.\d|under 0\.1) s$")
    )
    reply = page.locator(".reply")
    assert "Let me look" not in reply.inner_text()  # a working note, taken back by text_reset
    expect(reply.locator("> p")).to_have_text("Which one?")  # the dishes are buttons, not text too
    offers = reply.locator(".dishes button")
    expect(offers).to_have_count(2)
    expect(offers.first.get_by_role("img", name="Veg", exact=True)).to_be_visible()

    model.script = [calls(ADD_DOSA, PREVIEW)]
    offers.first.click()
    card = waiting_card(page)
    expect(card).to_contain_text(f"1 × {DOSA_NAME}")
    for text in ("₹343", "Bengaluru city centre (default)", "minutes"):
        expect(card).to_contain_text(text)
    expect(page.get_by_text(REASON)).to_be_visible()
    expect(page.locator("#cart .total")).to_contain_text("₹343")
    assert count_orders(page) == 0

    card.get_by_role("button", name="Yes, place order").click()
    order = page.locator("#order")
    expect(order.get_by_role("heading")).to_have_text("Order placed")
    wait_for_reply(page)
    assert user_messages(page) == ["something South Indian", DOSA_NAME, "yes"]
    expect(page.get_by_role("button", name="Yes, place order")).to_be_disabled()
    expect(page.locator("#cart")).to_contain_text("Nothing here yet")
    assert count_orders(page) == 1

    expect(order.get_by_role("button", name="Cancel order")).to_be_visible()
    for status, leaves in (("Restaurant accepted", 2), ("Being prepared", 3), ("On the way", 4), ("Delivered", 5)):
        advance(page)
        expect(order.get_by_role("heading")).to_have_text(status)
        expect(order.locator(".reached")).to_have_count(leaves)
    expect(order.get_by_role("button")).to_have_count(0)
    expect(page.locator("#status")).to_have_text("Your order: Delivered")


def test_order_that_needs_two_yeses(page, model):  # noqa: F811
    show_preview(page, model, PARTY)
    expect(waiting_card(page)).to_contain_text("needs a second yes")
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    second = page.get_by_role("region", name="Second confirmation")
    expect(second).to_contain_text("Nothing is ordered yet. Please confirm once more")
    expect(second).to_contain_text("It is a large order.")
    expect(second).to_have_css("border-top-color", "rgb(179, 38, 30)")
    expect(second.get_by_role("button").first).to_have_text("Not now")  # a double click is a no
    wait_for_reply(page)
    assert count_orders(page) == 0
    second.get_by_role("button", name="Yes, place order").click()
    expect(page.locator("#order")).to_contain_text("₹2,744")
    wait_for_reply(page)
    expect(page.locator(".preview.closed")).to_have_count(2)
    assert count_orders(page) == 1 and user_messages(page)[-2:] == ["yes", "yes"]


def test_not_now(page, model):  # noqa: F811
    show_preview(page, model)
    waiting_card(page).get_by_role("button", name="Not now").click()
    expect(page.locator(".preview.closed")).to_contain_text("Answered")
    wait_for_reply(page)
    assert user_messages(page)[-1] == "no" and count_orders(page) == 0
    expect(page.locator("#cart")).to_contain_text(DOSA_NAME)  # the cart stays
    expect(page.locator("#order")).to_be_hidden()


def test_same_dish_from_two_restaurants_sends_the_restaurant_too(page, model):  # noqa: F811
    with transaction() as session:
        query = (
            select(Dish.id, Restaurant.name)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .where(Dish.name == "Idli Sambar", Restaurant.city == "Bengaluru", Restaurant.is_open)
            .where("peanut" != all_(Dish.allergens))
            .order_by(Dish.id)
        )
        found = session.execute(query).all()[:2]
        menus = [session.get_one(Dish, id).restaurant_id for id, _ in found]
    model.script = [
        calls(*(("get_menu", {"restaurant_id": id}) for id in menus)),
        calls(("ask_user", {"question": "From where?", "dish_ids": [id for id, _ in found]})),
    ]
    ask(page, "idli")
    model.script = [AIMessage("Sure.")]
    page.locator(".dishes button").nth(1).click()
    wait_for_reply(page)
    assert user_messages(page)[-1] == f"Idli Sambar from {found[1].name}"


def test_cancelling_takes_two_clicks(page, model):  # noqa: F811
    show_preview(page, model)
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    order = page.locator("#order")
    order.get_by_role("button", name="Cancel order").click()
    expect(order.get_by_role("button", name="Keep order")).to_be_focused()
    order.get_by_role("button", name="Keep order").click()
    order.get_by_role("button", name="Cancel order").click()
    order.get_by_role("button", name="Yes, cancel it").click()
    expect(order.get_by_role("heading")).to_have_text("Order cancelled")
    expect(order.locator(".twig li")).to_have_text([re.compile("Order placed"), re.compile("Cancelled")])


def test_cancelling_too_late(page, model, monkeypatch):  # noqa: F811
    show_preview(page, model)
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    order = page.locator("#order")
    order.get_by_role("button", name="Cancel order").click()
    monkeypatch.setattr(api, "ORDER_POLL_SECONDS", 60)  # so the page has not heard of it yet
    page.wait_for_timeout(300)
    advance(page, 2)
    order.get_by_role("button", name="Yes, cancel it").click()
    expect(page.locator("#order-notice")).to_be_visible()
    expect(order.get_by_role("heading")).not_to_have_text("Order cancelled")


# Reloading


def test_reload_restores_the_waiting_preview_and_the_order(page, model):  # noqa: F811
    show_preview(page, model)
    page.reload()
    card = waiting_card(page)
    expect(card).to_contain_text(DOSA_NAME)
    expect(page.locator(".reply")).to_have_count(1)
    expect(page.locator(".reply > p")).to_have_text(REASON)  # and not the preview as text too
    expect(page.locator("#cart")).to_contain_text(DOSA_NAME)
    assert user_messages(page) == ["a dosa please"]
    card.get_by_role("button", name="Yes, place order").click()
    expect(page.locator("#order").get_by_role("heading")).to_have_text("Order placed")
    wait_for_reply(page)

    page.reload()
    expect(page.locator("#order").get_by_role("heading")).to_have_text("Order placed")
    expect(page.locator(".from-user")).to_have_count(2)
    expect(page.locator(".preview")).to_have_count(0)
    advance(page)  # and it is live again
    expect(page.locator("#order").get_by_role("heading")).to_have_text("Restaurant accepted")


def test_reload_in_the_middle_of_two_yeses(page, model):  # noqa: F811
    show_preview(page, model, PARTY)
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    expect(page.locator(".preview.second")).to_be_visible()
    wait_for_reply(page)
    page.reload()
    expect(waiting_card(page)).to_contain_text("It is a large order.")
    assert count_orders(page) == 0


def test_reload_after_the_cart_changed_elsewhere(page, model):  # noqa: F811
    show_preview(page, model)
    with transaction() as session:
        cart.add_to_cart(session, user_id(page), IDLI)
    page.reload()
    expect(page.locator(".preview.closed")).to_contain_text("Your cart changed")


def test_preview_expires(page, model):  # noqa: F811
    page.clock.install()
    show_preview(page, model)
    page.clock.fast_forward("09:30")
    expect(waiting_card(page)).to_be_visible()
    page.clock.fast_forward("00:40")
    expect(page.locator(".preview.closed")).to_contain_text("expired")


def test_new_chat(page, model):  # noqa: F811
    show_preview(page, model)
    page.get_by_role("button", name="New chat").click()
    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator(".from-user, .preview")).to_have_count(0)
    page.reload()
    expect(page.locator("#empty")).to_be_visible()
    expect(page.locator("#cart")).to_contain_text(DOSA_NAME)  # the cart belongs to the user

    examples = page.locator("#examples button")
    expect(examples).to_have_count(4)
    model.script = [AIMessage("Here you go.")]
    examples.nth(1).click()
    wait_for_reply(page)
    assert user_messages(page) == ["Kuch spicy khana hai, 400 ke andar"]


# Cart


def test_cart_buttons_disable_a_waiting_preview(page, model):  # noqa: F811
    show_preview(page, model)
    more = page.get_by_role("button", name=f"One more {DOSA_NAME}")
    more.click()
    expect(page.locator("#cart .total")).to_contain_text("₹686")
    expect(more).to_be_focused()  # rebuilding the list must not lose the keyboard
    expect(page.locator(".preview.closed")).to_contain_text("Your cart changed")
    expect(page.get_by_role("button", name="Yes, place order")).to_be_disabled()
    page.get_by_role("button", name=f"One less {DOSA_NAME}").click()
    expect(page.locator("#cart .total")).to_contain_text("₹343")
    page.get_by_role("button", name=f"Remove {DOSA_NAME}").click()
    expect(page.locator("#cart")).to_contain_text("Nothing here yet")
    assert count_orders(page) == 0


def test_review_order_from_the_cart(page, model):  # noqa: F811
    show_preview(page, model)
    page.get_by_role("button", name=f"One more {DOSA_NAME}").click()
    expect(page.locator("#cart .total")).to_contain_text("₹686")
    model.script = [calls(PREVIEW)]
    page.get_by_role("button", name="Review order").click()
    expect(waiting_card(page)).to_contain_text("₹686")


def test_closed_restaurant(page, model):  # noqa: F811
    def set_open(is_open):
        with transaction() as session:
            session.get_one(Restaurant, "R001").is_open = is_open

    show_preview(page, model)
    set_open(False)
    try:
        page.get_by_role("button", name=f"One more {DOSA_NAME}").click()
        expect(page.locator("#cart")).to_contain_text("is closed right now")
        page.reload()
        expect(page.locator("#cart")).to_contain_text("so this cart cannot be ordered")
        expect(page.get_by_role("button", name="Review order")).to_be_disabled()
    finally:
        set_open(True)


def test_veg_and_nonveg_marks(open_page, model):  # noqa: F811
    page = log_in(open_page(), "chennai")
    with transaction() as session:
        session.get_one(User, user_id(page)).city = "Bengaluru"
    chicken = ("add_to_cart", {"dish_id": CHICKEN, "quantity": 1, "mode": "set"})
    show_preview(page, model, ADD_DOSA, chicken)
    for place in (waiting_card(page), page.locator("#cart")):
        expect(place.get_by_role("img", name="Veg", exact=True)).to_have_count(1)
        expect(place.get_by_role("img", name="Non-veg")).to_have_count(1)


# When things go wrong


def test_text_is_never_run_as_html(page, model):  # noqa: F811
    with transaction() as session:
        session.get_one(User, user_id(page)).name = INJECTION
        session.get_one(Dish, DOSA).name = INJECTION
    try:
        page.reload()
        expect(page.locator("#profile-text")).to_contain_text(INJECTION)
        model.script = [
            calls(("get_menu", {"restaurant_id": "R001"})),
            calls(("ask_user", {"question": INJECTION, "dish_ids": [DOSA]})),
        ]
        ask(page, INJECTION)
        expect(page.locator(".dishes button")).to_contain_text(INJECTION)
        show_preview(page, model)
        expect(waiting_card(page)).to_contain_text(INJECTION)
        expect(page.locator("#cart")).to_contain_text(INJECTION)
        waiting_card(page).get_by_role("button", name="Yes, place order").click()
        expect(page.locator("#order")).to_contain_text(INJECTION)
        wait_for_reply(page)
        assert page.evaluate("window.hacked") is None
        assert page.locator("body script, img[src=x]").count() == 0
    finally:
        with transaction() as session:
            session.get_one(Dish, DOSA).name = DOSA_NAME


def test_rate_limit_gives_the_message_and_the_card_back(page, model, monkeypatch):  # noqa: F811
    show_preview(page, model)
    monkeypatch.setattr(chat.chat_limiter, "limit", 1)
    ask(page, "make it two")
    expect(page.locator("#chat-notice")).to_contain_text(re.compile(r"try again in \d+ seconds"))
    expect(page.get_by_label("Message to Genie")).to_have_value("make it two")
    assert user_messages(page) == ["a dosa please"]
    expect(waiting_card(page).get_by_role("button", name="Yes, place order")).to_be_enabled()


def test_model_error(page, model, caplog):  # noqa: F811
    model.script = [RuntimeError("boom")]
    ask(page, "hello")
    expect(page.locator("#chat-notice")).to_contain_text("Something went wrong")
    model.script = [AIMessage("Hello!")]
    ask(page, "hello again")
    expect(page.locator("#chat-notice")).to_be_hidden()
    expect(page.locator(".reply").last).to_contain_text("Hello!")


def test_no_connection(page, model):  # noqa: F811
    show_preview(page, model)
    page.context.set_offline(True)
    page.get_by_role("button", name=f"One more {DOSA_NAME}").click()
    expect(page.locator("#cart .notice")).to_contain_text("could not reach the server")
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    expect(page.locator("#chat-notice")).to_contain_text("could not reach the server")
    page.context.set_offline(False)
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    expect(page.locator("#order").get_by_role("heading")).to_have_text("Order placed")


def test_stream_that_breaks_can_be_reloaded(page, model):  # noqa: F811
    model.script = [AIMessage("The whole answer.")]
    half = 'event: text_delta\ndata: {"text": "The wh"}\n\n'

    def cut(route):
        route.fetch()  # the server finishes the turn, but the page sees only the start
        route.fulfill(status=200, content_type="text/event-stream", body=half)

    page.route("**/api/chat", cut)
    ask(page, "hello")
    expect(page.locator("#chat-notice")).to_contain_text("connection was lost")
    page.get_by_role("button", name="Reload the chat").click()
    expect(page.locator(".reply")).to_have_text("The whole answer.")
    expect(page.locator("#chat-notice")).to_be_hidden()


def test_expired_login(page):
    page.set_viewport_size({"width": 390, "height": 700})
    page.context.clear_cookies()
    page.get_by_label("Message to Genie").fill("hello")
    page.get_by_role("button", name="Send").click()
    expect(page.locator("#notice")).to_have_text("Your login has expired. Please log in again.")
    expect(page.locator("#notice")).to_be_in_viewport()


def test_demo_turned_off(open_page, monkeypatch):
    page = open_page()
    monkeypatch.setattr(main.settings, "eval_tokens_enabled", False)
    page.locator("[data-profile=chennai]").click()
    expect(page.locator("#notice")).to_contain_text("turned off")
    expect(page.locator("[data-profile=chennai]")).to_be_enabled()


# Phones, keyboards and reduced motion


def sideways_scroll(page: Page) -> int:
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def test_phone_with_the_cart_drawer(open_page, model):  # noqa: F811
    page = open_page(width=360, height=740)
    assert sideways_scroll(page) == 0
    page.locator("#switch").click()
    assert sideways_scroll(page) == 0
    log_in(page)
    show_preview(page, model, PARTY)
    expect(page.locator("#panel")).to_be_hidden()
    opener = page.locator("#open-panel")
    expect(opener).to_have_text("Cart: 8 items, ₹2,744")
    assert sideways_scroll(page) == 0
    opener.click()
    expect(page.locator("#close-panel")).to_be_focused()
    expect(page.locator("#cart")).to_be_visible()
    assert page.locator("#chat").evaluate("(chat) => chat.inert") and sideways_scroll(page) == 0
    page.keyboard.press("Escape")
    expect(page.locator("#panel")).to_be_hidden()
    expect(opener).to_be_focused()
    small = page.locator("button:visible").evaluate_all(
        "(all) => all.filter((b) => b.getBoundingClientRect().height < 44).map((b) => b.textContent)"
    )
    assert small == []


def test_order_with_the_keyboard_only(page, model):  # noqa: F811
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Skip to the message box")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Message to Genie")).to_be_focused()
    model.script = [calls(ADD_DOSA, PREVIEW)]
    page.keyboard.type("dosa")
    page.keyboard.press("Enter")
    yes = waiting_card(page).get_by_role("button", name="Yes, place order")
    expect(yes).to_be_visible()
    wait_for_reply(page)
    for _ in range(3):  # back over "Not now"
        page.keyboard.press("Shift+Tab")
        if yes.evaluate("(button) => button === document.activeElement"):
            break
    expect(yes).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#order").get_by_role("heading")).to_have_text("Order placed")


def test_reduced_motion(open_page, model):  # noqa: F811
    page = log_in(open_page(reduced_motion="reduce"))
    show_preview(page, model)
    waiting_card(page).get_by_role("button", name="Yes, place order").click()
    expect(page.locator(".reached")).to_have_count(1)
    moving = page.evaluate("document.getAnimations().length")
    assert moving == 0


# Voice, with a stand-in for the browser's speech service

FAKE_SPEECH = """
window.spoken = [];
speechSynthesis.speak = (utterance) => spoken.push([utterance.lang, utterance.text]);
window.SpeechRecognition = class {
  start() { window.recognition = this; }
  stop() { this.onend(); }
  hear(transcript, isFinal) { this.onresult({ results: [Object.assign([{ transcript }], { isFinal })] }); }
};
"""


def test_voice(open_page, model):  # noqa: F811
    page = open_page()
    page.add_init_script(FAKE_SPEECH)
    log_in(page)
    mic = page.get_by_role("button", name="Speak your message")
    page.get_by_label("Read replies aloud").check()
    model.script = [calls(ADD_DOSA, PREVIEW)]
    mic.click()
    expect(mic).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("recognition.lang") == "en-IN"
    page.evaluate("recognition.hear('masala', false)")
    expect(page.get_by_label("Message to Genie")).to_have_value("masala")
    page.evaluate("recognition.hear('masala dosa', true)")
    page.evaluate("recognition.onend()")
    expect(waiting_card(page)).to_be_visible()
    wait_for_reply(page)
    assert user_messages(page) == ["masala dosa"]
    spoken = page.evaluate("spoken")
    assert spoken[0] == ["en-IN", REASON] and "Reply yes or no" in spoken[1][1]

    page.get_by_label("Voice", exact=True).select_option("hi-IN")
    model.script = [calls(PREVIEW)]
    for heard, orders in (("हाँ लेकिन रुको", 0), ("हाँ", 1)):  # only the clear yes places it
        mic.click()
        assert page.evaluate("recognition.lang") == "hi-IN"
        page.evaluate("(text) => { recognition.hear(text, true); recognition.onend(); }", heard)
        wait_for_reply(page)
        assert user_messages(page)[-1] == heard and count_orders(page) == orders


def test_voice_problems(open_page, model):  # noqa: F811
    page = open_page()
    page.add_init_script(FAKE_SPEECH)
    log_in(page)
    mic = page.get_by_role("button", name="Speak your message")
    mic.click()
    page.evaluate("recognition.hear('half a', false)")
    mic.click()  # stopped early, so nothing is sent
    expect(mic).to_have_attribute("aria-pressed", "false")
    expect(page.get_by_label("Message to Genie")).to_have_value("half a")
    mic.click()
    page.evaluate("recognition.onerror({ error: 'not-allowed' }); recognition.onend()")
    expect(page.locator("#chat-notice")).to_contain_text("microphone is blocked")
    assert user_messages(page) == [] and page.evaluate("spoken") == []


def test_no_voice_support(open_page):
    page = open_page()
    page.add_init_script("delete window.SpeechRecognition; delete window.webkitSpeechRecognition;")
    log_in(page)
    expect(page.locator("#mic")).to_be_hidden()
    expect(page.get_by_label("Read replies aloud")).to_be_visible()
