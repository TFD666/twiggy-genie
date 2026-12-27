"""The real page in a real browser, with the scripted model. No Gemini calls.

Needs requirements-dev.txt. Windows uses the installed Edge, other systems need
"playwright install chromium" once.
"""

import asyncio
import json
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from playwright.sync_api import Page, expect, sync_playwright
from sqlalchemy import func, select

from app import api, chat, main
from app.commerce import cart
from app.commerce.simulator import advance_due_orders
from app.db import transaction
from app.genie import graph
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
from tests.test_options import show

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
    # The dishes of the old chat may be unsafe now, so a new one starts and says why.
    expect(page.locator("#new-chat-reason")).to_contain_text("You changed your allergies, so this is a new chat.")
    expect(page.locator(".preview, .from-user")).to_have_count(0)
    expect(page.locator("#empty")).to_be_visible()
    page.locator("#past-chats").click()  # and the old one can be opened, without its preview
    page.locator("#chats button").first.click()
    expect(page.locator(".from-user")).to_have_text("You: a dosa please")

    page.locator("#edit-profile").click()  # another city clears the address of the old one
    dialog.get_by_label("City").select_option("Pune")
    expect(dialog.get_by_label("Address")).to_have_value("")
    dialog.get_by_role("button", name="Save").click()
    expect(page.locator("#profile-text")).to_contain_text("Pune")
    expect(page.locator("#new-chat-reason")).to_contain_text("You changed your city")

    model.script = [AIMessage("Hello!")]
    ask(page, "hi")
    page.locator("#edit-profile").click()  # a new name or address changes nothing for the food
    dialog.get_by_label("Name").fill("Asha")
    dialog.get_by_role("button", name="Save").click()
    expect(page.locator("#profile-text")).to_contain_text("Asha: ")
    expect(page.locator(".from-user")).to_have_count(1)


# Ordering


def test_order_from_the_cards_to_the_tracker(page, model):  # noqa: F811
    model.script = [
        calls(("search_restaurants", {"query": "dosa"}), text="Let me look."),
        show({"label": "Dosa time", "restaurant_id": "R001"}, intro="Crispy or soft?"),
    ]
    ask(page, "something South Indian")
    steps = page.locator(".steps")
    expect(steps).not_to_have_attribute("open", re.compile(".*"))  # closed, but there
    steps.get_by_text("How Genie did this").click()
    expect(steps.locator("li").first).to_have_text(
        re.compile(r"^Searched the menus for dosa: 71 matching dishes, (\d+\.\d|under 0\.1) s$")
    )
    reply = page.locator(".reply")
    assert "Let me look" not in reply.inner_text()  # a working note, taken back by text_reset
    expect(reply.locator("> p")).to_have_text("Crispy or soft?")
    expect(reply.get_by_role("heading", name="Dosa time")).to_be_visible()
    first = reply.locator(".cards button").first
    expect(first.get_by_role("img", name="Veg", exact=True)).to_be_visible()
    name, price = first.locator("strong").inner_text().strip(), first.locator(".money").inner_text()

    first.click()  # no model from here on
    wait_for_reply(page)
    expect(page.locator(".reply").last).to_contain_text(f"Added 1 × {name}. Your cart is now {price}.")
    expect(page.locator("#cart .total")).to_have_text(f"You pay{price}")
    assert count_orders(page) == 0
    page.locator("#chat").get_by_role("button", name="Review order").click()
    card = waiting_card(page)
    for text in (name, f"{price} × 1", "Bengaluru city centre (default)", "minutes"):
        expect(card).to_contain_text(text)
    assert card.locator(".bill p").all_text_contents() == [
        f"Item total{price}", "Delivery₹0", "Taxes and charges₹0", f"You pay{price}"
    ]
    expect(page.locator(".offers:visible")).to_have_count(0)  # old buttons are gone
    assert count_orders(page) == 0

    card.get_by_role("button", name="Yes, place order").click()
    order = page.locator("#order")
    expect(order.get_by_role("heading")).to_have_text("Order placed")
    wait_for_reply(page)
    assert user_messages(page) == ["something South Indian", f"Add {name} from Chaat Hub 1", "Review order", "yes"]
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
    expect(second).to_have_css("border-top-color", "rgb(248, 113, 113)")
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


