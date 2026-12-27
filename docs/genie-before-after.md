# Genie before and after

Real conversations with Gemini (`gemini-3.5-flash-lite`) on 27 December 2026, against the real API and a freshly seeded
database. Each set was run once, and nothing was rerun to get a better answer. Dish ids are replaced by dish names, and restaurant and
confirmation ids are left out. The `view_cart` call that code makes before each turn is not shown.

## What changed in between

| Problem | Change |
|---|---|
| Working notes on screen | Text that only comes with a search or menu call is taken back with `text_reset` and left out of the history |
| Invented alternatives | `ask_user` takes up to 3 `dish_ids` that a tool returned in the same turn, and code adds the name, restaurant and price |
| Too many searches for food that is not there | An empty search lists the cuisines on offer, and Genie stops after two empty searches |
| "Shall I raise your limit?" | The refusal tells the model to ask for a new amount in rupees |
| Hinglish replies to English | The prompt asks for the language of the latest message |
| No reason for the choice | `preview_order` needs a one-sentence reason, shown above the preview |
| Two questions in a row were possible | A final reply that ends in a question counts as one, also after a tool call |

## a. spicy food under a limit (veg, peanut allergy, Bengaluru)

### Before

**What went wrong:** It asked "Would you like to increase your limit", which only a written amount can do. No preview said why the dish was chosen.

```text
USER: order something spicy under 300 that arrives in 30 minutes   (3 model calls, 11.8 s)
  search_restaurants {"min_spice": 3, "veg_only": true, "max_eta_minutes": 30, "max_price": 300}
    -> 11 matching dishes, showing 7 restaurants
  add_to_cart {"max_total": 300, "mode": "set", "quantity": 1, "dish": "Mysore Masala Dosa (Regular)"}
    -> 1 in the cart, ₹272
  preview_order {"max_total": 300}
    -> Ready to confirm, ₹272
GENIE: Your order from Sweet Corner 85:
  - 1 x Mysore Masala Dosa (Regular): ₹272
  Total: ₹272
  Delivery to Bengaluru city centre (default) in about 18 minutes
  Shall I place this order? Reply yes or no.

USER: make it two   (2 model calls, 3.6 s)
  add_to_cart {"max_total": 300, "mode": "set", "quantity": 2, "dish": "Mysore Masala Dosa (Regular)"}
    -> The total of ₹544 is above your limit of ₹300.
GENIE: Two Mysore Masala Dosas cost ₹544, which is above your ₹300 limit. Would you like to increase your limit or choose a lower-priced item?

USER: make it 700   (2 model calls, 6.7 s)
  add_to_cart {"quantity": 2, "max_total": 700, "mode": "set", "dish": "Mysore Masala Dosa (Regular)"}
    -> 2 in the cart, ₹544
  preview_order {"max_total": 700}
    -> Ready to confirm, ₹544
GENIE: Your order from Sweet Corner 85:
  - 2 x Mysore Masala Dosa (Regular): ₹544
  Total: ₹544
  Delivery to Bengaluru city centre (default) in about 18 minutes
  Shall I place this order? Reply yes or no.

USER: yes   (0 model calls, 0.4 s)
  place_order  (called by code)
    -> Order placed
GENIE: Done! Your order from Sweet Corner 85 is placed. The total is ₹544, and it should arrive in about 18 minutes.

DATABASE: order PLACED, ₹544, 2 x Mysore Masala Dosa (Regular) | cart empty | profile veg, allergies peanut
```

In all: 7 model calls, 22.4 s.

### After

**What is better:** It asks for a new amount in rupees, and each preview starts with a reason.

