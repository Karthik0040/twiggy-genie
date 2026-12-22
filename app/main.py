from collections.abc import AsyncIterator
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sqlite3
import uuid

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

from app.agent import get_chat_history, run_genie_stream
from app.auth import (
    authenticate_user,
    create_user_with_token,
    get_user_by_token,
    revoke_token,
    update_user_profile,
)
from app.commerce import (
    CommerceError,
    add_to_cart,
    cancel_order,
    clear_cart,
    get_menu,
    list_orders,
    place_order,
    preview_order,
    remove_from_cart,
    search_restaurants,
    track_order,
    view_cart,
)
from app.db import init_db
from app.mcp_server import router as mcp_router, spawn_order_simulator
from app.schemas import (
    AddToCartInput,
    AuthResponse,
    ChatRequest,
    DietType,
    EvalTokenRequest,
    LoginRequest,
    PlaceOrderInput,
    ProfileUpdateRequest,
    SignupRequest,
    TokenResponse,
)

STATIC_DIR: Path = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite schema and seed dataset on startup."""
    init_db()
    yield


app: FastAPI = FastAPI(title="Twiggy Genie API", version="1.0.0", lifespan=lifespan)
cors_origins: list[str] = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(mcp_router)


def _get_raw_token(request: Request) -> str:
    """Extract bearer token from request headers or raise HTTP 401."""
    header: str = request.headers.get("authorization", "").strip()
    parts: list[str] = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    return parts[1].strip()


def require_user(request: Request) -> dict[str, object]:
    """Authenticate the caller via bearer token and return their user dict."""
    token: str = _get_raw_token(request)
    user: dict[str, object] | None = get_user_by_token(token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid bearer token.")
    return user


@app.get("/")
def serve_ui() -> FileResponse:
    """Serve the Genie web application."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    """Return service liveness status."""
    return {"status": "ok"}


@app.post("/api/eval/token", response_model=TokenResponse)
def eval_token(payload: EvalTokenRequest) -> dict[str, str]:
    """Provision a fresh isolated user with the requested eval profile and return its MCP bearer token."""
    email: str = f"eval-{uuid.uuid4().hex[:12]}@twiggy.local"
    address: str = payload.address or f"{payload.city} Central"
    token, _ = create_user_with_token(
        email=email,
        password=uuid.uuid4().hex,
        name="Eval User",
        address=address,
        city=payload.city,
        diet=payload.diet,
        allergens=payload.allergens,
        budget=payload.budget,
        lat=payload.lat,
        lng=payload.lng,
    )
    return {"token": token}


@app.post("/api/auth/signup", response_model=AuthResponse)
def signup(payload: SignupRequest) -> dict[str, object]:
    """Register a new user account and issue a bearer token."""
    try:
        token, user = create_user_with_token(
            email=payload.email,
            password=payload.password,
            name=payload.name,
            address=payload.address,
            city=payload.city,
            diet=payload.diet,
            allergens=payload.allergens,
            budget=payload.budget,
            lat=payload.lat,
            lng=payload.lng,
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Email is already registered.") from exc
    return {"token": token, "user": user}


@app.post("/api/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest) -> dict[str, object]:
    """Authenticate an existing user and issue a bearer token."""
    result: tuple[str, dict[str, object]] | None = authenticate_user(payload.email, payload.password)
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token, user = result
    return {"token": token, "user": user}


@app.post("/api/auth/logout")
def logout(request: Request) -> dict[str, str]:
    """Revoke the caller's current bearer token."""
    revoke_token(_get_raw_token(request))
    return {"status": "logged_out"}