def test_a_dish_from_another_restaurant(open_page, model):  # noqa: F811
    page = log_in(open_page(), "chennai")
    model.script = [show({"label": "Dosa", "query": "dosa"})]
    ask(page, "dosa")
    cards = page.locator(".cards button")
    places = [text.split("\n")[0] for text in cards.locator("small:nth-of-type(1)").all_inner_texts()]
    cards.nth(0).click()
    wait_for_reply(page)
    cards.nth(1).click()
    wait_for_reply(page)
    expect(page.locator("#cart")).to_contain_text(places[0])
    page.get_by_role("button", name="Keep my cart").click()
    wait_for_reply(page)
    expect(page.locator("#cart")).to_contain_text(places[0])
    cards.nth(1).click()
    page.get_by_role("button", name="Start a new cart").click()
    wait_for_reply(page)
    expect(page.locator("#cart")).to_contain_text(places[1])
    expect(page.locator(".cart-lines li")).to_have_count(1)

    page.locator("#chat").get_by_role("button", name="Add more").click()
    wait_for_reply(page)
    expect(page.locator(".reply").last.get_by_role("heading")).to_have_text(places[1])
    assert user_messages(page)[-3:] == [user_messages(page)[2], "Start a new cart", "Add more"]


def test_options_after_a_reload(page, model):  # noqa: F811
    model.script = [show({"label": "South Indian", "cuisine": "South Indian"}, {"label": "Fries", "query": "fries"})]
    ask(page, "south indian and fries")
    before = page.locator(".options").inner_text()
    count = page.locator(".cards button").count()
    assert "No menu in Bengaluru has fries." in before
    page.reload()
    expect(page.locator(".cards button")).to_have_count(count)
    assert page.locator(".options").inner_text() == before
    page.locator(".cards button").nth(2).click()
    expect(page.locator("#cart .cart-lines li")).to_have_count(1)
    wait_for_reply(page)
    page.reload()  # the buttons of the newest reply come back too
    expect(page.locator("#chat").get_by_role("button", name="Review order")).to_be_visible()


def test_waiting_line(page, model, monkeypatch):  # noqa: F811
    """One friendly line that changes, and none that claims something happened."""
    page.clock.install()
    gate = threading.Event()
    search = graph.call_tool

    async def slow(mcp, name, arguments):
        while name == "search_restaurants" and not gate.is_set():
            await asyncio.sleep(0.05)
        return await search(mcp, name, arguments)

    monkeypatch.setattr(graph, "call_tool", slow)
    model.script = [show({"label": "Dosa", "query": "dosa"})]
    try:
        page.get_by_label("Message to Genie").fill("dosa")
        page.get_by_role("button", name="Send").click()
        waiting = page.locator(".waiting")
        expect(waiting).to_have_text("Genie is granting your wish…")
        lines = {waiting.inner_text()}
        for _ in range(7):
            page.clock.run_for(2600)
            lines.add(waiting.inner_text())
        assert len(lines) == 8
        assert not re.search(r"add(ed|ing)|order|cart|bought|placed|popular", " ".join(lines), re.I)
        expect(page.locator(".steps")).to_be_hidden()
    finally:
        gate.set()
    wait_for_reply(page)
    expect(waiting).to_have_count(0)
    expect(page.get_by_text("How Genie did this")).to_be_visible()


@pytest.mark.parametrize(("width", "height"), [(1440, 900), (1024, 600), (390, 844), (360, 640)])
def test_only_the_chat_scrolls(open_page, model, width, height):  # noqa: F811
    page = log_in(open_page(width=width, height=height))
    for number in range(4):
        model.script = [show({"label": f"South {number}", "cuisine": "South Indian"}, {"label": "More", "query": "biryani"})]
        ask(page, "south indian and biryani")
    size = page.evaluate(
        "() => { scrollTo(0, 9999); const r = document.documentElement; "
        "return [scrollY, r.scrollHeight, r.scrollWidth, document.body.scrollTop, document.body.getBoundingClientRect().height]; }"
    )
    assert size == [0, height, width, 0, height]
    header, composer = page.locator("#header").bounding_box(), page.locator("#composer").bounding_box()
    assert header["y"] == 0 and composer["y"] + composer["height"] <= height
    scroller = page.locator("#scroller").bounding_box()
    reply = page.locator(".reply").last.bounding_box()
    top, bottom = scroller["y"], scroller["y"] + scroller["height"]
    # The newest reply starts in view, and ends there too when it fits.
    assert top <= reply["y"] < bottom and (reply["y"] + reply["height"] <= bottom or reply["y"] - top < 20)


def test_new_cards_are_fully_in_view(open_page, model):  # noqa: F811
    for width, height in ((1440, 900), (390, 844)):
        page = log_in(open_page(width=width, height=height))
        for food in ("Chinese", "South Indian", "Street Food"):
            model.script = [show({"label": food, "cuisine": food})]
            ask(page, food)
        model.script = [show({"label": "Spicy"}, wishes={"min_spice": 3})]
        ask(page, "spicy")
        expect(page.locator(".reply").last.locator(".cards li")).to_have_count(6)
        view = page.locator("#scroller").bounding_box()
        for card in (page.locator(".reply").last.locator(".cards li")).all():
            box = card.bounding_box()
            assert view["y"] <= box["y"] and box["y"] + box["height"] <= view["y"] + view["height"]


