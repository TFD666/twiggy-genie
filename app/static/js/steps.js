// One friendly line while Genie works. Afterwards a small link opens the steps it took.

import { el } from "./dom.js";

// None of these may say that something was added or ordered.
const WAITING = [
  "Genie is granting your wish",
  "Rubbing the lamp",
  "Peeking into the city's kitchens",
  "Following the smell of fresh tadka",
  "Reading the menus so you don't have to",
  "Listening to your stomach",
  "Looking for something worth the wait",
  "Taking the magic carpet the short way",
];
const LINE_LASTS = 2600; // milliseconds

const NAMES = {
  search_restaurants: "Searched the menus",
  get_menu: "Opened a menu",
  add_to_cart: "Changed your cart",
  view_cart: "Checked your cart",
  preview_order: "Prepared your order",
  place_order: "Sent your order",
  track_order: "Checked your order",
  cancel_order: "Asked to cancel your order",
  add_restriction: "Saved to your profile",
};

const seconds = (ms) => (ms < 100 ? "under 0.1 s" : `${(ms / 1000).toFixed(1)} s`);

// Some refusals are advice for the model, such as "NOT_CHOSEN: Show it first."
const isRefusal = (summary) => /^[A-Z_]+: /.test(summary);

let next = 0; // so two replies in a row do not start with the same line

export function createSteps() {
  const waiting = el("p", { class: "waiting" });
  const list = el("ol");
  const details = el("details", { class: "steps", hidden: true }, el("summary", {}, "How Genie did this"), list);
  let lookingFor = "";

  function showNextLine() {
    // A new element, so the fade starts again.
    waiting.replaceChildren(el("span", {}, `${WAITING[next % WAITING.length]}…`));
    next += 1;
  }
  showNextLine();
  const timer = setInterval(showNextLine, LINE_LASTS);

  return {
    waiting,
    details,

    start({ looking_for }) {
      lookingFor = looking_for ? ` for ${looking_for}` : "";
    },

    end({ tool, summary, duration_ms }) {
      const name = (NAMES[tool] ?? tool) + lookingFor;
      const line = isRefusal(summary) ? `Tried something that did not work, and went another way` : `${name}: ${summary}`;
      list.append(el("li", {}, `${line}, ${seconds(duration_ms)}`));
    },

    finish() {
      clearInterval(timer);
      waiting.remove();
      details.hidden = !list.children.length;
    },
  };
}
