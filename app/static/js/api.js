// Talking to the server. The login token lives in an httponly cookie that no script can read.

export class ApiError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

let clockOffset = 0; // how far this device's clock is behind the server's, in milliseconds

export const serverNow = () => Date.now() + clockOffset;

// Send a request. Returns the response, or throws an ApiError with a message for the user.
export async function request(method, path, body, signal) {
  let response;
  try {
    response = await fetch(path, {
      method,
      signal,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new ApiError("OFFLINE", "We could not reach the server. Check your connection and try again.");
  }
  const date = Date.parse(response.headers.get("date"));
  if (date) clockOffset = date - Date.now();
  if (response.ok) return response;

  if (response.status === 401 && location.pathname === "/app") {
    location.replace("/#expired");
  }
  throw await readError(response);
}

async function readError(response) {
  try {
    const { code, message, details } = (await response.json()).error;
    const fields = (details.fields ?? []).map((field) => `${field.field.replace("body.", "")}: ${field.message}`);
    return new ApiError(code, [message, ...fields].join(" "));
  } catch {
    return new ApiError("INTERNAL_ERROR", "Something went wrong. Please try again.");
  }
}

export async function getJson(path) {
  return (await request("GET", path)).json();
}

export async function postJson(path, body) {
  return (await request("POST", path, body)).json();
}

// Read Server-Sent Events from a response, as { name, data }.
// The browser's EventSource cannot send a POST, so the chat needs this.
export async function* readEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split("\n\n"); // an empty line ends each event
    buffer = blocks.pop(); // the last one may still be incomplete
    for (const block of blocks) {
      const [event, data] = block.split("\n");
      yield { name: event.slice("event: ".length), data: JSON.parse(data.slice("data: ".length)) };
    }
  }
}
