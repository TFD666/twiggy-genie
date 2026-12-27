// Small helpers for building the page. Text always goes in as text, never as HTML.

// el("button", { class: "primary", onclick: save }, "Save")
export function el(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (typeof value === "function") {
      element.addEventListener(name.slice(2), value); // "onclick" listens to "click"
    } else if (value !== false && value != null) {
      element.setAttribute(name, value === true ? "" : value);
    }
  }
  return fill(element, ...children);
}

// Replace what is inside an element. Strings become text nodes, and null is left out.
export function fill(element, ...children) {
  element.replaceChildren(...children.filter((child) => child != null));
  return element;
}

export const byId = (id) => document.getElementById(id);

export const rupees = (amount) => `₹${amount.toLocaleString("en-IN")}`;

// "1 item", "2 items"
export const plural = (count, noun) => `${count} ${noun}${count === 1 ? "" : "s"}`;

const VEG_LABELS = { veg: "Veg", egg: "Contains egg", nonveg: "Non-veg" };

// The Indian mark: a square outline with a dot.
export function vegMark(vegType) {
  const label = VEG_LABELS[vegType];
  if (!label) return null; // an old conversation can lack the type
  return el("span", { class: `veg-mark ${vegType}`, role: "img", "aria-label": label, title: label });
}

// Tell screen reader users about something that changed elsewhere on the page.
export function announce(text) {
  byId("status").textContent = text;
}

// A message box, with an optional button. No text hides it.
export function showNotice(box, text, action) {
  box.hidden = !text;
  fill(box,
    el("span", {}, text),
    action ? el("button", { type: "button", class: "plain", onclick: action.run }, action.label) : null);
}
