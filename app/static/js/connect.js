// "Connect your AI assistant": the setup steps. The token opens as its own page, so no script reads it.

import { byId } from "./dom.js";

export function initConnect() {
  const dialog = byId("connect-dialog");
  byId("connect-address").textContent = `${location.origin}/mcp`;
  byId("connect").addEventListener("click", () => {
    byId("profile-dialog").close();
    dialog.showModal();
  });
  byId("close-connect").addEventListener("click", () => dialog.close());
}