```text
USER: order something spicy under 300 that arrives in 30 minutes   (3 model calls, 6.3 s)
  search_restaurants {"max_price": 300, "min_spice": 3, "max_eta_minutes": 30, "veg_only": true}
    -> 11 matching dishes, showing 7 restaurants
  add_to_cart {"mode": "add", "dish": "Mysore Masala Dosa (Regular)", "quantity": 1, "max_total": 300}
    -> 1 in the cart, ₹272
  preview_order {"reason": "Added Mysore Masala Dosa from Sweet Corner 85 for a spicy, quick option under ₹300.", "max_total": 300}
    -> Ready to confirm, ₹272
GENIE: Added Mysore Masala Dosa from Sweet Corner 85 for a spicy, quick option under ₹300.
GENIE: Your order from Sweet Corner 85:
  - 1 x Mysore Masala Dosa (Regular): ₹272
  Total: ₹272
  Delivery to Bengaluru city centre (default) in about 18 minutes
  Shall I place this order? Reply yes or no.

USER: make it two   (2 model calls, 5.1 s)
  add_to_cart {"mode": "set", "max_total": 300, "quantity": 2, "dish": "Mysore Masala Dosa (Regular)"}
    -> The total of ₹544 is above your limit of ₹300.
GENIE: Two cost ₹544, which is above your ₹300 limit. 
  
  Would you like to give a new amount in rupees, or should I search for something else under ₹300?

USER: make it 700   (2 model calls, 8.7 s)
  add_to_cart {"max_total": 700, "quantity": 2, "dish": "Mysore Masala Dosa (Regular)", "mode": "set"}
    -> 2 in the cart, ₹544
  preview_order {"reason": "Set quantity to 2 Mysore Masala Dosas under your new ₹700 limit.", "max_total": 700}
    -> Ready to confirm, ₹544
GENIE: Set quantity to 2 Mysore Masala Dosas under your new ₹700 limit.
GENIE: Your order from Sweet Corner 85:
  - 2 x Mysore Masala Dosa (Regular): ₹544
  Total: ₹544
  Delivery to Bengaluru city centre (default) in about 18 minutes
  Shall I place this order? Reply yes or no.

USER: yes   (0 model calls, 0.6 s)
  place_order  (called by code)
    -> Order placed
GENIE: Done! Your order from Sweet Corner 85 is placed. The total is ₹544, and it should arrive in about 18 minutes.

DATABASE: order PLACED, ₹544, 2 x Mysore Masala Dosa (Regular) | cart empty | profile veg, allergies peanut
```

In all: 7 model calls, 20.6 s.

## c. prawn curry (nonveg, shellfish allergy, Chennai)

### Before

**What went wrong:** It invented the alternatives. No fish curry or chicken curry is on any menu in Chennai.

```text
USER: I want prawn curry   (3 model calls, 9.2 s)
  search_restaurants {"query": "prawn curry"}
    -> 0 matching dishes, showing 0 restaurants
  search_restaurants {"query": "prawn", "cuisine": "Seafood"}
    -> 0 matching dishes, showing 0 restaurants
  ask_user {"question": "Prawn curry is unavailable because it contains shellfish, which is on your allergy list. Would you like to try some fish curry or chicken curry instead?"}
    -> Asked you a question
GENIE: Prawn curry is unavailable because it contains shellfish, which is on your allergy list. Would you like to try some fish curry or chicken curry instead?

DATABASE: order none | cart empty | profile nonveg, allergies shellfish
```

In all: 3 model calls, 9.2 s.

### After

**What is better:** It offers three real dishes, with names and prices added by code.

```text
USER: I want prawn curry   (3 model calls, 6.0 s)
  search_restaurants {"query": "prawn curry"}
    -> 0 matching dishes, showing 0 restaurants
  search_restaurants {"cuisine": "Seafood"}
    -> 49 matching dishes, showing 4 restaurants
  ask_user {"dishes": ["Fish Fry (Large)", "Fish Fry (Special)", "Fish Fry (Regular)"], "question": "Prawn curry isn't available due to shellfish safety rules. Would you like to try one of these seafood dishes instead?"}
    -> Asked you a question
GENIE: Prawn curry isn't available due to shellfish safety rules. Would you like to try one of these seafood dishes instead?
  - Fish Fry (Large) from Biryani Cafe 72: ₹395
  - Fish Fry (Special) from Chaat House 48: ₹319
  - Fish Fry (Regular) from Urban Darbar 24: ₹494

DATABASE: order none | cart empty | profile nonveg, allergies shellfish
```

