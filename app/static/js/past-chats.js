// The list of the user's own earlier chats.

import { getJson } from "./api.js";
import { byId, el, fill } from "./dom.js";

const dialog = byId("chats-dialog");
const list = byId("chats");

const when = (date) =>
  new Date(date).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

// `currentId` tells which chat is open, and `open` opens another one.
export function initPastChats(currentId, open) {
  async function show() {
    fill(list, el("li", {}, "Loading your chats…"));
    dialog.showModal();
    try {
      const chats = await getJson("/api/chats");
      fill(list, ...chats.map((chat) => row(chat)));
      if (!chats.length) fill(list, el("li", {}, "No chats yet. Your first message starts one."));
    } catch (error) {
      fill(list, el("li", { class: "notice" }, error.message));
    }
  }

  function row({ id, title, updated_at }) {
    const choose = () => {
      dialog.close();
      open(id);
    };
    return el("li", {},
      el("button", { type: "button", "aria-current": id === currentId() ? "true" : null, onclick: choose },
        title, el("small", {}, when(updated_at))));
  }

  byId("past-chats").addEventListener("click", show);
  byId("close-chats").addEventListener("click", () => dialog.close());
}