def test_past_chats(page, model):  # noqa: F811
    for message in ("first chat", "second chat"):
        page.get_by_role("button", name="New chat").click()
        model.script = [AIMessage(f"This is the {message}.")]
        ask(page, message)
    page.get_by_role("button", name="Past chats").click()
    chats = page.locator("#chats button")
    expect(chats).to_have_count(2)
    expect(chats.first).to_contain_text("second chat")
    expect(chats.first).to_have_attribute("aria-current", "true")
    chats.nth(1).click()
    expect(page.locator(".reply")).to_have_text("This is the first chat.")
    page.reload()
    expect(page.locator(".reply")).to_have_text("This is the first chat.")


def test_cart_dish_that_no_longer_fits(page, model):  # noqa: F811
    show_preview(page, model)
    with transaction() as session:
        session.get_one(User, user_id(page)).city = "Pune"
    page.reload()
    line = page.locator(".cart-lines li")
    expect(line.locator(".warning")).to_contain_text("does not deliver in your city")
    expect(line.get_by_role("button")).to_have_count(1)
    expect(page.locator("#cart")).not_to_contain_text("arrives in")  # 1,814 minutes from another city
    expect(page.locator("#cart").get_by_role("button", name="Review order")).to_be_disabled()
    line.get_by_role("button", name=f"Remove {DOSA_NAME}").click()
    expect(page.locator("#cart")).to_contain_text("Nothing here yet")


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


@pytest.mark.parametrize(
    ("utc", "greeting", "first"),
    [
        ("2026-12-28T02:30:00Z", "Good morning. What's for breakfast?", "A crisp dosa, quickly"),
        ("2026-12-28T07:30:00Z", "Good afternoon. What's for lunch?", "A North Indian meal for two"),
        ("2026-12-28T18:00:00Z", "Good evening. What's for dinner?", "A North Indian meal for two"),
        ("2026-12-28T20:00:00Z", "Hungry this late?", "Some street food under ₹200"),
    ],
)
def test_greeting_follows_the_time_in_india(page, utc, greeting, first):  # noqa: F811
    page.clock.set_fixed_time(utc)
    page.reload()
    expect(page.locator("#greeting")).to_have_text(greeting)
    expect(page.locator("#examples button")).to_have_count(4)
    expect(page.locator("#examples button").first).to_have_text(first)


def test_ideas_use_the_cuisines_of_each_city(page):  # noqa: F811
    listed = page.evaluate("async () => (await import('/static/js/ideas.js')).CUISINES")
    places = json.loads(Path("data/restaurants.json").read_text("utf-8"))
    real = {}
    for place in places:
        if place["is_open"]:
            real.setdefault(place["city"], set()).add(place["cuisine"])
    assert {city: set(cuisines) for city, cuisines in listed.items()} == real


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
            show({"label": INJECTION, "restaurant_id": "R001", "query": "onerror"}, intro=INJECTION),
        ]
        ask(page, INJECTION)
        expect(page.locator(".cards button")).to_contain_text(INJECTION)
        expect(page.locator(".options h3")).to_have_text(INJECTION[:60])
        page.locator("#past-chats").click()
        expect(page.locator("#chats button")).to_contain_text(INJECTION[:60])
        page.locator("#close-chats").click()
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


# Google sign-in, privacy and connecting an assistant


def test_google_button_shows_only_when_set_up(open_page, monkeypatch):
    monkeypatch.setattr("app.google.is_enabled", lambda: False)
    page = open_page()
    expect(page.locator("#login")).to_be_visible()
    expect(page.locator("#google")).to_be_hidden()
    monkeypatch.setattr("app.google.is_enabled", lambda: True)
    page.reload()
    expect(page.get_by_role("link", name="Continue with Google")).to_be_visible()


def test_google_messages_and_profile_form(open_page):
    page = open_page()
    for name, text in [("google-email-taken", "log in with your password"), ("google-failed", "did not work")]:
        page.evaluate("(name) => { location.hash = name; location.reload(); }", name)
        expect(page.locator("#notice")).to_contain_text(text)
    page.evaluate("() => { location.hash = 'google-signup'; location.reload(); }")
    expect(page.locator("#google-signup")).to_be_visible()
    expect(page.locator("#login")).to_be_hidden()


def test_token_is_shown_only_on_request(page):  # noqa: F811
    page.get_by_role("button", name="Edit").click()
    page.get_by_role("button", name="Connect your AI assistant").click()
    expect(page.locator("#connect-address")).to_contain_text("/mcp")
    assert "eyJ" not in page.content()
    with page.expect_popup() as popup:
        page.get_by_role("link", name="Show my token").click()
    expect(popup.value.locator("body")).to_have_text(re.compile(r"^eyJ"))
    page.locator("#close-connect").click()
    expect(page.locator("#connect-dialog")).to_be_hidden()


def test_privacy_page(open_page):
    page = open_page()
    page.get_by_role("link", name="Privacy").click()
    expect(page.get_by_role("heading", name="Privacy")).to_be_visible()
