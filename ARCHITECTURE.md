# Architecture

## Component diagram

```mermaid
flowchart LR
    Browser["Twiggy Genie web UI"] -->|"REST + SSE"| API["FastAPI app"]
    Agent["Genie agent"] -->|"OpenAI-compatible chat completions"| LLM["Configured LLM provider"]
    API --> Agent
    Agent -->|"JSON-RPC tools/list and tools/call; Bearer token"| MCP["Streamable HTTP MCP /mcp"]
    MCP --> Commerce["Commerce and guardrail functions"]
    API --> Commerce
    Commerce --> DB[("SQLite")]
    API --> DB
    Seed["JSON seed data + demo account"] --> DB
    Simulator["In-process order lifecycle simulator"] --> DB
    Agent -->|"Optional 3s request"| Weather["Open-Meteo"]
```

## Components and request flow

- `app/main.py` exposes account/profile, restaurant, cart, order, chat, and
  evaluation-token HTTP routes, including an authenticated order-status SSE
  stream. It initializes SQLite and serves `static/`.
- `app/commerce.py` implements restaurant search, menu retrieval, per-user
  carts, previews, order placement, cancellation, and tracking.
- `app/mcp_server.py` exposes the same commerce operations as authenticated
  JSON-RPC tools at `POST /mcp`. Tool input and output schemas come from
  Pydantic models. Each request is authorized with the user's bearer token.
- `app/agent.py` streams chat events to the browser. It fetches MCP schemas,
  calls the configured LLM, executes requested tools through `/mcp`, and emits
  tool traces and cart updates. Tool output is compacted only in the LLM
  context; the MCP results and UI trace remain complete. It also supplies
  recent order preferences and IST meal-time context to the LLM, with optional
  weather data from Open-Meteo.
- `app/guardrails.py` contains diet/allergen checks, confirmation parsing,
  location calculations, and restaurant-description sanitization.
- The order simulator advances orders through `PLACED`, `ACCEPTED`,
  `PREPARING`, `OUT_FOR_DELIVERY`, and `DELIVERED`. The browser's order stream
  polls the owning user's order every two seconds and emits only status
  changes; disconnecting or logging out closes the client stream.

The order flow is: user asks for an order -> agent uses search/menu/cart tools
-> `preview_order` returns the exact cart and an expiring confirmation ID ->
the agent presents the preview and waits for confirmation -> `place_order`
validates the ID and user/cart state -> the simulator updates order status.
Orders above INR 2,000 require a second explicit confirmation, enforced by the
commerce layer and agent flow. On each turn, the agent reloads the user's
latest unexpired, unused preview into trusted system context so a later
confirmation can reuse its ID without creating a replacement preview.

## MCP tools

The public tool names are part of the client contract:

1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

## Data model

The JSON files in `data/` seed 120 restaurant rows and 3,000 dish rows. The
40-intent file is used by `eval.py`. Seeding is idempotent for a populated
database: restaurant and dish records are loaded when their respective tables
are empty, and a demo login is created only if its email is absent.

```mermaid
erDiagram
    USERS ||--o{ TOKENS : authenticates
    USERS ||--o{ CARTS : owns
    USERS ||--o{ ORDER_CONFIRMATIONS : previews
    USERS ||--o{ ORDERS : places
    USERS ||--o{ CHAT_MESSAGES : chats
    RESTAURANTS ||--o{ DISHES : offers
    DISHES ||--o{ CARTS : selected
    RESTAURANTS ||--o{ ORDERS : receives
```

| Table | Purpose |
|---|---|
| `users` | Account, password hash, address, city, diet, allergens, and budget |
| `tokens` | SHA-256 hashes of opaque bearer tokens linked to a user |
| `restaurants` | Seeded restaurant location, cuisine, hours, rating, and open status |
| `dishes` | Seeded menu items, diet/allergen data, prices, spice, and prep time |
| `carts` | Per-user dish quantities; keyed by user and dish |
| `order_confirmations` | Expiring, single-use preview IDs, cart hashes, and high-value confirmation stage |
| `orders` | Per-user order snapshot, delivery details, and lifecycle status |
| `chat_messages` | Per-user/session chat history and tool traces |

`vegetarian` is accepted as an API diet alias and normalized to the canonical
stored value `veg`, so existing SQLite constraints remain compatible.

## Trade-offs and limitations

- SQLite and JSON seed files keep local setup simple and reproducible. This is
  not a horizontally scaled production database; concurrent production traffic
  would call for a managed relational database and migration tooling.
- The order lifecycle simulator runs as an in-process background task. It is
  suitable for a demo but is not durable across process restarts; production
  delivery events should use a persistent job queue.
- The agent uses an external OpenAI-compatible model for language
  understanding, while diet/allergen filtering and order-confirmation gates
  are enforced in application code. Provider availability, latency, quotas,
  and billing therefore remain external dependencies.
- Current time is computed locally in IST. Optional weather suggestions call
  Open-Meteo with a 3-second timeout and omit weather context if unavailable.
- Estimated model cost uses configured per-million-token prices and provider
  usage metadata. A zero configured price produces a zero estimate, not proof
  of zero provider billing.
