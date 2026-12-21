import asyncio
import json
from typing import Callable
import uuid

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from app.auth import get_user_by_token
from app.commerce import (
    CommerceError,
    add_to_cart,
    cancel_order,
    get_menu,
    place_order,
    preview_order,
    search_restaurants,
    simulate_order_lifecycle,
    track_order,
    view_cart,
)
from app.schemas import (
    AddToCartInput,
    CancelOrderInput,
    CartOutput,
    GetMenuInput,
    GetMenuOutput,
    OrderOutput,
    PlaceOrderInput,
    PreviewOrderInput,
    PreviewOrderOutput,
    SearchRestaurantsInput,
    SearchRestaurantsOutput,
    TrackOrderInput,
    ViewCartInput,
)

router: APIRouter = APIRouter()
_background_tasks: set[asyncio.Task[None]] = set()

ToolSpec = tuple[str, type[BaseModel], type[BaseModel], Callable[..., dict[str, object]]]

TOOL_SPECS: dict[str, ToolSpec] = {
    "search_restaurants": (
        "Search open restaurants matching city, cuisine, diet, price, rating, spice, ETA, and allergen safety rules.",
        SearchRestaurantsInput,
        SearchRestaurantsOutput,
        search_restaurants,
    ),
    "get_menu": (
        "Fetch a restaurant's menu annotated with ETA and per-user diet/allergen safety flags.",
        GetMenuInput,
        GetMenuOutput,
        get_menu,
    ),
    "add_to_cart": (
        "Add, update quantity (0 removes), or swap a dish in the user's cart after enforcing diet, allergen, and open checks.",
        AddToCartInput,
        CartOutput,
        add_to_cart,
    ),
    "view_cart": (
        "View the authenticated user's current cart, subtotal, ETA, budget status, and high-value flag.",
        ViewCartInput,
        CartOutput,
        view_cart,
    ),
    "preview_order": (
        "Re-validate the cart against all guardrails and issue an expiring confirmation_id required by place_order.",
        PreviewOrderInput,
        PreviewOrderOutput,
        preview_order,
    ),
    "place_order": (
        "Place an order using a valid, unexpired confirmation_id from preview_order. Orders over 2000 INR require confirm_high_value=true after explicit second user confirmation.",
        PlaceOrderInput,
        OrderOutput,
        place_order,
    ),
    "track_order": (
        "Track the current lifecycle status of an order belonging to the authenticated user.",
        TrackOrderInput,
        OrderOutput,
        track_order,
    ),
    "cancel_order": (
        "Cancel an order belonging to the authenticated user if it is not yet out for delivery.",
        CancelOrderInput,
        OrderOutput,
        cancel_order,
    ),
}


def spawn_order_simulator(order_id: str) -> None:
    """Schedule the order-status lifecycle simulator without losing the task reference."""
    task: asyncio.Task[None] = asyncio.create_task(simulate_order_lifecycle(order_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _extract_bearer_token(request: Request) -> str | None:
    """Extract bearer token value from the Authorization header."""
    header: str = request.headers.get("authorization", "").strip()
    parts: list[str] = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None


def _jsonrpc_error(req_id: object, code: int, message: str) -> dict[str, object]:
    """Build a JSON-RPC 2.0 error payload."""
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _handle_tool_call(
    user: dict[str, object],
    params: dict[str, object],
    turn_id: str | None,
) -> dict[str, object]:
    """Validate and execute one MCP tool call scoped to the authenticated user."""
    name: str = str(params.get("name", ""))
    arguments: object = params.get("arguments", {})
    if name not in TOOL_SPECS:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": f"Unknown tool: {name}"})}],
            "isError": True,
        }
    if not isinstance(arguments, dict):
        return {
            "content": [{"type": "text", "text": json.dumps({"error": "Tool arguments must be an object."})}],
            "isError": True,
        }
    _, input_model, output_model, handler = TOOL_SPECS[name]
    try:
        validated: BaseModel = input_model.model_validate(arguments)
        kwargs: dict[str, object] = validated.model_dump()
        if name == "preview_order":
            kwargs["created_turn_id"] = turn_id
        raw_result: dict[str, object] = handler(user, **kwargs)
        checked: dict[str, object] = output_model.model_validate(raw_result).model_dump()
    except ValidationError as exc:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": exc.errors()})}],
            "isError": True,
        }
    except CommerceError as exc:
        return {
            "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
            "isError": True,
        }
    if name == "place_order":
        spawn_order_simulator(str(checked["order_id"]))
    return {
        "content": [{"type": "text", "text": json.dumps(checked)}],
        "structuredContent": checked,
        "isError": False,
    }


