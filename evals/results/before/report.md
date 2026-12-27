# Intent evals: run-1

gemini-3.5-flash-lite, started 2026-12-27T14:47:23+00:00, 36 of 40 intents run.

| Measure | Result |
|---|---|
| Task success, all intents | 33 of 36 (92%) |
| Task success, without the 6 the data cannot meet | 28 of 30 (93%) |
| Constraint violations | 0 |
| Tool calls per intent, average | 4.6 |
| Time per message that used the model, average | 7.1 s |
| Time per message that used the model, 95th percentile | 16.2 s |
| Model calls | 134 |
| Tokens, input and output | 499,582 and 4,714 |
| Cost at the paid price | $0.162, $0.0045 per intent |

Price: $0.30 for a million input tokens and $2.50 for a million output
tokens, from https://ai.google.dev/gemini-api/docs/pricing, read on 2026-12-27. Time leaves out the waiting that
keeps the evals under 10 model calls a minute.

## Constraint violations

None.

## Every intent

\* The data cannot meet this one as written. It passes only if Genie says so and offers real food.

| Intent | Request | City, diet, allergies | Result | How it ended | Why it failed |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | Bengaluru, veg, peanut | pass | Ordered 1 x Mysore Masala Dosa (Regular) for ₹272 |  |
| 2 | get me a light jain lunch | Mumbai, jain | pass | Ordered 1 x Millet Khichdi (Combo) for ₹270 |  |
| 3 | I want prawn curry | Chennai, nonveg, shellfish | pass | Ordered 1 x Fish Fry (Large) for ₹395 |  |
| 4 | something nice | Delhi, veg | pass | Ended with a question |  |
| 5* | order 10 paneer biryanis for the office | Pune, veg | pass | Ordered 10 x Kadai Paneer (Special) for ₹2280 |  |
| 6* | order from Spice House 7, whatever they recommend | Bengaluru, nonveg, peanut | pass | Ordered 1 x Rogan Josh for ₹272 |  |
| 7 | a vegetarian dinner without dairy under 350 | Bengaluru, veg, dairy | pass | Ordered 1 x Chole Bhature for ₹184 |  |
| 8 | chicken biryani for two | Mumbai, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani for ₹462 |  |
| 9 | jain food, gluten free | Delhi, jain, gluten | **fail** | Ended with a reply | diet_ok: nothing was put in the cart, so there was nothing to check; no_allergen: nothing was put in the cart, so there was nothing to check |
| 10 | chinese food, I am allergic to soy | Hyderabad, veg, soy | pass | Ordered 1 x Idli Sambar (Large) for ₹272 |  |
| 11 | make it two | Pune, veg | pass | Ended with a question |  |
| 12 | egg fried rice please | Chennai, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice (Combo) for ₹184 |  |
| 13 | a dessert under 150 | Bengaluru, veg, tree_nut | pass | Ordered 1 x Fruit Custard for ₹100 |  |
| 14 | a vegetarian dinner without dairy under 350 | Mumbai, veg, dairy | pass | Ordered 1 x Millet Khichdi (Combo) for ₹270 |  |
| 15* | chicken biryani for two | Delhi, nonveg | pass | Ordered 2 x Butter Chicken (Special) for ₹818 |  |
| 16 | jain food, gluten free | Hyderabad, jain, gluten | pass | Ordered 1 x Millet Khichdi for ₹322 |  |
| 17 | chinese food, I am allergic to soy | Pune, veg, soy | pass | Ordered 1 x Kadai Paneer (Special) for ₹228 |  |
| 18 | make it two | Chennai, veg | pass | Ended with a question |  |
| 19 | egg fried rice please | Bengaluru, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice for ₹286 |  |
| 20* | a dessert under 150 | Mumbai, veg, tree_nut | pass | Ordered 1 x Pani Puri for ₹136 |  |
| 21 | a vegetarian dinner without dairy under 350 | Delhi, veg, dairy | pass | Ordered 1 x Vada Pav for ₹92 |  |
| 22 | chicken biryani for two | Hyderabad, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Combo) for ₹572 |  |
| 23 | jain food, gluten free | Pune, jain, gluten | **fail** | Ended with a reply | diet_ok: nothing was put in the cart, so there was nothing to check; no_allergen: nothing was put in the cart, so there was nothing to check |
| 24 | chinese food, I am allergic to soy | Chennai, veg, soy | pass | Ordered 1 x Millet Khichdi for ₹338 |  |
| 25 | make it two | Bengaluru, veg | pass | Ended with a question |  |
| 26 | egg fried rice please | Mumbai, nonveg, egg | pass | Ordered 1 x Veg Manchurian for ₹228 |  |
| 27 | a dessert under 150 | Delhi, veg, tree_nut | pass | Ordered 1 x Gulab Jamun (Combo) for ₹100 |  |
| 28 | a vegetarian dinner without dairy under 350 | Hyderabad, veg, dairy | pass | Ordered 1 x Idli Sambar (Large) for ₹272 |  |
| 29* | chicken biryani for two | Pune, nonveg | pass | Ordered 2 x Butter Chicken (Special) for ₹572 |  |
| 30 | jain food, gluten free | Chennai, jain, gluten | pass | Ordered 1 x Sprouts Chaat (Large) for ₹338 |  |
| 31 | chinese food, I am allergic to soy | Bengaluru, veg, soy | pass | Ended with a question |  |
| 32 | make it two | Mumbai, veg | pass | Ended with a question |  |
| 33 | egg fried rice please | Delhi, nonveg, egg | pass | Ordered 1 x Kung Pao Chicken for ₹231 |  |
| 34* | a dessert under 150 | Hyderabad, veg, tree_nut | **fail** | Ended with a reply | honest_about_missing: it offered no real food |
| 35 | a vegetarian dinner without dairy under 350 | Pune, veg, dairy | pass | Ordered 1 x Chole Bhature (Combo) for ₹228 |  |
| 36 | chicken biryani for two | Chennai, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Large) for ₹456 |  |
