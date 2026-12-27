// The start page: log in, sign up, or try a demo profile.

import { getJson, request } from "./api.js";
import { byId, showNotice } from "./dom.js";
import { profileFields } from "./profile-form.js";

const openApp = () => location.replace("/app");
const notice = byId("notice");
const readProfile = profileFields(byId("signup-profile"));

function showProblem(text) {
  showNotice(notice, text);
  notice.scrollIntoView({ block: "center" }); // on a phone the form is below the first screen
}

// Send the request once, with the page's buttons off while it runs.
// The answer holds the token too, so the body is never read. The cookie is enough.
async function enter(path, body) {
  const buttons = document.querySelectorAll("button");
  buttons.forEach((button) => (button.disabled = true));
  showNotice(notice, "");
  try {
    await request("POST", path, body);
    openApp();
  } catch (error) {
    showProblem(error.message);
    buttons.forEach((button) => (button.disabled = false));
  }
}

const account = (form) => ({ email: form.email.value, password: form.password.value });

byId("login").addEventListener("submit", (event) => {
  event.preventDefault();
  enter("/api/auth/login", account(event.target));
});

byId("signup").addEventListener("submit", (event) => {
  event.preventDefault();
  enter("/api/auth/signup", { ...account(event.target), ...readProfile() });
});

for (const button of document.querySelectorAll("[data-profile]")) {
  button.addEventListener("click", () => enter("/api/demo", { profile: button.dataset.profile }));
}

byId("switch").addEventListener("click", () => {
  const signingUp = byId("signup").hidden;
  byId("signup").hidden = !signingUp;
  byId("login").hidden = signingUp;
  byId("account-title").textContent = signingUp ? "Create an account" : "Log in";
  byId("switch").textContent = signingUp ? "Have an account? Log in" : "New here? Create an account";
  showNotice(notice, "");
});

if (location.hash === "#expired") {
  history.replaceState(null, "", "/");
  showProblem("Your login has expired. Please log in again.");
} else {
  getJson("/api/me").then(openApp, () => {}); // already logged in
}
