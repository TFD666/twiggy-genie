// The numbered dish cards, and the buttons Genie offers under a reply.
// A tap goes to the server as an action, which checks it again. Nothing here changes the cart.

import { el, rupees, vegMark } from "./dom.js";

const SPICE = ["not spicy", "hardly spicy", "mild", "medium spicy", "spicy", "very spicy"];

function card(dish, onTap) {
  const count = dish.quantity > 1 ? `${dish.quantity} × ` : "";
  const add = { type: "add", dish_id: dish.id, quantity: dish.quantity };
  const facts = [`Rated ${dish.rating}`, dish.eta_minutes ? `${dish.eta_minutes} min` : null, SPICE[dish.spice_level]];
  return el("li", {},
    el("button", { type: "button", onclick: () => onTap(`Add ${count}${dish.name} from ${dish.restaurant}`, add) },
      el("span", { class: "visually-hidden" }, "Add "),
      el("span", { class: "number" }, String(dish.number)),
      el("span", { class: "grow" },
        el("strong", {}, vegMark(dish.veg_type), " ", dish.name),
        el("small", {}, dish.restaurant),
        el("small", {}, facts.filter(Boolean).join(", ")),
        dish.has_all ? el("small", { class: "has-all" }, "Serves all of these") : null),
      el("span", { class: "money" }, rupees(dish.price), count ? el("small", {}, `adds ${dish.quantity}`) : null)));
}

export function createOptions({ sections }, onTap) {
  return el("div", { class: "options" }, ...sections.map(({ label, dishes, note }) =>
    el("section", {},
      el("h3", {}, label),
      note ? el("p", { class: "hint" }, note) : null,
      dishes.length ? el("ul", { class: "cards" }, ...dishes.map((dish) => card(dish, onTap))) : null)));
}

// For people who listen: the intro, then every card.
export const optionsAsText = ({ intro, sections }) =>
  [intro, ...sections.flatMap(({ dishes, note }) =>
    note ? [note] : dishes.map((dish) => `${dish.number}. ${dish.name}, ${rupees(dish.price)}, ${dish.restaurant}.`))].join(" ");

export const createChoices = (choices, onTap) =>
  el("div", { class: "actions offers" }, ...choices.map(({ label, action }, index) =>
    el("button", { type: "button", class: index ? null : "primary", onclick: () => onTap(label, action) }, label)));