def _dispatch_rpc(
    message: dict[str, object],
    user: dict[str, object],
    turn_id: str | None,
) -> tuple[dict[str, object] | None, str | None]:
    """Process one JSON-RPC 2.0 request and return an optional response and session ID."""
    method: str = str(message.get("method", ""))
    has_id: bool = "id" in message
    req_id: object = message.get("id")
    params_obj: object = message.get("params")
    params: dict[str, object] = params_obj if isinstance(params_obj, dict) else {}

    if not has_id or method.startswith("notifications/"):
        return None, None
    if method == "initialize":
        client_version: str = str(params.get("protocolVersion") or "2025-03-26")
        session_id: str = uuid.uuid4().hex
        return (
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "twiggy-genie", "version": "1.0.0"},
                },
            },
            session_id,
        )
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, None
    if method == "tools/list":
        tools: list[dict[str, object]] = [
            {
                "name": tool_name,
                "description": desc,
                "inputSchema": in_model.model_json_schema(),
                "outputSchema": out_model.model_json_schema(),
            }
            for tool_name, (desc, in_model, out_model, _) in TOOL_SPECS.items()
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}, None
    if method == "tools/call":
        return {"jsonrpc": "2.0", "id": req_id, "result": _handle_tool_call(user, params, turn_id)}, None
    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}"), None


@router.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    """Handle Streamable HTTP MCP JSON-RPC 2.0 requests authenticated per user."""
    raw_token: str | None = _extract_bearer_token(request)
    if not raw_token:
        return JSONResponse(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
            content=_jsonrpc_error(None, -32001, "Missing bearer token."),
        )
    user: dict[str, object] | None = get_user_by_token(raw_token)
    if user is None:
        return JSONResponse(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
            content=_jsonrpc_error(None, -32001, "Invalid bearer token."),
        )
    try:
        payload: object = await request.json()
    except ValueError:
        return JSONResponse(status_code=400, content=_jsonrpc_error(None, -32700, "Invalid JSON."))

    turn_id: str | None = request.headers.get("x-genie-turn-id") or None
    if isinstance(payload, list):
        responses: list[dict[str, object]] = []
        session_id: str | None = None
        for item in payload:
            if not isinstance(item, dict):
                responses.append(_jsonrpc_error(None, -32600, "Invalid request object."))
                continue
            resp, sid = _dispatch_rpc(item, user, turn_id)
            if sid:
                session_id = sid
            if resp is not None:
                responses.append(resp)
        if not responses:
            return Response(status_code=202)
        headers: dict[str, str] = {"Mcp-Session-Id": session_id} if session_id else {}
        return JSONResponse(content=responses, headers=headers)

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content=_jsonrpc_error(None, -32600, "Invalid JSON-RPC payload."))
    resp, session_id = _dispatch_rpc(payload, user, turn_id)
    if resp is None:
        return Response(status_code=202)
    headers = {"Mcp-Session-Id": session_id} if session_id else {}
    return JSONResponse(content=resp, headers=headers)


@router.get("/mcp")
async def mcp_get() -> Response:
    """Reject unsolicited server-initiated SSE streams on stateless Streamable HTTP."""
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp")
async def mcp_delete() -> Response:
    """Acknowledge stateless MCP session termination."""
    return Response(status_code=204)
