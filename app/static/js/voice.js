// Speaking to Genie and hearing the replies. Both come from the browser, and hide without it.
// What it hears is sent like a typed message, so a spoken yes gets no special treatment.

import { byId, showNotice } from "./dom.js";

const Recognition = window.SpeechRecognition ?? window.webkitSpeechRecognition;
const speech = window.speechSynthesis;

const PROBLEMS = {
  "not-allowed": "The microphone is blocked. Allow it for this page in your browser.",
  "no-speech": "I did not hear anything. Please try again.",
  "audio-capture": "No microphone was found.",
};

const mic = byId("mic");
const language = byId("voice-language"); // en-IN or hi-IN
const readAloud = byId("read-aloud");
let listening = null; // the running recognition

export function initVoice(send) {
  mic.hidden = !Recognition;
  byId("read-aloud-label").hidden = !speech;
  byId("voice").hidden = !Recognition && !speech;
  mic.addEventListener("click", () => (listening ? listening.stop() : listen(send)));
  readAloud.addEventListener("change", stopSpeaking);
}

export function speak(text) {
  if (!speech || !readAloud.checked) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = language.value;
  speech.speak(utterance); // waits for its turn after the last one
}

export function stopSpeaking() {
  speech?.cancel();
}

function listen(send) {
  stopSpeaking(); // so it does not hear itself
  const input = byId("message");
  const notice = byId("chat-notice");
  let isFinal = false;

  listening = new Recognition();
  listening.lang = language.value;
  listening.interimResults = true; // show the words as they come
  listening.onresult = ({ results }) => {
    const parts = Array.from(results);
    input.value = parts.map((part) => part[0].transcript).join("");
    isFinal = parts.every((part) => part.isFinal);
  };
  listening.onerror = ({ error }) => {
    if (error !== "aborted") showNotice(notice, PROBLEMS[error] ?? "Voice does not work right now. Please type instead.");
  };
  listening.onend = () => {
    listening = null;
    showListening(false);
    if (isFinal) send(input.value); // half-heard words stay in the box
  };
  showNotice(notice, "");
  showListening(true);
  listening.start();
}

function showListening(isOn) {
  mic.setAttribute("aria-pressed", isOn);
  byId("message").placeholder = isOn ? "Listening…" : "Dish, cuisine or price";
}