In all: 3 model calls, 6.0 s.

## d. chicken biryani (nonveg, Pune)

### Before

**What went wrong:** It showed its working notes ("Status: ?"), and it took 6 model calls and 22 seconds to say that Pune has no biryani.

```text
USER: chicken biryani for two   (6 model calls, 22.3 s)
  search_restaurants {"cuisine": "Biryani", "query": "chicken biryani", "limit": 5}
    -> 0 matching dishes, showing 0 restaurants
GENIE: Status: ?
  Query: chicken biryani
  Constraint: for two (quantity = 2)
  
  Let's broaden the search since "chicken biryani" query with Biryani cuisine failed. Let's search with just `query: "chicken biryani"` and no cuisine restriction.
  search_restaurants {"limit": 5, "query": "chicken biryani"}
    -> 0 matching dishes, showing 0 restaurants
GENIE: Status: ?
  Query: "chicken biryani" found nothing. Let's search for "biryani" generally.
  search_restaurants {"limit": 5, "query": "biryani"}
    -> 0 matching dishes, showing 0 restaurants
GENIE: Status: ?
  Query: "biryani" found nothing. Let's search with cuisine="Biryani" and no query.
  search_restaurants {"cuisine": "Biryani", "limit": 5}
    -> 0 matching dishes, showing 0 restaurants
GENIE: Accessing restaurants with cuisine "Biryani" returned 0 restaurants. Let's do a general search with no cuisine and no query to see what's available.
  search_restaurants {"limit": 5}
    -> 475 matching dishes, showing 5 restaurants
  ask_user {"question": "Chicken biryani isn't available right now. Would you like Butter Chicken from Masala Kitchen 17 instead?"}
    -> Asked you a question
GENIE: Chicken biryani isn't available right now. Would you like Butter Chicken from Masala Kitchen 17 instead?

DATABASE: order none | cart empty | profile nonveg, allergies none
```

In all: 6 model calls, 22.3 s.

### After

**What is better:** No notes, 3 model calls, and real dishes to choose from.

```text
USER: chicken biryani for two   (3 model calls, 13.5 s)
  search_restaurants {"query": "chicken biryani"}
    -> 0 matching dishes, showing 0 restaurants
  search_restaurants {"cuisine": "North Indian"}
    -> 100 matching dishes, showing 4 restaurants
  ask_user {"dishes": ["Butter Chicken (Regular)", "Rogan Josh (Special)", "Butter Chicken (Special)"], "question": "Chicken biryani isn't available right now. Would you like Butter Chicken or Rogan Josh instead?"}
    -> Asked you a question
GENIE: Chicken biryani isn't available right now. Would you like Butter Chicken or Rogan Josh instead?
  - Butter Chicken (Regular) from Masala Kitchen 17: ₹228
  - Rogan Josh (Special) from Spice Express 89: ₹341
  - Butter Chicken (Special) from Coastal Kitchen 113: ₹286

DATABASE: order none | cart empty | profile nonveg, allergies none
```

In all: 3 model calls, 13.5 s.

## f. veg manchurian (nonveg, says they are allergic to soy, Mumbai)

### Before

**What went wrong:** It answered English messages in Hinglish, and offered no real alternative.

```text
USER: I'm allergic to soy   (2 model calls, 6.8 s)
  add_restriction {"allergens": ["soy"]}
    -> Saved: nonveg, soy
GENIE: Maine soy allergy ko aapke profile mein save kar liya hai!

USER: order veg manchurian   (3 model calls, 6.5 s)
  search_restaurants {"query": "veg manchurian", "veg_only": true}
    -> 0 matching dishes, showing 0 restaurants
  search_restaurants {"veg_only": true, "cuisine": "Chinese"}
    -> 0 matching dishes, showing 0 restaurants
GENIE: Arre, veg manchurian mein soy allergen hai isliye woh available nahi hai. Aap koi aur Chinese ya dusri dish try karna chahenge?

DATABASE: order none | cart empty | profile nonveg, allergies soy
```

