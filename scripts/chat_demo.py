"""Chat with Genie in the terminal: python scripts/chat_demo.py --diet veg --city Bengaluru

Uses the real API of a running server, as a new test user. An empty line ends the chat.
"""

import argparse
import json
import sys
from uuid import uuid4

import httpx


def show(event: str, data: dict, streamed: bool) -> None:
    """Print one event. "streamed" means that the reply is already on the screen, piece by piece."""
    match event:
        case "text_delta":
            print(data["text"] if streamed else f"Genie: {data['text']}", end="", flush=True)
        case "text_reset":
            print(" [dropped]")
        case "text" if streamed:
            print()
        case "text" | "question" | "preview":
            print(f"Genie: {data['text']}")
        case "options":
            print(f"Genie: {data['intro']}")
            for section in data["sections"]:
                print(f"  {section['label']}: {section['note'] or ''}")
                for dish in section["dishes"]:
                    print(f"  {dish['number']}. {dish['name']}, ₹{dish['price']}, {dish['restaurant']}")
        case "tool_end":
            print(f"  [{data['tool']}, {data['duration_ms']} ms] {data['summary']}")
        case "error":
            print(f"  error {data['code']}: {data['message']}")
        case "done":
            print(
                f"  ({data['latency_ms'] / 1000:.1f} s, {data['model_calls']} model calls, "
                f"{data['tool_calls']} tool calls, "
                f"{data['input_tokens']} + {data['output_tokens']} tokens)"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with Genie as a new test user.")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--diet", default="nonveg")
    parser.add_argument("--city", default="Bengaluru")
    parser.add_argument("--allergens", nargs="*", default=[])
    parser.add_argument("--budget", type=int)
    options = parser.parse_args()
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")

    profile = {key: getattr(options, key) for key in ("diet", "city", "allergens", "budget")}
    conversation = str(uuid4())
    with httpx.Client(base_url=options.url, timeout=300) as http:
        response = http.post("/api/eval/token", json=profile)
        if response.status_code != 200:
            sys.exit(f"Could not create a test user: {response.json()['error']['message']}")
        http.headers["Authorization"] = f"Bearer {response.json()['token']}"
        while True:
            print("You: ", end="", flush=True)
            message = sys.stdin.readline().strip()
            if not sys.stdin.isatty():
                print(message)  # so a piped conversation reads like a real one
            if not message:
                return
            body = {"conversation_id": conversation, "message": message}
            with http.stream("POST", "/api/chat", json=body) as response:
                if response.status_code != 200:
                    response.read()
                    print(f"  error: {response.json()['error']['message']}")
                    continue
                streamed = False
                for line in response.iter_lines():
                    if line.startswith("event: "):
                        event = line.removeprefix("event: ")
                    elif line.startswith("data: "):
                        show(event, json.loads(line.removeprefix("data: ")), streamed)
                        streamed = event == "text_delta"


if __name__ == "__main__":
    main()
