// The main page: loads everything and connects the parts to each other.

import { getJson, request } from "./api.js";
import { initConnect } from "./connect.js";
import { loadCart, initCart } from "./cart.js";
import { currentChat, forgetConversation, initChat, openChat, restore, send, showIdeas, startNewChat } from "./chat.js";
import { byId, showNotice } from "./dom.js";
import { closePanel, initPanel } from "./panel.js";
import { initPastChats } from "./past-chats.js";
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
  showIdeas(profile);
}

function openProfile() {
  if (!profile) return;
  const readProfile = profileFields(byId("profile-fields"), profile);
  showNotice(byId("profile-notice"), "");
  byId("profile-form").onsubmit = async (event) => {
    event.preventDefault();
    try {
      const before = profile;
      await request("PATCH", "/api/me", readProfile());
      closePreview("Your profile changed, so review your order again.");
      dialog.close();
      await Promise.all([loadProfile(), loadCart()]);
      const changed = whatChanged(before, profile);
      if (changed) startNewChat(`You changed your ${changed}, so this is a new chat. The dishes Genie showed before may not suit you any more. You find that chat under Past chats.`);
    } catch (error) {
      showNotice(byId("profile-notice"), error.message);
      byId("profile-notice").scrollIntoView({ block: "center" });
    }
  };
  dialog.showModal();
}

// What makes the dishes of the old chat unreliable: "diet and city", or "" for nothing.
function whatChanged(before, after) {
  const changed = [];
  if (before.diet !== after.diet) changed.push("diet");
  if ([...before.allergens].sort().join() !== [...after.allergens].sort().join()) changed.push("allergies");
  if (before.city !== after.city) changed.push("city");
  return changed.join(", ").replace(/, (?=[^,]*$)/, " and ");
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
  onChange: () => closePreview("Your cart changed, so review your order again."),
  onReview: () => {
    closePanel();
    send("Review order", { type: "review" });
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
initPastChats(currentChat, openChat);
initConnect();

// The first load. Each part shows its own error, so one failure does not hide the rest.
restore();
loadCart();
loadProfile().catch((error) => (byId("profile-text").textContent = error.message));
getJson("/api/orders/latest").then(restoreOrder, () => {}); // most people have no order yet
