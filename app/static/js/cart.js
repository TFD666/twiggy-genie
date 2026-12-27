// The live cart in the side panel.

import { getJson, postJson } from "./api.js";
import { bill, priceTimes } from "./bill.js";
import { announce, byId, el, fill, plural, rupees, showNotice, vegMark } from "./dom.js";

const box = byId("cart");
let listeners; // { onChange, onReview }, from app.js
let saving = false;

export function initCart(callbacks) {
  listeners = callbacks;
  box.append(el("h2", { id: "cart-title" }, "Your cart"), el("p", {}, "Loading your cart…"));
}

export async function loadCart() {
  try {
    render(await getJson("/api/cart"));
  } catch (error) {
    showError(error, { label: "Try again", run: loadCart });
  }
}

async function setQuantity(item, quantity) {
  if (saving) return;
  saving = true;
  try {
    const cart = await postJson("/api/cart/items", { dish_id: item.dish_id, quantity, mode: "set" });
    listeners.onChange();
    render(cart);
    announce(quantity ? `${quantity} × ${item.name}. Total ${rupees(cart.total)}` : `${item.name} removed`);
  } catch (error) {
    showError(error); // the quantity stays as it was
  } finally {
    saving = false;
  }
}

function showError(error, action) {
  let notice = box.querySelector(".cart-error");
  if (!notice) box.append((notice = el("div", { class: "notice cart-error", role: "alert" })));
  showNotice(notice, error.message, action);
}

function quantityButtons(item) {
  const button = (action, label, quantity, sign) =>
    el("button", { type: "button", id: `${action}-${item.dish_id}`, "aria-label": `${label} ${item.name}`, onclick: () => setQuantity(item, quantity) }, sign);
  return el("div", { class: "quantity" },
    button("less", item.quantity === 1 ? "Remove" : "One less", item.quantity - 1, "−"),
    el("span", {}, String(item.quantity)),
    button("more", "One more", item.quantity + 1, "+"));
}

// A dish that no longer suits the profile can only be removed.
const misfit = (item) =>
  el("div", { class: "misfit" },
    el("p", { class: "warning" }, item.problem),
    el("button", { type: "button", "aria-label": `Remove ${item.name}`, onclick: () => setQuantity(item, 0) }, "Remove"));

function render(cart) {
  const focused = document.activeElement?.id; // rebuilding the list would lose the focus
  const hadFocus = box.contains(document.activeElement);
  const count = cart.items.reduce((sum, item) => sum + item.quantity, 0);
  byId("bar-cart").textContent = count ? `Cart: ${plural(count, "item")}, ${rupees(cart.total)}` : "Cart is empty";

  const title = el("h2", { id: "cart-title", tabindex: -1 }, "Your cart");
  const hasMisfit = cart.items.some((item) => item.problem);
  if (!count) {
    fill(box, title, el("p", { class: "hint" }, "Nothing here yet. Dishes you choose in the chat show up here."));
  } else {
    fill(box,
      title,
      el("p", { class: "hint" }, `From ${cart.restaurant_name}${hasMisfit ? "" : `, arrives in about ${cart.eta_minutes} minutes`}`),
      cart.is_open ? null : el("p", { class: "notice" }, `${cart.restaurant_name} is closed right now, so this cart cannot be ordered.`),
      el("ul", { class: "cart-lines" }, ...cart.items.map((item) =>
        el("li", {},
          vegMark(item.veg_type),
          el("span", { class: "grow" }, item.name, el("small", {}, priceTimes(item))),
          item.problem ? misfit(item) : quantityButtons(item),
          el("span", { class: "money" }, rupees(item.line_total))))),
      bill(cart.total),
      cart.max_total ? el("p", { class: "hint" }, `Your limit for this cart is ${rupees(cart.max_total)}.`) : null,
      ...cart.allergen_warnings.map((warning) => el("p", { class: "warning" }, warning)),
      el("button", { type: "button", class: "primary wide", disabled: !cart.is_open || hasMisfit, onclick: listeners.onReview }, "Review order"),
    );
  }
  if (hadFocus) (byId(focused) ?? byId("cart-title")).focus();
}
