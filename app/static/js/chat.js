// The conversation: sending messages, showing the streamed reply, and restoring it on reload.

import { ApiError, getJson, readEvents, request } from "./api.js";
import { announce, byId, el, showNotice } from "./dom.js";
import { createChoices, createOptions, optionsAsText } from "./options.js";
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
  byId("new-chat").addEventListener("click", () => startNewChat());
}

// Showing messages

// Show the end of the newest message, or its start when it is taller than the window.
function showNewest() {
  const scroller = byId("scroller");
  const newest = log.lastElementChild;
  if (!newest) return;
  const top = newest.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  scroller.scrollTop = Math.min(scroller.scrollHeight, top - 8);
}

function addToLog(element) {
  byId("empty").hidden = true;
  log.append(element);
  showNewest();
  return element;
}

const addUserMessage = (text) =>
  addToLog(el("p", { class: "from-user" }, el("span", { class: "visually-hidden" }, "You: "), text));

const addReply = (...children) =>
  addToLog(el("article", { class: "reply", "aria-label": "Genie" }, ...children));

// Tell people who listen instead of look.
function say(text) {
  announce(text);
  listeners.onSay(text);
}

// One reply, built from the events of the stream.
function createReply() {
  const steps = createSteps();
  const element = addReply(steps.waiting, steps.details);
  const add = (...children) => steps.waiting.before(...children); // the waiting line stays last
  let draft = null; // text that is still being written

  const handlers = {
    text_delta({ text }) {
      if (!draft) add((draft = el("p")));
      draft.textContent += text;
    },
    text_reset() {
      draft?.remove();
      draft = null;
    },
    text({ text }) {
      handlers.text_reset();
      add(el("p", {}, text));
      say(text);
    },
    tool_start: steps.start,
    tool_end(step) {
      steps.end(step);
      if (step.tool === "add_restriction") listeners.onProfileChange();
    },
    question: ({ text }) => handlers.text({ text }),
    options(options) {
      handlers.text_reset();
      add(el("p", {}, options.intro), createOptions(options, send));
      say(optionsAsText(options));
    },
    choices: ({ choices }) => add(createChoices(choices, send)),
    preview(preview) {
      handlers.text_reset();
      add(createPreview(preview, send));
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
      showNewest();
    },
    finish() {
      handlers.text_reset();
      steps.finish();
      showNewest();
    },
  };
}

// Sending

function setBusy(controller) {
  stream = controller;
  byId("chat").classList.toggle("busy", Boolean(controller));
  byId("send").disabled = Boolean(controller);
}

// Send what the user wrote, or an action with the text of the card or button they tapped.
export async function send(text, action) {
  text = text.trim();
  if (!text || stream) return;
  const controller = new AbortController();
  setBusy(controller);
  listeners.onSend();
  showNotice(notice, "");
  const typed = input.value;
  input.value = "";
  const reopenPreview = closePreview("Answered.");
  const oldOffers = [...log.querySelectorAll(".offers")]; // buttons belong to the newest reply only
  oldOffers.forEach((offers) => (offers.hidden = true));
  const message = addUserMessage(text);
  const reply = createReply();
  announce("Genie is working on it");
  let accepted = false;
  let done = false;
  try {
    const body = { conversation_id: conversationId, ...(action ? { action } : { message: text }) };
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
      input.value = action ? typed : typed || text;
      reopenPreview();
      oldOffers.forEach((offers) => (offers.hidden = false));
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
  byId("new-chat-reason").hidden = true;
}

export const currentChat = () => conversationId;

export function openChat(id) {
  localStorage.setItem(STORAGE_KEY, id);
  conversationId = id;
  restore();
}

export function startNewChat(reason = "") {
  clearChat();
  conversationId = newConversationId();
  byId("new-chat-reason").textContent = reason;
  byId("new-chat-reason").hidden = !reason;
  announce(reason || "New chat");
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
  messages.forEach(({ role, text, options, choices }, index) => {
    if (role === "user") return addUserMessage(text);
    const isLast = index === messages.length - 1;
    addReply(el("p", {}, text),
      options ? createOptions(options, send) : null,
      choices && isLast ? createChoices(choices, send) : null);
  });
  if (preview) {
    // The last message ends with the preview as text. Show the card instead.
    log.lastElementChild.remove();
    const reason = messages.at(-1).text.replace(preview.text, "").trim();
    addReply(reason ? el("p", {}, reason) : null, createPreview(preview, send));
    if (!isSameOrder(preview, cart)) closePreview("Your cart changed, so review your order again.");
  } else if (messages.at(-1)?.role === "user") {
    showNotice(notice, "Genie may still be answering.", { label: "Check again", run: restore });
  }
}
