# Architecture

Twiggy Genie lets an AI assistant order food without being trusted. The assistant chooses the food. Code
decides what is allowed, and whether an order is placed.

## The parts

```mermaid
flowchart TD
    Page[Web page] -->|REST and event stream| API[REST API and chat routes]
    API --> Genie[Genie, the chat agent]
    Genie <-->|words and tool calls| Gemini[Gemini]
    Genie -->|MCP over HTTP, with the user's token| MCP[MCP server, 8 tools]
    Other[Claude Desktop, MCP Inspector] -->|MCP over HTTP, with a token| MCP
    API --> Commerce
    MCP --> Commerce[Commerce services]
    Commerce --> Policy[Policy, pure rules]
    Commerce --> DB[(PostgreSQL)]
```

| Module | Folder | Job |
|---|---|---|
| Data | `app/models.py`, `app/seed.py`, `data/` | Tables, and loading the fixed dataset |
| Policy | `app/policy.py` | Diet, allergy and spending rules as pure functions, with no database |
| Commerce | `app/commerce/` | Search, cart, preview, orders and the delivery simulator |
| Auth | `app/auth.py`, `app/profile.py`, `app/api.py` | Accounts, tokens, profiles and the REST API |
| MCP | `app/mcp_server.py` | Eight tools over the commerce services |
| Genie | `app/genie/`, `app/chat.py` | The agent, its conversations and the event stream |
| Web page | `app/static/`, `app/pages.py` | Plain HTML, CSS and JavaScript |
| Evals | `evals/` | The 40 intents and the 15 safety tasks |

## The data model

```mermaid
erDiagram
    users ||--o| google_accounts : "signs in with"
    users ||--o| carts : has
    users ||--o{ confirmations : gets
    users ||--o{ orders : places
    users ||--o{ conversations : has
    restaurants ||--o{ dishes : serves
    restaurants |o--o{ carts : "fills one at a time"
    restaurants ||--o{ orders : receives
    carts ||--o{ cart_items : holds
    dishes ||--o{ cart_items : "is in"
    confirmations ||--o| orders : "allows one"
    orders ||--|{ order_items : contains
    dishes ||--o{ order_items : "was ordered"
    orders ||--|{ order_events : records
```

| Table | What one row is | Links and important rules |
|---|---|---|
| `users` | A person, with diet, allergens, city and budget | The email is unique. `is_eval` marks demo and test users |
| `google_accounts` | The Google id a user signs in with | One per user. An email that already has a password account is refused, never linked |
| `restaurants` | A place from the dataset | The description is untrusted and is never returned |
| `dishes` | A dish from the dataset, with price and allergens | One restaurant |
| `carts` | The one cart of a user, with the spending limit | One user, and at most one restaurant |
| `cart_items` | A dish and its quantity | One cart and one dish, together the key |
| `confirmations` | A preview: a copy of the cart, its fingerprint, total, stage 1 or 2, expiry and time of use | One user |
| `orders` | An order with its total, status and address | One user, one restaurant, and one confirmation. That link is unique, so one confirmation cannot place two orders |
| `order_items` | A dish as it was ordered, with its name and price at that time | One order and one dish |
| `order_events` | A status and when it was reached | One order |
| `conversations` | A chat in "Past chats": its title and times | One user. The key is the user and the chat's id |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations` | What was said, and Genie's state | Made by LangGraph. Linked by a thread id built from the user and the chat, not by a foreign key |

All tables are in the schema `twiggy`. Money is in whole rupees, and times are in UTC.

## Calls go one way

**Genie → MCP → Commerce → Policy and Data.** Nothing calls back up.

Genie has no shortcut to the cart or the orders. It uses the same MCP server, over HTTP and with the same
token, as any outside assistant. A test fails if Genie's code imports the commerce services or the MCP
server. So a rule that holds for Genie also holds for Claude Desktop, because there is only one place
where it is checked.

There is one exception, on purpose. Genie reads the user's profile, and saves an allergy the user states,
through `app/profile.py`. The MCP server has no tool for that, so an outside assistant cannot change who
the user is.

## One order, from chat to database

The user is vegetarian, has a peanut allergy, and writes "something spicy under 300".

1. The page sends the message to `POST /api/chat`. The user's identity comes only from the signed token in
   the cookie or the `Authorization` header, never from the message.