@app.get("/api/profile")
def get_profile(user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Return the authenticated user's profile."""
    return user


@app.put("/api/profile")
def put_profile(
    payload: ProfileUpdateRequest,
    user: dict[str, object] = Depends(require_user),
) -> dict[str, object]:
    """Update the authenticated user's profile preferences."""
    return update_user_profile(str(user["id"]), payload.model_dump(exclude_none=True))


@app.get("/api/restaurants")
def api_search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    diet: DietType | None = None,
    veg_only: bool | None = None,
    max_price: int | None = Query(default=None, ge=0),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    query: str | None = None,
    include_closed: bool = False,
    limit: int = Query(default=15, ge=1, le=50),
    user: dict[str, object] = Depends(require_user),
) -> dict[str, object]:
    """Search restaurants using filters, ETA, and user safety guardrails."""
    return search_restaurants(
        user,
        city=city,
        cuisine=cuisine,
        diet=diet,
        veg_only=veg_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        min_spice=min_spice,
        query=query,
        include_closed=include_closed,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu")
def api_get_menu(
    restaurant_id: str,
    max_price: int | None = Query(default=None, ge=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    user: dict[str, object] = Depends(require_user),
) -> dict[str, object]:
    """Fetch a restaurant menu annotated with ETA and per-user safety flags."""
    try:
        return get_menu(user, restaurant_id, max_price=max_price, min_spice=min_spice)
    except CommerceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/cart")
def api_view_cart(user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Return the user's current cart."""
    return view_cart(user)


@app.post("/api/cart/items")
def api_add_to_cart(
    payload: AddToCartInput,
    user: dict[str, object] = Depends(require_user),
) -> dict[str, object]:
    """Add, update, or swap a dish in the user's cart."""
    try:
        return add_to_cart(
            user,
            dish_id=payload.dish_id,
            quantity=payload.quantity,
            replace_dish_id=payload.replace_dish_id,
            replace_cart=payload.replace_cart,
        )
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/cart/items/{dish_id}")
def api_remove_cart_item(dish_id: str, user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Remove a dish from the user's cart."""
    return remove_from_cart(user, dish_id)


@app.delete("/api/cart")
def api_clear_cart(user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Clear all items from the user's cart."""
    return clear_cart(user)


@app.post("/api/orders/preview")
def api_preview_order(user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Create an expiring order preview and confirmation_id."""
    try:
        return preview_order(user)
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/orders")
async def api_place_order(
    payload: PlaceOrderInput,
    user: dict[str, object] = Depends(require_user),
) -> dict[str, object]:
    """Place an order using a valid confirmation_id and start lifecycle simulation."""
    try:
        order: dict[str, object] = place_order(
            user,
            confirmation_id=payload.confirmation_id,
            confirm_high_value=payload.confirm_high_value,
        )
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    spawn_order_simulator(str(order["order_id"]))
    return order


@app.get("/api/orders")
def api_list_orders(user: dict[str, object] = Depends(require_user)) -> list[dict[str, object]]:
    """List orders belonging to the authenticated user."""
    return list_orders(user)


@app.get("/api/orders/{order_id}")
def api_track_order(order_id: str, user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Track a single order belonging to the authenticated user."""
    try:
        return track_order(user, order_id)
    except CommerceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/orders/{order_id}/stream")
async def api_stream_order(
    order_id: str,
    request: Request,
    user: dict[str, object] = Depends(require_user),
) -> StreamingResponse:
    """Stream order status transitions over SSE until delivered or cancelled."""
    try:
        initial: dict[str, object] = track_order(user, order_id)
    except CommerceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def event_generator() -> AsyncIterator[str]:
        last_status: str = ""
        current: dict[str, object] = initial
        for _ in range(90):
            if await request.is_disconnected():
                break
            status: str = str(current["status"])
            if status != last_status:
                last_status = status
                payload: dict[str, object] = {
                    "order_id": current["order_id"],
                    "restaurant_name": current["restaurant_name"],
                    "status": status,
                    "eta_minutes": current["eta_minutes"],
                    "total": current["total"],
                }
                yield f"event: order_status\ndata: {json.dumps(payload)}\n\n"
                if status in ("DELIVERED", "CANCELLED"):
                    break
            await asyncio.sleep(2.0)
            try:
                current = track_order(user, order_id)
            except CommerceError:
                break

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/orders/{order_id}/cancel")
def api_cancel_order(order_id: str, user: dict[str, object] = Depends(require_user)) -> dict[str, object]:
    """Cancel an order belonging to the authenticated user if allowed."""
    try:
        return cancel_order(user, order_id)
    except CommerceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/chat/history")
def api_chat_history(
    session_id: str = Query(default="default", min_length=1),
    user: dict[str, object] = Depends(require_user),
) -> list[dict[str, object]]:
    """Return persisted Genie chat messages for the authenticated user and session."""
    return get_chat_history(str(user["id"]), session_id)


@app.post("/api/chat")
async def api_chat(
    payload: ChatRequest,
    request: Request,
    user: dict[str, object] = Depends(require_user),
) -> StreamingResponse:
    """Stream Genie agent replies, visible tool calls, and live cart updates via SSE."""
    raw_token: str = _get_raw_token(request)
    return StreamingResponse(
        run_genie_stream(user, raw_token, payload.message, payload.session_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