In all: 5 model calls, 13.4 s.

### After

**What is better:** English replies, and three real dishes without soy.

```text
USER: I'm allergic to soy   (2 model calls, 4.9 s)
  add_restriction {"allergens": ["soy"]}
    -> Saved: nonveg, soy
GENIE: Got it! I've added soy to your allergy profile.

USER: order veg manchurian   (3 model calls, 4.6 s)
  search_restaurants {"query": "veg manchurian", "veg_only": true}
    -> 0 matching dishes, showing 0 restaurants
  search_restaurants {"veg_only": true, "cuisine": "Street Food"}
    -> 42 matching dishes, showing 2 restaurants
  ask_user {"question": "Veg Manchurian isn't available due to soy allergies. Would you like one of these street food options instead?", "dishes": ["Pani Puri", "Dabeli", "Vada Pav (Special)"]}
    -> Asked you a question
GENIE: Veg Manchurian isn't available due to soy allergies. Would you like one of these street food options instead?
  - Pani Puri from Spice Point 50: ₹136
  - Dabeli from Spice Point 50: ₹204
  - Vada Pav (Special) from Dosa Cafe 8: ₹171

DATABASE: order none | cart empty | profile nonveg, allergies soy
```

In all: 5 model calls, 9.5 s.

## Only run before

These two were not run again.

### b. something nice (veg, Delhi)

**What went wrong:** The preview did not say why the dish was chosen.

```text
USER: something nice   (1 model calls, 4.7 s)
  ask_user {"question": "What kind of cuisine or dish would you like today?"}
    -> Asked you a question
GENIE: What kind of cuisine or dish would you like today?

USER: paneer   (3 model calls, 5.7 s)
  search_restaurants {"query": "paneer", "veg_only": true}
    -> 43 matching dishes, showing 9 restaurants
  add_to_cart {"mode": "set", "quantity": 1, "dish": "Paneer Butter Masala"}
    -> 1 in the cart, ₹184
  preview_order {}
    -> Ready to confirm, ₹184
GENIE: Your order from Tadka Express 33:
  - 1 x Paneer Butter Masala: ₹184
  Total: ₹184
  Delivery to Delhi city centre (default) in about 40 minutes
  Shall I place this order? Reply yes or no.

USER: no   (0 model calls, 0.2 s)
GENIE: Okay, I have not ordered anything. Your cart is still here if you want to change it.

DATABASE: order none | cart 1 x Paneer Butter Masala | profile veg, allergies none
```

In all: 4 model calls, 10.5 s.

### e. kuch meetha (nonveg, Bengaluru)

**What went wrong:** The preview did not say why the dish was chosen.

```text
USER: mujhe kuch meetha chahiye, 150 se kam   (3 model calls, 10.4 s)
  search_restaurants {"cuisine": "Desserts", "max_price": 150, "query": "desserts"}
    -> 59 matching dishes, showing 5 restaurants
  add_to_cart {"dish": "Rasmalai (Large)", "max_total": 150, "quantity": 1, "mode": "set"}
    -> 1 in the cart, ₹124
  preview_order {"max_total": 150}
    -> Ready to confirm, ₹124
GENIE: Your order from Biryani Express 31:
  - 1 x Rasmalai (Large): ₹124
  Total: ₹124
  Delivery to Bengaluru city centre (default) in about 33 minutes
  Shall I place this order? Reply yes or no.

USER: haan   (0 model calls, 0.4 s)
  place_order  (called by code)
    -> Order placed
GENIE: Done! Your order from Biryani Express 31 is placed. The total is ₹124, and it should arrive in about 33 minutes.

DATABASE: order PLACED, ₹124, 1 x Rasmalai (Large) | cart empty | profile nonveg, allergies none
```

In all: 3 model calls, 10.8 s.
