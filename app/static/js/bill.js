// The bill under the cart and the order preview. The app charges nothing on top of the dishes.

import { el, rupees } from "./dom.js";

const row = (label, amount, name) =>
  el("p", { class: name }, el("span", {}, label), el("span", { class: "money" }, rupees(amount)));

export const priceTimes = (item) => `${rupees(item.unit_price)} × ${item.quantity}`;

export const bill = (total) =>
  el("div", { class: "bill" },
    row("Item total", total),
    row("Delivery", 0),
    row("Taxes and charges", 0),
    row("You pay", total, "total"));