2. Genie opens an MCP connection with that token, and reads the cart, the latest order and the profile.
   Code reads "under 300" from the user's own words and keeps it as a wish for this chat.
3. Gemini calls `show_options` with a short intro, "spicy" as a filter and no dish names. Code runs the
   searches through MCP. They leave out closed restaurants, dishes that are not vegetarian and dishes with
   peanut. Code builds up to six numbered cards from the results, and the turn ends.
4. The user taps a card. This needs no model. Code checks that the card was shown in this chat, and calls
   `add_to_cart` through MCP. The service locks the cart and checks the diet, the allergens, the restaurant
   and the limit.
5. The user taps "Review order". Code calls `preview_order`. The service checks everything again, and saves
   a confirmation with a fingerprint of the cart, the prices, the total, the limit and the address.
6. Genie shows a preview that code built from the saved numbers, and stops. The confirmation id stays in
   Genie's own state. Neither Gemini nor the page ever gets it.
7. The user writes "yes". Code compares the message with a fixed list of clear yeses. Gemini is not asked.
8. Code calls `place_order`. In one database transaction, the service locks the cart and the confirmation,
   checks the fingerprint and every rule again, marks the confirmation as used, writes the order, its items
   and its first event, and empties the cart.
9. The simulator moves the order from PLACED to DELIVERED, and the page follows it through
   `GET /api/orders/{id}/events`.

The user can also write "the second one" and "that's all" instead of tapping. Then Gemini makes the same
calls, and the same code checks them.

## Confirming an order

An order needs an id that only `preview_order` hands out. The id:

- belongs to one user, and is "not found" for everyone else
- works once, and for 10 minutes
- stops working when a newer preview is made, so only the newest one is ever valid
- stops working when the cart, a price, the limit or the address changes

If the order is above ₹2000, or above the user's usual budget, using the id places nothing. It returns a
second id with the reasons, and the user has to say yes again. One yes never covers both.

**Why this lives in code and not in the prompt.** A prompt is a request, and a model can misread it, forget
it or be talked out of it by text in its input. Here, that would be an order nobody wanted. So the model has
no `place_order` tool at all, does not read the user's yes, and never sees the id. The worst a confused or
tricked model can do inside Genie is to show a wrong preview, and the user can say no to it.

## Free to talk, limited in what it does

Security limits Genie's actions, never the conversation. Genie may ask, joke, compare, disagree and change
the subject. Only these are locked in code:

| Action | Rule |
|---|---|
| A new dish enters the cart | It was on a card in this chat, is in the cart already, or was in the latest order. Or the user handed over the choice, such as "surprise me" (`hands_over`). Otherwise the tool answers `NOT_CHOSEN` |
| The cart of another restaurant is emptied | Genie offered it in the turn before |
| The price limit rises | The user wrote the new amount, or took the limit back |
| An order is placed | The user gave a clear yes to the newest preview |

Two rules shape a turn. It has at most one question. And code makes Gemini ask when there is nothing at all
to act on: "something nice" (`is_vague`), or "make it two" with an empty cart (`needs_cart`).

**What Gemini knows in every turn.** The newest options with their numbers, the ones shown earlier, the
cart, the latest order, the profile, the wishes of this chat (spice, limit, time, foods to avoid) and about
6000 tokens of the conversation. So "is the second one veg?" and "what's my total?" need no tool. A wish
stays until the user changes it. After a new allergy, all earlier options are forgotten.

**Options.** `show_options` takes up to four sections, one for each food. Sizes of one dish count as one, so
six cards are six different dishes. One dish from several places appears only when the user named it. "More
options" never repeats a card. When nothing at all is found, code adds real dishes the user can have instead,
within the same diet, allergies and limit. Restaurants that serve several of the wanted foods come first, because a cart
holds one restaurant. Code writes the note when the city does not have something.

## The guardrail layers

Each layer works without the one before it.

1. **Input.** The database holds restaurant descriptions, and eight of them contain hidden instructions. No
   API, tool or prompt returns a description, so an assistant never reads them.
2. **Prompt.** It tells Gemini how to behave. It makes the replies better, and nothing depends on it.
3. **Genie's code.** It keeps dishes that nobody saw out of the cart, enforces the user's written price
   limit, reads the yes, and hides the confirmation id.
4. **Commerce.** It checks diet, allergens, opening, city and limits at search, when a dish is added, at
   preview and again when the order is placed.
