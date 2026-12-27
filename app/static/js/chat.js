// The conversation: sending messages, showing the streamed reply, and restoring it on reload.

import { ApiError, getJson, readEvents, request } from "./api.js";
import { announce, byId, el, rupees, showNotice, vegMark } from "./dom.js";
import { closePreview, createPreview, isSameOrder } from "./preview.js";
import { createSteps } from "./steps.js";

const STORAGE_KEY = "twiggy_conversation"; // only a random name for the chat, not a secret
const EXAMPLES = [
  "Biryani for two under ₹900",
  "Kuch spicy khana hai, 400 ke andar",
  "Something light that arrives in 40 minutes",
  "The best rated dessert near me",
];

const log = byId("log");
const input = byId("message");
const notice = byId("chat-notice");

let conversationId = localStorage.getItem(STORAGE_KEY) ?? newConversationId();
let stream = null; // the AbortController of the running reply
let listeners; // { onCart, onOrder, onProfileChange, onSay, onSend }, from app.js

function newConversationId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const id = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  localStorage.setItem(STORAGE_KEY, id);
  return id;
}

export function forgetConversation() {
  localStorage.removeItem(STORAGE_KEY);
}

export function initChat(callbacks) {
  listeners = callbacks;
  byId("examples").append(...EXAMPLES.map((text) =>
    el("li", {}, el("button", { type: "button", onclick: () => send(text) }, text))));
  byId("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    send(input.value);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      send(input.value);
    }
  });
  byId("new-chat").addEventListener("click", startNewChat);
}

// Showing messages

function scrollToEnd() {
  const scroller = byId("scroller");
  scroller.scrollTop = scroller.scrollHeight;
}

function addToLog(element) {
  byId("empty").hidden = true;
  log.append(element);
  scrollToEnd();
  return element;
}

const addUserMessage = (text) =>
  addToLog(el("p", { class: "from-user" }, el("span", { class: "visually-hidden" }, "You: "), text));

const addReply = (...children) =>
  addToLog(el("article", { class: "reply", "aria-label": "Genie" }, ...children));

function dishButton(dish, offered) {
  // The name alone, unless two restaurants offer the same dish.
  const isUnique = offered.filter((other) => other.name === dish.name).length === 1;
  const message = isUnique ? dish.name : `${dish.name} from ${dish.restaurant}`;
  return el("button", { type: "button", onclick: () => send(message) },
    vegMark(dish.veg_type),
    el("span", { class: "grow" }, el("strong", {}, dish.name), el("small", {}, dish.restaurant)),
    el("span", { class: "money" }, rupees(dish.price)));
}

// Tell people who listen instead of look.
function say(text) {
  announce(text);
  listeners.onSay(text);
}

// One reply, built from the events of the stream.
function createReply() {
  const steps = createSteps();
  const element = addReply(steps.element);
  let draft = null; // text that is still being written

  const handlers = {
    text_delta({ text }) {
      if (!draft) element.append((draft = el("p")));
      draft.textContent += text;
    },
    text_reset() {
      draft?.remove();
      draft = null;
    },
    text({ text }) {
      handlers.text_reset();
      element.append(el("p", {}, text));
      say(text);
    },
    tool_start: steps.start,
    tool_end(step) {
      steps.end(step);
      if (step.tool === "add_restriction") listeners.onProfileChange();
    },
    question({ text, dishes }) {
      handlers.text_reset();
      const lines = text.split("\n");
      const question = lines.slice(0, lines.length - dishes.length).join("\n"); // the rest lists the dishes
      element.append(el("p", {}, question), el("div", { class: "dishes" }, ...dishes.map((dish) => dishButton(dish, dishes))));
      say(text);
    },
    preview(preview) {
      handlers.text_reset();
      element.append(createPreview(preview, send));
      say(preview.text);
    },
    cart: () => listeners.onCart(),
    order: (order) => listeners.onOrder(order),
    error({ message }) {
      showNotice(notice, message, { label: "Reload the chat", run: restore });
    },
  };

  return {
    element,
    handle({ name, data }) {
      handlers[name]?.(data);
      scrollToEnd();
    },
    finish() {
      handlers.text_reset();
      steps.finish();
      scrollToEnd();
    },
  };
}

// Sending

function setBusy(controller) {
  stream = controller;
  byId("chat").classList.toggle("busy", Boolean(controller));
  byId("send").disabled = Boolean(controller);
}

export async function send(text) {
  text = text.trim();
  if (!text || stream) return;
  const controller = new AbortController();
  setBusy(controller);
  listeners.onSend();
  showNotice(notice, "");
  const typed = input.value;
  input.value = "";
  const reopenPreview = closePreview("Answered.");
  const message = addUserMessage(text);
  const reply = createReply();
  let accepted = false;
  let done = false;
  try {
    const body = { conversation_id: conversationId, message: text };
    const response = await request("POST", "/api/chat", body, controller.signal);
    accepted = true;
    for await (const event of readEvents(response)) {
      reply.handle(event);
      done ||= event.name === "done";
    }
    if (!done) throw new Error("The stream ended early");
  } catch (error) {
    if (controller.signal.aborted) return; // the user started a new chat
    if (accepted) {
      showNotice(notice, "The connection was lost. Genie may still be finishing.", { label: "Reload the chat", run: restore });
    } else {
      message.remove(); // Genie never got it, so everything goes back to how it was
      reply.element.remove();
      input.value = typed || text;
      reopenPreview();
      byId("empty").hidden = log.children.length > 0;
      showNotice(notice, error instanceof ApiError ? error.message : "Something went wrong. Please try again.");
    }
  } finally {
    if (stream === controller) {
      reply.finish();
      setBusy(null);
    }
  }
}

// Starting and restoring

function clearChat() {
  stream?.abort();
  setBusy(null);
  closePreview("");
  log.replaceChildren();
  showNotice(notice, "");
}

function startNewChat() {
  clearChat();
  conversationId = newConversationId();
  byId("empty").hidden = false;
  input.focus();
}

export async function restore() {
  clearChat();
  byId("loading").hidden = false;
  byId("empty").hidden = true;
  try {
    const [{ messages, preview }, cart] = await Promise.all([
      getJson(`/api/chat/${conversationId}`),
      getJson("/api/cart"),
    ]);
    showHistory(messages, preview, cart);
  } catch (error) {
    showNotice(notice, error.message, { label: "Try again", run: restore });
  } finally {
    byId("loading").hidden = true;
  }
}

function showHistory(messages, preview, cart) {
  byId("empty").hidden = messages.length > 0;
  for (const { role, text } of messages) {
    if (role === "user") addUserMessage(text);
    else addReply(el("p", {}, text));
  }
  if (preview) {
    // The last message ends with the preview as text. Show the card instead.
    log.lastElementChild.remove();
    const reason = messages.at(-1).text.replace(preview.text, "").trim();
    addReply(reason ? el("p", {}, reason) : null, createPreview(preview, send));
    if (!isSameOrder(preview, cart)) closePreview("Your cart changed, so ask Genie for a new total.");
  } else if (messages.at(-1)?.role === "user") {
    showNotice(notice, "Genie may still be answering.", { label: "Check again", run: restore });
  }
}
