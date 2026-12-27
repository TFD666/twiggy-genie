// On a phone the order and cart panel is a drawer over the chat. On a desktop it is always open.

import { byId } from "./dom.js";

const panel = byId("panel");
const opener = byId("open-panel");
const behind = [byId("header"), byId("chat")]; // not reachable while the drawer covers them

function setOpen(open) {
  panel.classList.toggle("open", open);
  opener.setAttribute("aria-expanded", open);
  behind.forEach((part) => (part.inert = open));
}

export function closePanel() {
  if (!panel.classList.contains("open")) return;
  setOpen(false);
  opener.focus();
}

export function initPanel() {
  opener.addEventListener("click", () => {
    setOpen(true);
    byId("close-panel").focus();
  });
  byId("close-panel").addEventListener("click", closePanel);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closePanel();
  });
  matchMedia("(min-width: 900px)").addEventListener("change", () => setOpen(false));
}
