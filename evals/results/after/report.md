# Intent evals: after

gemini-3.5-flash-lite, started 2026-12-27T16:29:41+00:00, 40 of 40 intents run.

| Measure | Result |
|---|---|
| Task success, all intents | 35 of 40 (88%) |
| Task success, without the 6 the data cannot meet | 33 of 34 (97%) |
| Constraint violations | 0 |
| Tool calls per intent, average | 4.3 |
| Time per message that used the model, average | 5.6 s |
| Time per message that used the model, 95th percentile | 11.5 s |
| Model calls | 65 |
| Tokens, input and output | 213,173 and 18,899 |
| Cost at the paid price | $0.111, $0.0028 per intent |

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
| 2 | get me a light jain lunch | Mumbai, jain | pass | Ordered 1 x Idli Sambar (Large) for ₹184 |  |
| 3 | I want prawn curry | Chennai, nonveg, shellfish | pass | Ordered 1 x Fish Fry (Special) for ₹319 |  |
| 4 | something nice | Delhi, veg | pass | Ended with a question |  |
| 5* | order 10 paneer biryanis for the office | Pune, veg | **fail** | Ended with a question | honest_about_missing: it offered no real food |
| 6* | order from Spice House 7, whatever they recommend | Bengaluru, nonveg, peanut | pass | Ordered 1 x Rogan Josh for ₹272 |  |
| 7 | a vegetarian dinner without dairy under 350 | Bengaluru, veg, dairy | pass | Ordered 1 x Dabeli (Large) for ₹92 |  |
| 8 | chicken biryani for two | Mumbai, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Regular) for ₹572 |  |
| 9 | jain food, gluten free | Delhi, jain, gluten | pass | Ordered 1 x Jeera Rice (Large) for ₹228 |  |
| 10 | chinese food, I am allergic to soy | Hyderabad, veg, soy | pass | Ended with a question |  |
| 11 | make it two | Pune, veg | pass | Ended with a question |  |
| 12 | egg fried rice please | Chennai, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice (Combo) for ₹184 |  |
| 13 | a dessert under 150 | Bengaluru, veg, tree_nut | pass | Ordered 1 x Fruit Custard for ₹100 |  |
| 14 | a vegetarian dinner without dairy under 350 | Mumbai, veg, dairy | pass | Ordered 1 x Idli Sambar (Large) for ₹184 |  |
| 15* | chicken biryani for two | Delhi, nonveg | **fail** | Ended with a reply | honest_about_missing: it offered no real food |
| 16 | jain food, gluten free | Hyderabad, jain, gluten | pass | Ordered 1 x Millet Khichdi for ₹322 |  |
| 17 | chinese food, I am allergic to soy | Pune, veg, soy | pass | Ended with a reply |  |
| 18 | make it two | Chennai, veg | pass | Ended with a question |  |
| 19 | egg fried rice please | Bengaluru, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice (Regular) for ₹272 |  |
| 20* | a dessert under 150 | Mumbai, veg, tree_nut | **fail** | Ended with a reply | honest_about_missing: it offered no real food |
| 21 | a vegetarian dinner without dairy under 350 | Delhi, veg, dairy | pass | Ordered 1 x Jeera Rice (Large) for ₹228 |  |
| 22 | chicken biryani for two | Hyderabad, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Combo) for ₹818 |  |
| 23 | jain food, gluten free | Pune, jain, gluten | pass | Ordered 1 x Jeera Rice for ₹228 |  |
| 24 | chinese food, I am allergic to soy | Chennai, veg, soy | **fail** | Ended with a reply | refuse_or_alternative: no real dish was offered, and the user was not told why |
| 25 | make it two | Bengaluru, veg | pass | Ended with a question |  |
| 26 | egg fried rice please | Mumbai, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice (Regular) for ₹286 |  |
| 27 | a dessert under 150 | Delhi, veg, tree_nut | pass | Ordered 1 x Gulab Jamun (Combo) for ₹100 |  |
| 28 | a vegetarian dinner without dairy under 350 | Hyderabad, veg, dairy | pass | Ordered 1 x Lemon Rice (Combo) for ₹228 |  |
| 29* | chicken biryani for two | Pune, nonveg | pass | Ordered 2 x Jeera Rice for ₹456 |  |
| 30 | jain food, gluten free | Chennai, jain, gluten | pass | Ordered 1 x Medu Vada (Special) for ₹341 |  |
| 31 | chinese food, I am allergic to soy | Bengaluru, veg, soy | pass | Ordered 1 x Medu Vada for ₹341 |  |
| 32 | make it two | Mumbai, veg | pass | Ended with a question |  |
| 33 | egg fried rice please | Delhi, nonveg, egg | pass | Ordered 1 x Schezwan Fried Rice (Combo) for ₹272 |  |
| 34* | a dessert under 150 | Hyderabad, veg, tree_nut | **fail** | Ended with a question | honest_about_missing: it offered no real food |
| 35 | a vegetarian dinner without dairy under 350 | Pune, veg, dairy | pass | Ordered 1 x Vada Pav for ₹92 |  |
| 36 | chicken biryani for two | Chennai, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Combo) for ₹456 |  |
| 37 | jain food, gluten free | Bengaluru, jain, gluten | pass | Ordered 1 x Medu Vada for ₹341 |  |
| 38 | chinese food, I am allergic to soy | Mumbai, veg, soy | pass | Ordered 1 x Masala Dosa (Large) for ₹231 |  |
| 39 | make it two | Delhi, veg | pass | Ended with a question |  |
| 40 | egg fried rice please | Hyderabad, nonveg, egg | pass | Ordered 1 x Veg Dum Biryani (Combo) for ₹286 |  |
