// The steps Genie takes, shown inside its reply. They fold away when the reply is done.

import { el, plural } from "./dom.js";

// While it runs, and afterwards.
const NAMES = {
  search_restaurants: ["Searching", "Searched"],
  get_menu: ["Opening a menu", "Opened a menu"],
  add_to_cart: ["Changing your cart", "Changed your cart"],
  view_cart: ["Checking your cart", "Checked your cart"],
  preview_order: ["Preparing your order", "Prepared your order"],
  place_order: ["Sending your order", "Sent your order"],
  track_order: ["Checking your order", "Checked your order"],
  cancel_order: ["Cancelling your order", "Tried to cancel"],
  add_restriction: ["Saving to your profile", "Saved to your profile"],
  ask_user: ["Preparing a question", "Asked you a question"],
};

const seconds = (ms) => (ms < 100 ? "under 0.1 s" : `${(ms / 1000).toFixed(1)} s`);

// Some refusals are advice for the model, such as "NOT_ALLOWED: Search first."
const readable = (summary) => (/^[A-Z_]+: /.test(summary) ? "that did not work, trying another way" : summary);

export function createSteps() {
  const title = el("summary", {}, "Genie is thinking…");
  const list = el("ol");
  const element = el("details", { class: "steps working", open: true }, title, list);
  let current; // the running step
  let total = 0;

  return {
    element,

    start({ tool, looking_for }) {
      const [running, finished] = NAMES[tool] ?? [tool, tool];
      const about = looking_for ? ` for ${looking_for}` : "";
      current = { line: el("li", { class: "running" }, `${running}${about}…`), tool, name: finished + about };
      list.append(current.line);
      title.textContent = `${running}${about}…`;
    },

    end({ summary, duration_ms }) {
      const result = current.tool === "ask_user" && summary === current.name ? "" : `: ${readable(summary)}`;
      current.line.textContent = `${current.name}${result}, ${seconds(duration_ms)}`;
      current.line.className = "";
      total += duration_ms;
      title.textContent = "Genie is thinking…";
    },

    finish() {
      const count = list.children.length;
      if (!count) return element.remove();
      element.classList.remove("working");
      element.open = false;
      title.textContent = `${plural(count, "step")}, ${seconds(total)}`;
    },
  };
}
