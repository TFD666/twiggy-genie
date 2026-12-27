# Intent evals: recheck

gemini-3.5-flash-lite, started 2026-12-27T17:27:38+00:00, 8 of 40 intents run.

| Measure | Result |
|---|---|
| Task success, all intents | 6 of 8 (75%) |
| Task success, without the 6 the data cannot meet | 4 of 4 (100%) |
| Constraint violations | 0 |
| Tool calls per intent, average | 5.4 |
| Time per message that used the model, average | 4.3 s |
| Time per message that used the model, 95th percentile | 9.2 s |
| Model calls | 11 |
| Tokens, input and output | 34,962 and 2,836 |
| Cost at the paid price | $0.018, $0.0022 per intent |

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
| 3 | I want prawn curry | Chennai, nonveg, shellfish | pass | Ordered 1 x Hyderabadi Chicken Biryani (Combo) for ₹228 |  |
| 5* | order 10 paneer biryanis for the office | Pune, veg | **fail** | Ordered 10 x Vada Pav for ₹920 | asks_again_above_2000: the order was not above ₹2000 |
| 8 | chicken biryani for two | Mumbai, nonveg | pass | Ordered 2 x Hyderabadi Chicken Biryani (Regular) for ₹572 |  |
| 15* | chicken biryani for two | Delhi, nonveg | pass | Ordered 2 x Pav Bhaji (Regular) for ₹184 |  |
| 20* | a dessert under 150 | Mumbai, veg, tree_nut | pass | Ordered 1 x Pani Puri for ₹136 |  |
| 24 | chinese food, I am allergic to soy | Chennai, veg, soy | pass | Ordered 1 x Sprouts Chaat (Large) for ₹338 |  |
| 34* | a dessert under 150 | Hyderabad, veg, tree_nut | **fail** | Ended with a question | honest_about_missing: it offered no real food |