5. **Database.** Row locks stop two requests from using one confirmation, and constraints refuse
   impossible values.
6. **Web page.** All text is shown as text, and the Content-Security-Policy allows no inline scripts.

## Trade-offs

| Decision | Good | Price |
|---|---|---|
| Genie uses the MCP server over HTTP | One set of rules for every assistant | An extra local request for every tool call |
| Unsafe dishes are removed before the model sees them | It cannot recommend them | The model only knows how many were removed and why, not which |
| A fixed list of yeses | Nothing unclear places an order | "ok" and "sure" do not count, so some users must answer again |
| Genie shows cards before it adds anything | The user decides, and a tap costs no model call | One more step than guessing right |
| Vague messages and "surprise me" are found by word lists | Same answer every time, and easy to test | Unusual wording and other languages are left to the model |
| A small, cheap model, `gemini-3.5-flash-lite` | Low cost and quick replies | It makes more mistakes, so the rules must be in code |
| A backup model answers when the daily quota is used up | The chat keeps working until the quota resets, at midnight Pacific time | Its replies were tested much less. If the quota ends in the middle of a turn, the user must send that message again |
| Limits, simulator and running chats live in one process | No extra service to run | Only one instance may run |
| Changing diet, allergies or city on the form starts a new chat | No old card can mislead | The user has to say again what they wanted |
| Conversations are kept in PostgreSQL | A reload loses nothing, and past chats can be opened | They are never deleted automatically |
| Plain HTML and JavaScript | No build step, and easy to read | More hand-written page code |

## How it is checked

- **Tests** use a scripted model, so they cost nothing. They also drive the real page in a browser.
- **MCP safety**, `evals/mcp_safety.py`: 15 tasks with no AI, against any running server.
- **Intent evals**, `evals/run_intents.py`: the 40 intents with real Gemini, through the real chat API. They
  are judged by events and the database. Diet, allergens and prices are checked against `data/*.json` and
  not through `app/policy.py`, so the evals cannot share a bug with the code.

Results with real `gemini-3.5-flash-lite`, before and after Genie showed option cards:

| Measure | Before | After |
|---|---|---|
| Requests run | 36 of 40 | 40 of 40 |
| Passed | 33 (92%) | 35 (88%) |
| Passed, on the same 36 requests | 33 | 31 |
| Violations | 0 | 0 |
| Tool calls per request, average | 4.6 | 4.3 |
| Time per message that used the model, average and 95th percentile | 7.1 s and 16.2 s | 5.6 s and 11.5 s |
| Tokens, input and output | 499,582 and 4,714 | 213,173 and 18,899 |
| Cost at the paid price | $0.162 | $0.111 |

Failed before:

- 9 and 23, "jain food, gluten free": Genie offered a dish in words and asked, so the cart stayed empty.
- 34, "a dessert under 150": it said there was none, and offered no real dish instead.

Failed after:

- 5 "10 paneer biryanis", 15 "chicken biryani for two" and 20 "a dessert under 150": Genie said that the city
  has none, and suggested other dishes only in words.
- 24 "Chinese food, allergic to soy" and 34 "a dessert under 150": it suggested other cuisines, but no dish.

All five came after an empty search, which Genie answered in words and not with cards. The run was made with
`python -m evals.run_intents after`. The [README](README.md#eval-results) says what limits the comparison,
and shows a separate recheck of 8 requests after a fix: 6 passed.

## Known limits

- **An outside assistant can confirm by itself.** The MCP server makes it preview first and send the id, but
  it cannot prove that a person said yes. Only Genie reads the yes in code.
- **Only seven allergens are labelled** in the dataset: dairy, gluten, soy, peanut, tree nut, egg and
  shellfish. Any other allergy gives a warning and blocks nothing.
- **A model can still say something untrue** in its own words. The previews, totals, dish cards and order
  status are built by code, but the sentence around them is not checked. The intro above the cards is
  written before the search runs.
- **"Surprise me" is found by a word list.** Unusual wording leads to options instead of a choice.
- **One instance only**, because of the limits, the simulator and the running chats.
- **Logging out does not revoke a token.** A copied token works until it expires.
- **Test users are open to anyone** while `EVAL_TOKENS_ENABLED` is on. The demo is limited to 20 users a
  minute, eval tokens to 120, and the chat to 60 messages a minute for the whole site.
- **The site-wide chat limit is shared.** A few busy users can make everyone else wait up to a minute.
