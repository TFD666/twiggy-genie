// The main page: loads everything and connects the parts to each other.

import { getJson, request } from "./api.js";
import { loadCart, initCart } from "./cart.js";
import { forgetConversation, initChat, restore, send } from "./chat.js";
import { byId, showNotice } from "./dom.js";
import { closePanel, initPanel } from "./panel.js";
import { closePreview } from "./preview.js";
import { allergenLabel, DIETS, profileFields } from "./profile-form.js";
import { restoreOrder, showOrder } from "./tracker.js";
import { initVoice, speak, stopSpeaking } from "./voice.js";

// Profile

const dialog = byId("profile-dialog");
let profile;

async function loadProfile() {
  profile = await getJson("/api/me");
  const allergies = profile.allergens.length ? `no ${profile.allergens.map(allergenLabel).join(", ")}` : "no allergies";
  byId("profile-text").textContent = `${profile.name}: ${profile.city}, ${DIETS[profile.diet]}, ${allergies}`;
}

function openProfile() {
  if (!profile) return;
  const readProfile = profileFields(byId("profile-fields"), profile);
  showNotice(byId("profile-notice"), "");
  byId("profile-form").onsubmit = async (event) => {
    event.preventDefault();
    try {
      await request("PATCH", "/api/me", readProfile());
      closePreview("Your profile changed, so ask Genie for a new total.");
      dialog.close();
      await Promise.all([loadProfile(), loadCart()]);
    } catch (error) {
      showNotice(byId("profile-notice"), error.message);
      byId("profile-notice").scrollIntoView({ block: "center" });
    }
  };
  dialog.showModal();
}

async function logOut() {
  try {
    await request("POST", "/api/auth/logout");
    forgetConversation();
    location.replace("/");
  } catch (error) {
    showNotice(byId("profile-notice"), error.message);
  }
}

byId("edit-profile").addEventListener("click", openProfile);
byId("close-profile").addEventListener("click", () => dialog.close());
byId("logout").addEventListener("click", logOut);

// Connecting the parts

initPanel();
initCart({
  onChange: () => closePreview("Your cart changed, so ask Genie for a new total."),
  onReview: () => {
    closePanel();
    send("Show me my order so I can confirm it");
  },
});
initChat({
  onCart: loadCart,
  onOrder: showOrder,
  onProfileChange: loadProfile,
  onSay: speak,
  onSend: stopSpeaking,
});
initVoice(send);

// The first load. Each part shows its own error, so one failure does not hide the rest.
restore();
loadCart();
loadProfile().catch((error) => (byId("profile-text").textContent = error.message));
getJson("/api/orders/latest").then(restoreOrder, () => {}); // most people have no order yet
