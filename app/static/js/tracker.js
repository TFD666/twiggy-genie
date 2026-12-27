// The live order: a twig that grows a leaf for every step the order has reached.

import { postJson } from "./api.js";
import { announce, byId, el, fill, rupees, showNotice, vegMark } from "./dom.js";

const STEPS = {
  PLACED: "Order placed",
  ACCEPTED: "Restaurant accepted",
  PREPARING: "Being prepared",
  OUT_FOR_DELIVERY: "On the way",
  DELIVERED: "Delivered",
};
const CANCELLABLE = ["PLACED", "ACCEPTED"]; // only for showing the button, the server decides

const box = byId("order");
let source = null; // the running EventSource
let order = null;

const isFinished = (status) => status === "DELIVERED" || status === "CANCELLED";
const time = (date) => new Date(date).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });

// Show an order and follow it until it is delivered or cancelled.
export function showOrder(newOrder) {
  source?.close();
  order = newOrder;
  render();
  if (!isFinished(order.status)) follow();
}

// On reload, only an order that is still on its way comes back.
export function restoreOrder(latest) {
  if (!isFinished(latest.status)) showOrder(latest);
}

function follow() {
  source = new EventSource(`/api/orders/${order.id}/events`);
  source.addEventListener("status", (message) => {
    const event = JSON.parse(message.data);
    // The stream repeats past events when the browser reconnects.
    if (order.events.some((known) => known.status === event.status)) return showConnection("");
    order.events.push(event);
    order.status = event.status;
    if (isFinished(event.status)) source.close();
    render();
    announce(`Your order: ${STEPS[event.status] ?? "Cancelled"}`);
  });
  source.onerror = () => {
    // The browser retries by itself, unless the server refused.
    const retrying = source.readyState === EventSource.CONNECTING;
    showConnection(retrying ? "Live updates stopped. Trying to reconnect…" : "Live updates stopped. Reload the page to see the latest status.");
  };
}

function showConnection(text) {
  showNotice(byId("order-notice"), text);
}

function render() {
  const { status, items, events } = order;
  const reached = Object.fromEntries(events.map((event) => [event.status, event.created_at]));
  const isCancelled = status === "CANCELLED";
  const arrival = Date.parse(order.placed_at) + order.eta_minutes * 60000;
  const hadFocus = box.contains(document.activeElement);

  box.hidden = false;
  fill(box,
    el("div", { class: isCancelled ? "order-head cancelled" : "order-head" },
      el("h2", { id: "order-title", tabindex: -1 }, isCancelled ? "Order cancelled" : STEPS[status]),
      el("p", { class: "hint" }, isFinished(status) ? order.restaurant_name : `${order.restaurant_name}, expected around ${time(arrival)}`)),
    el("ol", { class: "twig" }, ...Object.entries(STEPS)
      .filter(([step]) => reached[step] || !isCancelled)
      .map(([step, label]) => el("li", { class: reached[step] ? "reached" : "", "aria-current": step === status ? "step" : null },
        el("span", {}, label),
        el("small", {}, reached[step] ? time(reached[step]) : el("span", { class: "visually-hidden" }, "not yet")))),
      isCancelled ? el("li", { class: "cancelled" }, el("span", {}, "Cancelled"), el("small", {}, time(reached.CANCELLED))) : null),
    el("div", { id: "order-notice", class: "notice", role: "alert", hidden: true }),
    el("ul", { class: "lines" }, ...items.map((item) =>
      el("li", {}, vegMark(item.veg_type), el("span", { class: "grow" }, `${item.quantity} × ${item.name}`), el("span", { class: "money" }, rupees(item.line_total))))),
    el("p", { class: "total" }, el("span", {}, "Total"), el("span", { class: "money" }, rupees(order.total))),
    el("p", { class: "hint" }, `To ${order.delivery_address}`),
    CANCELLABLE.includes(status) ? cancelButtons() : null,
  );
  if (hadFocus) byId("order-title").focus();

  const bar = byId("bar-order");
  bar.hidden = isFinished(status);
  bar.textContent = STEPS[status] ?? "";
}

// Cancelling cannot be undone, so it takes two clicks.
function cancelButtons() {
  const area = el("div", { class: "actions" });
  const ask = el("button", { type: "button", onclick: confirmFirst }, "Cancel order");
  const sure = el("button", { type: "button", class: "danger", onclick: cancel }, "Yes, cancel it");
  const keep = el("button", { type: "button", onclick: () => { area.replaceChildren(ask); ask.focus(); } }, "Keep order");
  function confirmFirst() {
    area.replaceChildren(sure, keep);
    keep.focus();
  }
  area.append(ask);
  return area;
}

async function cancel() {
  try {
    showOrder(await postJson(`/api/orders/${order.id}/cancel`));
    announce("Your order is cancelled");
  } catch (error) {
    showConnection(error.message);
  }
}
