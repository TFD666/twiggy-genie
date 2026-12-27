// The profile fields, used by the sign-up form and by "Edit profile".

import { el } from "./dom.js";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
export const DIETS = { veg: "Veg", eggetarian: "Eggetarian", nonveg: "Non-veg", jain: "Jain" };
const ALLERGENS = {
  dairy: "Dairy",
  gluten: "Gluten",
  soy: "Soy",
  peanut: "Peanut",
  tree_nut: "Tree nuts",
  egg: "Egg",
  shellfish: "Shellfish",
};

export const allergenLabel = (name) => (ALLERGENS[name] ?? name).toLowerCase();

const field = (label, input, hint) =>
  el("label", { class: "field" }, el("span", {}, label), input, hint ? el("small", {}, hint) : null);

const choices = (legend, name, type, options, isChecked) =>
  el("fieldset", {}, el("legend", {}, legend),
    el("div", { class: "choices" },
      ...Object.entries(options).map(([value, label]) =>
        el("label", {}, el("input", { type, name, value, checked: isChecked(value), required: type === "radio" }), label),
      ),
    ),
  );

// Fill `box` with the fields. Returns a function that reads them for the API.
export function profileFields(box, profile = {}) {
  const allergens = profile.allergens ?? [];
  const others = allergens.filter((name) => !(name in ALLERGENS));
  let location = null; // set only when the user presses the button in this form

  const city = el("select", { name: "city", required: true },
    ...CITIES.map((name) => el("option", { selected: name === profile.city }, name)));
  const address = el("input", { name: "address", maxlength: 300, autocomplete: "street-address", value: profile.address });
  const status = el("small", { role: "status" });
  if (profile.lat != null) status.textContent = "Your saved location is used for delivery times.";

  city.addEventListener("change", () => {
    location = null;
    status.textContent = "";
    if (address.value === (profile.address ?? "")) address.value = ""; // it is in the old city
  });

  function findLocation() {
    status.textContent = "Finding you…";
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        location = { lat: coords.latitude, lng: coords.longitude };
        status.textContent = "Location added. It is used for delivery times.";
      },
      () => {
        status.textContent = "We could not get your location. You can go on without it.";
      },
      { timeout: 10000 },
    );
  }

  box.replaceChildren(
    field("Name", el("input", { name: "name", maxlength: 100, autocomplete: "name", required: true, value: profile.name })),
    field("City", city),
    choices("Diet", "diet", "radio", DIETS, (value) => value === profile.diet),
    choices("Allergies", "allergens", "checkbox", ALLERGENS, (value) => allergens.includes(value)),
    field("Other allergies (optional)", el("input", { name: "others", maxlength: 200, value: others.join(", ") }),
      "Separate them with commas"),
    field("Address (optional)", address),
    el("div", { class: "field" },
      "geolocation" in navigator ? el("button", { type: "button", onclick: findLocation }, "Use my location") : null, status),
    field("Usual budget in rupees (optional)",
      el("input", { name: "budget", type: "number", min: 1, step: 1, inputmode: "numeric", value: profile.default_budget }),
      "Orders above it need a second yes"),
  );

  return function readProfile() {
    const data = new FormData(box.closest("form"));
    const typed = data.get("others").split(",").map((name) => name.trim()).filter(Boolean);
    return {
      name: data.get("name"),
      city: data.get("city"),
      diet: data.get("diet"),
      allergens: [...data.getAll("allergens"), ...typed],
      address: data.get("address") || null,
      default_budget: Number(data.get("budget")) || null,
      ...location, // without it, the server keeps or clears the saved one
    };
  };
}
