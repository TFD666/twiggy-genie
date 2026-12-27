// The order preview card. Only the newest card can be answered, and only once.
// The buttons just send "yes" and "no" as chat messages. The server decides what they mean.

import { serverNow } from "./api.js";
import { el, rupees, vegMark } from "./dom.js";

const SECOND_REASONS = {
  HIGH_VALUE: "It is a large order.",
  OVER_BUDGET: "It is above your usual budget.",
};

let waiting = null; // the card that still waits: { preview, card, note, buttons, timer }

export function createPreview(preview, answer) {
  closePreview("A newer preview replaced this one.");
  const isSecond = Boolean(preview.reasons);
  const yes = el("button", { type: "button", class: "primary", onclick: () => answer("yes") }, "Yes, place order");
  const no = el("button", { type: "button", onclick: () => answer("no") }, "Not now");
  const note = el("p", { class: "card-note" });

  const card = el("section", { class: `preview${isSecond ? " second" : ""}`, "aria-label": isSecond ? "Second confirmation" : "Order preview" },
    isSecond ? secondHeading(preview) : el("h3", {}, `Your order from ${preview.restaurant_name}`),
    el("ul", { class: "lines" }, ...preview.items.map((item) =>
      el("li", {}, vegMark(item.veg_type), el("span", { class: "grow" }, `${item.quantity} × ${item.name}`), el("span", { class: "money" }, rupees(item.line_total))))),
    el("p", { class: "total" }, el("span", {}, "Total"), el("span", { class: "money" }, rupees(preview.total))),
    el("dl", {},
      el("dt", {}, "Deliver to"), el("dd", {}, preview.delivery_address),
      el("dt", {}, "Arrives in"), el("dd", {}, `About ${preview.eta_minutes} minutes`)),
    ...preview.allergen_warnings.map((warning) => el("p", { class: "warning" }, warning)),
    !isSecond && preview.second_confirmation_reasons?.length
      ? el("p", { class: "hint" }, "This order needs a second yes after this one.") : null,
    // The other way round, so a double click on the first card's yes cannot hit the second one's.
    el("div", { class: "actions" }, ...(isSecond ? [no, yes] : [yes, no])),
    note,
  );

  waiting = { preview, card, note, buttons: [yes, no] };
  const lifetime = Date.parse(preview.expires_at) - serverNow();
  waiting.timer = setTimeout(closePreview, Math.max(0, lifetime), "This preview has expired. Ask Genie to show it again.");
  return card;
}

function secondHeading(preview) {
  return el("div", { class: "second-heading" },
    el("h3", {}, "Nothing is ordered yet. Please confirm once more"),
    el("ul", {}, ...preview.reasons.map((reason) => el("li", {}, SECOND_REASONS[reason] ?? reason))),
    el("p", {}, `Your order from ${preview.restaurant_name}`),
  );
}

// Turn the waiting card off and say why. Returns a function that turns it on again,
// for an answer that never reached Genie.
export function closePreview(reason) {
  if (!waiting) return () => {};
  const closed = waiting;
  waiting = null;
  clearTimeout(closed.timer);
  setEnabled(closed, false, reason);
  return () => {
    if (waiting) return;
    waiting = closed;
    setEnabled(closed, true, "");
  };
}

function setEnabled({ card, note, buttons }, enabled, text) {
  card.classList.toggle("closed", !enabled);
  buttons.forEach((button) => (button.disabled = !enabled));
  note.textContent = text;
}

// Whether a cart still is what the preview showed.
export function isSameOrder(preview, cart) {
  const list = (items) => JSON.stringify(items.map((item) => [item.dish_id, item.quantity, item.unit_price]));
  return list(preview.items) === list(cart.items);
}
