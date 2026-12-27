// The greeting and the four ideas of an empty chat, by the time in India and the user's city.

// Cuisines with an open restaurant. A test compares this with the dataset.
export const CUISINES = {
  Bengaluru: ["South Indian", "Street Food", "North Indian", "Chinese", "Desserts"],
  Mumbai: ["Healthy", "Street Food", "South Indian", "Biryani", "Seafood", "Chinese"],
  Delhi: ["North Indian", "Street Food", "Healthy", "Chinese", "Desserts", "Seafood"],
  Hyderabad: ["South Indian", "Biryani", "Healthy", "Seafood"],
  Chennai: ["South Indian", "Healthy", "Biryani", "Seafood", "Chinese"],
  Pune: ["South Indian", "Street Food", "North Indian", "Chinese", "Desserts"],
};

// For each part of the day: the greeting, and the cuisines that fit it best, first the best.
const DAY = [
  { until: 5, greeting: "Hungry this late?", best: ["Street Food", "Desserts", "Biryani", "Chinese"] },
  { until: 11, greeting: "Good morning. What's for breakfast?", best: ["South Indian", "Healthy", "Street Food"] },
  { until: 16, greeting: "Good afternoon. What's for lunch?", best: ["Biryani", "North Indian", "Healthy", "South Indian"] },
  { until: 19, greeting: "Good evening. Time for a snack?", best: ["Street Food", "Desserts", "South Indian", "Chinese"] },
  { until: 24, greeting: "Good evening. What's for dinner?", best: ["North Indian", "Biryani", "Chinese", "Desserts"] },
];

const IDEAS = {
  "South Indian": "A crisp dosa, quickly",
  "Street Food": "Some street food under ₹200",
  "North Indian": "A North Indian meal for two",
  "Biryani": "Biryani for two under ₹900",
  "Healthy": "Something light and healthy",
  "Chinese": "Noodles that arrive in 40 minutes",
  "Desserts": "The best rated dessert near me",
  "Seafood": "Something from the sea",
};
const ANY_TIME = "Kuch spicy khana hai, 400 ke andar";

export function ideasFor({ city, diet }, now = new Date()) {
  const hour = Number(now.toLocaleString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", hourCycle: "h23" }));
  const { greeting, best } = DAY.find(({ until }) => hour < until);
  const here = CUISINES[city].filter((cuisine) => cuisine !== "Seafood" || diet === "nonveg");
  const [first, ...rest] = [...new Set([...best.filter((cuisine) => here.includes(cuisine)), ...here])]
    .slice(0, 3).map((cuisine) => IDEAS[cuisine]);
  return { greeting, ideas: [first, ANY_TIME, ...rest] };
}
