# Twiggy Genie

A food-ordering backend that AI assistants can use safely. It has a REST API, an MCP server and
its own chat agent, Genie, over the same rules: diet and allergy checks, spending limits, and an order that is placed only
after a preview is confirmed. Restaurants and dishes come from a fixed dataset in `data/`, and a
simulator moves orders from PLACED to DELIVERED. No real food or money is involved.

The web page at `/` is plain HTML, CSS and JavaScript in `app/static`: no framework and no build step.

## Local setup

You need Python 3.12 or newer and Docker. The commands are for PowerShell.

```powershell
docker compose up -d --wait
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Put the printed value in `.env` as `JWT_SECRET`. The app does not start without it. Then:

```powershell
python -m app.seed
uvicorn app.main:app --loop asyncio:SelectorEventLoop
```

The `--loop` option is needed on Windows, where the chat cannot save its conversations without it.
If you use another port, also set `PORT` to it, because Genie calls this server's own `/mcp`.

- Web page: http://127.0.0.1:8000. "Try a demo" needs no account, only `EVAL_TOKENS_ENABLED=true`.
- API documentation: http://127.0.0.1:8000/docs
- MCP server: `http://127.0.0.1:8000/mcp`
- Tests: `pip install -r requirements-dev.txt`, then `pytest`. The page is tested in a real browser:
  the installed Edge on Windows, elsewhere run `playwright install chromium` once. The tests rebuild
  the `twiggy` schema in `TEST_DATABASE_URL` and refuse to run if that is the main database.

## Get a test token

This creates a throwaway user. The token lasts 24 hours.

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

In PowerShell, quoting JSON for curl is awkward, so use this instead:

```powershell
$body = '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
(Invoke-RestMethod -Method Post -ContentType application/json -Body $body http://127.0.0.1:8000/api/eval/token).token
```

- `diet`: veg, eggetarian, nonveg or jain
- `city`: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai or Pune
- `allergens` and `budget` are optional

For a real account, use `POST /api/auth/signup`. It returns a token that lasts 7 days.

## Chat with Genie

Put a [Gemini API key](https://aistudio.google.com/apikey) in `.env` as `GEMINI_API_KEY` and restart
the server. Without a key, only the chat is unavailable. Then:

```powershell
python scripts/chat_demo.py --diet veg --allergens peanut --city Bengaluru
```

It creates a test user and shows each tool call with its timing. The API behind it:

- `POST /api/chat` with `{"conversation_id", "message"}` answers with Server-Sent Events: `text_delta`,
  `text_reset`, `text`, `tool_start`, `tool_end`, `cart`, `question`, `preview`, `order`, `error` and
  `done`. A `text_delta` is a piece of a reply that is still being written. The `text` event that
  follows is the whole reply and replaces the pieces. `text_reset` means to drop them, because that try
  failed or they were only notes about a search. A `question` can offer up to 3 `dishes`, each with its
  name, restaurant and price.
- `GET /api/chat/{conversation_id}` returns the history and any preview that waits for an answer.
- `GET /api/orders/{id}/events` streams the order's status until it is delivered or cancelled.

Genie never places an order by itself. Code shows the preview, and only a clear yes from the user,
such as "yes", "go ahead" or "haan ji", places it. "ok" does not count.

## Connect MCP Inspector

Run `npx @modelcontextprotocol/inspector`, choose the Streamable HTTP transport, enter
`http://127.0.0.1:8000/mcp`, and add the header `Authorization` with the value `Bearer <token>`.

Or list the tools from the command line:

```bash
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http \
  --method tools/list --header "Authorization: Bearer <token>"
```

## Connect Claude Desktop

Claude Desktop connects through [mcp-remote](https://github.com/punkpeye/mcp-remote), which needs
Node.js. Open Settings > Developer > Edit Config, add this, and restart Claude Desktop:

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://YOUR-HOST/mcp",
        "--transport",
        "http-only",
        "--header",
        "Authorization:${AUTH_HEADER}"
      ],
      "env": {
        "AUTH_HEADER": "Bearer YOUR-TOKEN"
      }
    }
  }
}
```

Keep the header value in `env`, and put no space after `Authorization:`. On Windows, spaces inside
`args` break the command. For a local server, use `http://127.0.0.1:8000/mcp` as the address.

## Deploy

The `Dockerfile` runs the app on Railway or any other container host. Set these variables:

| Variable | Value |
|---|---|
| `DATABASE_URL` | The Supabase **session pooler** URL (port 5432). `postgres://` and `postgresql://` both work. |
| `JWT_SECRET` | A new random value of at least 32 characters, not the local one |
| `COOKIE_SECURE` | `true` |
| `GEMINI_API_KEY` | Your Gemini key, for the chat |

On Railway, also set these in the service's settings. The `Dockerfile` is found automatically.

| Setting | Value |
|---|---|
| Pre-deploy command | `python -m app.seed` |
| Healthcheck path | `/health` |

After a deploy, check the whole order flow. This needs `EVAL_TOKENS_ENABLED`, and leaves one test
user and one order behind:

```powershell
python scripts/smoke_test.py https://YOUR-HOST
```

Run one instance only. The rate limits, the order simulator and the check for one running
chat turn per conversation live inside the process.

## Known limits

- Logging out clears the cookie but does not revoke the token. A copied token works until it expires.
- The server cannot prove that a human confirmed an order. It enforces the preview, the single-use
  confirmation id and the second confirmation, but an outside MCP client could send them on its own.
- The dataset labels only dairy, gluten, soy, peanut, tree nut, egg and shellfish. Other allergies
  give a warning, but no dish is blocked for them.
- Conversations are stored in the database without an end date, and they include what users typed.
  They are sent to Google's Gemini API.
- Anyone can create test users while `EVAL_TOKENS_ENABLED` is true. That is the default.
