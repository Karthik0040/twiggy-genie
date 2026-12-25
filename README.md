# Twiggy Genie

Twiggy Genie is a restaurant-commerce API, an authenticated Streamable HTTP MCP
server, and a web chat agent that uses the MCP tools to search menus and manage
orders. The sample dataset contains 120 restaurants, 3,000 dishes, and 40
evaluation intents.

## Live deployment

[Twiggy Genie on Render](https://twiggy-genie-efzb.onrender.com)

## Setup

Requirements: Python 3.10 or later.

```powershell
cd twiggy-genie
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

The app reads settings from process environment variables; it does not load
`.env` automatically. In PowerShell, load the local file into the current
process before starting the server:

```powershell
Get-Content .env |
  Where-Object { $_ -and -not $_.TrimStart().StartsWith('#') } |
  ForEach-Object {
    $name, $value = $_ -split '=', 2
    [Environment]::SetEnvironmentVariable($name.Trim(), $value.Trim(), 'Process')
  }
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

For Bash, use `set -a; . ./.env; set +a` before running
`uvicorn app.main:app --host 127.0.0.1 --port 8000`.

Open `http://127.0.0.1:8000`; interactive API documentation is at `/docs`.
Do not commit `.env`, provider credentials, or database files. `.env.example`
contains placeholders only.

## Accounts and test access

The database seeds an idempotent demo login:

| Email | Password |
|---|---|
| `demo@twiggy.local` | `DemoPass123!` |

This account is shared and intended only for evaluation with demo data; do not
store personal or sensitive information in it. You can also create a separate
account from the web UI or call `POST /api/auth/signup`. The evaluation token
endpoint creates a new isolated user for each request and returns a bearer
token. For example:

```powershell
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/eval/token `
  -ContentType 'application/json' `
  -Body '{"diet":"vegetarian","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Pass the returned token as `Authorization: Bearer <token>` when calling the
MCP server. Supported profile diets include `veg`, `vegetarian`, `jain`,
`eggetarian`, and `nonveg`; `vegetarian` is stored canonically as `veg`.

## API and MCP contract

The main HTTP routes are:

- `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`
- `GET /api/profile`, `PUT /api/profile`
- `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}/menu`
- `GET /api/cart`, `POST /api/cart/items`, `DELETE /api/cart`,
  `DELETE /api/cart/items/{dish_id}`
- `POST /api/orders/preview`, `POST /api/orders`, `GET /api/orders`,
  `GET /api/orders/{order_id}`, `GET /api/orders/{order_id}/stream`,
  `POST /api/orders/{order_id}/cancel`
- `POST /api/chat` streams assistant text, tool traces, cart updates, and
  completion metadata using Server-Sent Events.
- `POST /api/eval/token` provisions an isolated test user.
- `POST /mcp` accepts authenticated JSON-RPC Streamable HTTP requests.

The MCP tool names are `search_restaurants`, `get_menu`, `add_to_cart`,
`view_cart`, `preview_order`, `place_order`, `track_order`, and `cancel_order`.
Input and output schemas are exposed through `tools/list`. `place_order`
requires an unexpired `confirmation_id` from `preview_order`; orders above
INR 2,000 require a second explicit confirmation.

The web UI also supports Web Speech API voice input (Chrome/Edge on HTTPS or
localhost), an optional spoken assistant reply, "Suggest for right now" and
"Order my usual" quick prompts, and safe bold formatting in assistant replies.
After a successful `place_order`, it opens the authenticated order-status SSE
stream; the bearer token is sent in the Authorization header, never in the URL.

## Tests and evaluation

Run unit tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Run at least 25 sample intents against a running server:

```powershell
.\.venv\Scripts\python.exe eval.py --base-url http://127.0.0.1:8000 --limit 25 --delay 15
```

The evaluator reports task success, constraint violations, average tool calls,
latency, and estimated cost. Two local 25-intent runs are recorded below. Both
had the same high-value-warning failure for intent 5; a further run after the
latest prompt update is pending. Run 2 had a 15-second delay between intents,
so its wall-clock duration was about 10.3 minutes; latency is per request. The
runs used the provider's free tier; no 429 or 503 errors were reported in Run 2.

| Metric | Run 1 (before prompt tuning) | Run 2 (after initial prompt tuning) |
|---|---:|---:|
| Task success | 24/25 (96.0%) | 24/25 (96.0%) |
| Constraint violations | 1 | 1 |
| Average tool calls | 3.40 | 3.12 |
| Average latency | 20,993 ms | 10,305 ms |
| p95 latency | 53,519 ms | 22,381 ms |
| Estimated total cost | $0.00000 | $0.00000 |

Intent 5 requested 10 paneer biryanis in Pune, where the dataset has no biryani
restaurant. The response did not explain that orders above INR 2,000 require a
second confirmation. The first prompt adjustment added a general warning for
high-quantity or high-value requests when the item was unavailable; Run 2 still
missed the warning. A subsequent adjustment explicitly covers requests for 10
or more units and forbids claiming an uncalculated total. That adjustment has
not yet been evaluated. The reported cost is an estimate based on configured
per-token rates, not a provider invoice; both configured rates were zero for
these runs, so the estimate is not a record of actual provider billing.

## Feature status

| Area | Status |
|---|---|
| Per-user signup/login, profile, and bearer-token isolation | Implemented; covered by unit tests |
| Restaurant/menu search, cart, order preview, and order lifecycle simulator | Implemented; core behavior tested |
| Authenticated MCP endpoint and required tool schemas | Implemented; local endpoint smoke-tested |
| Streaming agent, visible tool traces, live cart, order tracking | Implemented |
| Hinglish confirmations and recent-order preference context | Implemented; unit tested |
| IST meal-time and optional weather context | Implemented; network fallback unit tested |
| Voice input/output, quick suggestions, safe bold rendering, live order-status SSE | Implemented; UI and SSE endpoint tested; mic/speech hardware behavior needs device check |
| Diet/allergen checks, prompt-injection handling, and two-stage confirmation | Implemented in code; unit tests pass |
| 25-intent evaluation | Two runs recorded at 24/25; intent 5 remains under retest |
| Empty-cart "make it two" and full UI order-confirmation walkthrough | Deployed UI shows preview -> "yes" -> successful order; empty-cart clarification not independently verified |
| Public live deployment and incognito-access check | Live URL loads the login page in a fresh browser tab; incognito-specific access check not completed |

## AI usage log

The local example configuration targets `gemini-3.5-flash-lite` through
Gemini's OpenAI-compatible endpoint. Set `LLM_API_KEY` only in your ignored
local `.env`; never commit it. The agent reads provider token usage from
responses and reports estimated per-turn cost in the chat completion event.
`eval.py` aggregates estimated costs for each run. Current recorded estimates
are the two `$0.00000` rows above; these reflect the configured zero-rate
estimates and must not be read as provider billing data. No provider key or
private usage data is included in this repository.

AI assistance was used to scaffold and refine the API, MCP integration, agent,
web UI, tests, and documentation. Manual development/debugging included
configuring the local provider environment, investigating upstream
authentication/availability errors, adding bounded 429/503 retries, checking
the MCP and core test flows, and using eval results to identify and tune the
Intent #5 high-value warning. Run 2 still failed that warning; the latest
10-unit prompt adjustment has not yet been evaluated. The agent can also use
recent non-cancelled orders and IST meal-time/weather context for suggestions;
weather lookup has a short timeout and falls back silently when unavailable.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the component diagram, data model,
request flow, and design trade-offs.
