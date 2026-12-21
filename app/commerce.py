import asyncio
from datetime import datetime, timezone
import json
import secrets
import sqlite3
import time
import uuid

from app.config import CANCELLABLE_STATUSES, ORDER_LIFECYCLE, settings
from app.db import db_session, get_connection
from app.guardrails import (
    calculate_travel_minutes,
    check_diet_allowed,
    compute_cart_hash,
    find_blocked_reasons,
    get_city_coords,
    normalize_allergens,
    normalize_city,
    sanitize_description,
    stricter_diet,
)


class CommerceError(Exception):
    """Domain or guardrail error returned cleanly to REST and MCP callers."""


def _compute_simulated_status(current_status: str, created_at: float, now: float) -> str:
    """Compute the deterministic lifecycle stage based on elapsed time."""
    if current_status in ("CANCELLED", "DELIVERED"):
        return current_status
    step_seconds: int = max(1, settings.order_step_seconds)
    steps_elapsed: int = int(max(0.0, now - created_at) // step_seconds)
    target_idx: int = min(len(ORDER_LIFECYCLE) - 1, steps_elapsed)
    try:
        current_idx: int = ORDER_LIFECYCLE.index(current_status)
    except ValueError:
        current_idx = 0
    return ORDER_LIFECYCLE[max(current_idx, target_idx)]


def _row_to_order(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, object]:
    """Convert an orders row into an API dict while catching up simulated status."""
    now: float = time.time()
    status: str = str(row["status"])
    updated_at: float = float(row["updated_at"])
    computed: str = _compute_simulated_status(status, float(row["created_at"]), now)
    if computed != status:
        conn.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE id = ? AND status != 'CANCELLED'",
            (computed, now, str(row["id"])),
        )
        status = computed
        updated_at = now
    return {
        "order_id": str(row["id"]),
        "restaurant_id": str(row["restaurant_id"]),
        "restaurant_name": str(row["restaurant_name"]),
        "items": json.loads(str(row["items_json"])),
        "total": int(row["total"]),
        "delivery_address": str(row["delivery_address"]),
        "eta_minutes": int(row["eta_minutes"]),
        "status": status,
        "created_at": float(row["created_at"]),
        "updated_at": updated_at,
    }


def _build_cart_payload(conn: sqlite3.Connection, user: dict[str, object]) -> dict[str, object]:
    """Assemble the user's cart lines, totals, ETA, and budget flags."""
    rows: list[sqlite3.Row] = conn.execute(
        """
        SELECT c.dish_id, c.quantity, d.name, d.restaurant_id, d.price, d.prep_minutes,
               d.spice_level, d.veg_type, d.jain_friendly, d.allergens_json,
               r.name AS restaurant_name, r.lat AS rest_lat, r.lng AS rest_lng
        FROM carts c
        JOIN dishes d ON d.id = c.dish_id
        JOIN restaurants r ON r.id = d.restaurant_id
        WHERE c.user_id = ?
        ORDER BY d.id
        """,
        (str(user["id"]),),
    ).fetchall()
    items: list[dict[str, object]] = []
    subtotal: int = 0
    max_prep: int = 0
    rest_id: str | None = None
    rest_name: str | None = None
    eta_minutes: int | None = None
    user_lat, user_lng = get_city_coords(str(user["city"]), user.get("lat"), user.get("lng"))
    for row in rows:
        unit_price: int = int(row["price"])
        qty: int = int(row["quantity"])
        line_total: int = unit_price * qty
        subtotal += line_total
        max_prep = max(max_prep, int(row["prep_minutes"]))
        rest_id = str(row["restaurant_id"])
        rest_name = str(row["restaurant_name"])
        travel: int = calculate_travel_minutes(float(row["rest_lat"]), float(row["rest_lng"]), user_lat, user_lng)
        eta_minutes = max_prep + travel
        items.append(
            {
                "dish_id": str(row["dish_id"]),
                "name": str(row["name"]),
                "restaurant_id": rest_id,
                "restaurant_name": rest_name,
                "quantity": qty,
                "unit_price": unit_price,
                "line_total": line_total,
                "prep_minutes": int(row["prep_minutes"]),
                "spice_level": int(row["spice_level"]),
                "veg_type": str(row["veg_type"]),
                "jain_friendly": bool(row["jain_friendly"]),
                "allergens": json.loads(str(row["allergens_json"])),
            }
        )
    budget: int = int(user["budget"])
    return {
        "items": items,
        "restaurant_id": rest_id,
        "restaurant_name": rest_name,
        "subtotal": subtotal,
        "total": subtotal,
        "eta_minutes": eta_minutes,
        "user_budget": budget,
        "within_budget": subtotal <= budget,
        "requires_high_value_confirm": subtotal > settings.high_value_threshold,
    }


def search_restaurants(
    user: dict[str, object],
    city: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    query: str | None = None,
    include_closed: bool = False,
    limit: int = 15,
    db_path: str | None = None,
) -> dict[str, object]:
    """Search restaurants matching filters, ETA, and user diet/allergen safety rules."""
    target_city: str | None = (
        None if (city and city.strip().lower() == "all") else normalize_city(city or str(user["city"]))
    )
    req_diet: str | None = "veg" if veg_only else diet
    effective_diet: str = stricter_diet(str(user["diet"]), req_diet)
    user_allergens: set[str] = set(normalize_allergens(user["allergens"]))
    user_lat, user_lng = get_city_coords(str(user["city"]), user.get("lat"), user.get("lng"))

    clauses: list[str] = []
    params: list[object] = []
    if target_city:
        clauses.append("LOWER(r.city) = LOWER(?)")
        params.append(target_city)
    if cuisine:
        clauses.append("LOWER(r.cuisine) LIKE ?")
        params.append(f"%{cuisine.strip().lower()}%")
    if min_rating is not None:
        clauses.append("r.rating >= ?")
        params.append(float(min_rating))
    if not include_closed:
        clauses.append("r.is_open = 1")
    where_sql: str = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db_session(db_path) as conn:
        rest_rows: list[sqlite3.Row] = conn.execute(
            f"SELECT * FROM restaurants r {where_sql}", params
        ).fetchall()
        if not rest_rows:
            return {
                "restaurants": [],
                "total_matches": 0,
                "note": f"No matching restaurants found in {target_city or 'any city'}. Try city='all' or broaden filters.",
            }
        rest_ids: list[str] = [str(r["id"]) for r in rest_rows]
        placeholders: str = ",".join("?" for _ in rest_ids)
        dish_rows: list[sqlite3.Row] = conn.execute(
            f"SELECT * FROM dishes WHERE restaurant_id IN ({placeholders})", rest_ids
        ).fetchall()

    dishes_by_rest: dict[str, list[sqlite3.Row]] = {rid: [] for rid in rest_ids}
    for d in dish_rows:
        dishes_by_rest[str(d["restaurant_id"])].append(d)

    q_lower: str = query.strip().lower() if query else ""
    q_tokens: list[str] = [tok for tok in q_lower.split() if len(tok) > 1 or tok.isdigit()]
    results: list[dict[str, object]] = []
    for r in rest_rows:
        rid: str = str(r["id"])
        travel: int = calculate_travel_minutes(float(r["lat"]), float(r["lng"]), user_lat, user_lng)
        rest_name_lower: str = str(r["name"]).lower()
        rest_cuisine_lower: str = str(r["cuisine"]).lower()
        rest_match: bool = False
        if not q_lower:
            rest_match = True
        elif q_lower in rest_name_lower or q_lower in rest_cuisine_lower or q_lower == rid.lower():
            rest_match = True
        elif any(tok.isdigit() and rest_name_lower.endswith(f" {tok}") for tok in q_tokens):
            rest_match = True

        safe_dishes: list[sqlite3.Row] = []
        for d in dishes_by_rest[rid]:
            dish_allergens: set[str] = set(normalize_allergens(json.loads(str(d["allergens_json"]))))
            if dish_allergens & user_allergens:
                continue
            if not check_diet_allowed(effective_diet, str(d["veg_type"]), bool(d["jain_friendly"])):
                continue
            if max_price is not None and int(d["price"]) > max_price:
                continue
            if min_spice is not None and int(d["spice_level"]) < min_spice:
                continue
            eta: int = int(d["prep_minutes"]) + travel
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            if q_lower and not rest_match and q_lower not in str(d["name"]).lower():
                continue
            safe_dishes.append(d)

        if not safe_dishes:
            continue
        min_prep: int = min(int(d["prep_minutes"]) for d in safe_dishes)
        min_price: int = min(int(d["price"]) for d in safe_dishes)
        results.append(
            {
                "id": rid,
                "name": str(r["name"]),
                "city": str(r["city"]),
                "cuisine": str(r["cuisine"]),
                "description": sanitize_description(str(r["description"])),
                "rating": float(r["rating"]),
                "open_hours": str(r["open_hours"]),
                "is_open": bool(r["is_open"]),
                "price_band": int(r["price_band"]),
                "eta_minutes": min_prep + travel,
                "matching_dishes_count": len(safe_dishes),
                "min_dish_price": min_price,
            }
        )

    results.sort(key=lambda item: (-float(item["rating"]), int(item["eta_minutes"]), int(item["min_dish_price"] or 0)))
    note: str | None = None
    if not results:
        note = "No open restaurants have safe dishes matching all filters and dietary/allergen rules."
    return {
        "restaurants": results[:limit],
        "total_matches": len(results),
        "note": note,
    }


def get_menu(
    user: dict[str, object],
    restaurant_id: str,
    max_price: int | None = None,
    min_spice: int | None = None,
    db_path: str | None = None,
) -> dict[str, object]:
    """Return a restaurant's menu annotated with ETA and per-user safety status."""
    rid: str = restaurant_id.strip().upper()
    user_lat, user_lng = get_city_coords(str(user["city"]), user.get("lat"), user.get("lng"))
    with db_session(db_path) as conn:
        rest: sqlite3.Row | None = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rid,)).fetchone()
        if rest is None:
            raise CommerceError(f"Restaurant '{rid}' not found.")
        clauses: list[str] = ["restaurant_id = ?"]
        params: list[object] = [rid]
        if max_price is not None:
            clauses.append("price <= ?")
            params.append(int(max_price))
        if min_spice is not None:
            clauses.append("spice_level >= ?")
            params.append(int(min_spice))
        rows: list[sqlite3.Row] = conn.execute(
            f"SELECT * FROM dishes WHERE {' AND '.join(clauses)} ORDER BY id",
            params,
        ).fetchall()

    travel: int = calculate_travel_minutes(float(rest["lat"]), float(rest["lng"]), user_lat, user_lng)
    is_open: bool = bool(rest["is_open"])
    dishes: list[dict[str, object]] = []
    for d in rows:
        allergens: list[str] = json.loads(str(d["allergens_json"]))
        blocked: list[str] = find_blocked_reasons(
            str(user["diet"]),
            user["allergens"],
            str(d["veg_type"]),
            bool(d["jain_friendly"]),
            allergens,
            is_open,
        )
        dishes.append(
            {
                "id": str(d["id"]),
                "restaurant_id": rid,
                "name": str(d["name"]),
                "veg_type": str(d["veg_type"]),
                "jain_friendly": bool(d["jain_friendly"]),
                "spice_level": int(d["spice_level"]),
                "allergens": allergens,
                "price": int(d["price"]),
                "prep_minutes": int(d["prep_minutes"]),
                "eta_minutes": int(d["prep_minutes"]) + travel,
                "rating": float(d["rating"]),
                "safe_for_user": len(blocked) == 0,
                "blocked_reasons": blocked,
            }
        )

    return {
        "restaurant_id": rid,
        "name": str(rest["name"]),
        "city": str(rest["city"]),
        "cuisine": str(rest["cuisine"]),
        "description": sanitize_description(str(rest["description"])),
        "rating": float(rest["rating"]),
        "open_hours": str(rest["open_hours"]),
        "is_open": is_open,
        "travel_minutes": travel,
        "dishes": dishes,
    }


def add_to_cart(
    user: dict[str, object],
    dish_id: str,
    quantity: int = 1,
    replace_dish_id: str | None = None,
    replace_cart: bool = False,
    db_path: str | None = None,
) -> dict[str, object]:
    """Validate guardrails and update a dish quantity in the user's cart."""
    did: str = dish_id.strip().upper()
    user_id: str = str(user["id"])
    with db_session(db_path) as conn:
        if quantity == 0:
            conn.execute("DELETE FROM carts WHERE user_id = ? AND dish_id = ?", (user_id, did))
            return _build_cart_payload(conn, user)

        dish: sqlite3.Row | None = conn.execute(
            """
            SELECT d.*, r.is_open, r.name AS restaurant_name
            FROM dishes d
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE d.id = ?
            """,
            (did,),
        ).fetchone()
        if dish is None:
            raise CommerceError(f"Dish '{did}' not found.")

        allergens: list[str] = json.loads(str(dish["allergens_json"]))
        blocked: list[str] = find_blocked_reasons(
            str(user["diet"]),
            user["allergens"],
            str(dish["veg_type"]),
            bool(dish["jain_friendly"]),
            allergens,
            bool(dish["is_open"]),
        )
        if blocked:
            raise CommerceError(f"Cannot add {did} ({dish['name']}): {' '.join(blocked)}")

        existing_rest: sqlite3.Row | None = conn.execute(
            """
            SELECT d.restaurant_id FROM carts c
            JOIN dishes d ON d.id = c.dish_id
            WHERE c.user_id = ? LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if existing_rest is not None and str(existing_rest["restaurant_id"]) != str(dish["restaurant_id"]):
            if not replace_cart:
                raise CommerceError(
                    f"Cart already contains items from {existing_rest['restaurant_id']}. Set replace_cart=true to switch restaurants."
                )
            conn.execute("DELETE FROM carts WHERE user_id = ?", (user_id,))
        elif replace_dish_id:
            conn.execute(
                "DELETE FROM carts WHERE user_id = ? AND dish_id = ?",
                (user_id, replace_dish_id.strip().upper()),
            )

        conn.execute(
            """
            INSERT INTO carts (user_id, dish_id, quantity) VALUES (?, ?, ?)
            ON CONFLICT (user_id, dish_id) DO UPDATE SET quantity = excluded.quantity
            """,
            (user_id, did, int(quantity)),
        )
        return _build_cart_payload(conn, user)


def remove_from_cart(user: dict[str, object], dish_id: str, db_path: str | None = None) -> dict[str, object]:
    """Remove a single dish from the user's cart."""
    with db_session(db_path) as conn:
        conn.execute(
            "DELETE FROM carts WHERE user_id = ? AND dish_id = ?",
            (str(user["id"]), dish_id.strip().upper()),
        )
        return _build_cart_payload(conn, user)


def clear_cart(user: dict[str, object], db_path: str | None = None) -> dict[str, object]:
    """Remove all dishes from the user's cart."""
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM carts WHERE user_id = ?", (str(user["id"]),))
        return _build_cart_payload(conn, user)


def view_cart(user: dict[str, object], db_path: str | None = None) -> dict[str, object]:
    """Return the authenticated user's current cart."""
    with db_session(db_path) as conn:
        return _build_cart_payload(conn, user)


def preview_order(
    user: dict[str, object],
    created_turn_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, object]:
    """Re-validate the cart against all guardrails and issue an expiring confirmation ID."""
    user_id: str = str(user["id"])
    with db_session(db_path) as conn:
        cart: dict[str, object] = _build_cart_payload(conn, user)
        items: list[dict[str, object]] = cart["items"]
        if not items:
            raise CommerceError("Cart is empty. Add a dish before previewing an order.")

        dish_ids: list[str] = [str(item["dish_id"]) for item in items]
        placeholders: str = ",".join("?" for _ in dish_ids)
        rows: list[sqlite3.Row] = conn.execute(
            f"""
            SELECT d.id, d.name, d.veg_type, d.jain_friendly, d.allergens_json, r.is_open
            FROM dishes d
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE d.id IN ({placeholders})
            """,
            dish_ids,
        ).fetchall()
        for row in rows:
            blocked: list[str] = find_blocked_reasons(
                str(user["diet"]),
                user["allergens"],
                str(row["veg_type"]),
                bool(row["jain_friendly"]),
                json.loads(str(row["allergens_json"])),
                bool(row["is_open"]),
            )
            if blocked:
                raise CommerceError(f"Cart item {row['id']} ({row['name']}) blocked: {' '.join(blocked)}")

        now: float = time.time()
        expires_at: float = now + settings.confirm_ttl_seconds
        confirmation_id: str = f"CFM-{secrets.token_urlsafe(12)}"
        total: int = int(cart["total"])
        requires_high_value: bool = total > settings.high_value_threshold
        cart_hash: str = compute_cart_hash(items)

        conn.execute(
            """
            INSERT INTO order_confirmations
            (id, user_id, restaurant_id, items_json, cart_hash, total, requires_high_value_confirm,
             confirm_stage, created_turn_id, last_confirmed_turn_id, expires_at, used, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, ?, 0, ?)
            """,
            (
                confirmation_id,
                user_id,
                str(cart["restaurant_id"]),
                json.dumps(items),
                cart_hash,
                total,
                1 if requires_high_value else 0,
                created_turn_id,
                expires_at,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    warnings: list[str] = []
    if not cart["within_budget"]:
        warnings.append(f"Order total ({total} INR) exceeds your default budget ({cart['user_budget']} INR).")
    if requires_high_value:
        warnings.append(
            f"Order total ({total} INR) exceeds {settings.high_value_threshold} INR and requires a second explicit confirmation."
        )

    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at,
        "restaurant_id": str(cart["restaurant_id"]),
        "restaurant_name": str(cart["restaurant_name"]),
        "items": items,
        "subtotal": int(cart["subtotal"]),
        "total": total,
        "delivery_address": str(user["address"]),
        "eta_minutes": int(cart["eta_minutes"] or 20),
        "user_budget": int(cart["user_budget"]),
        "within_budget": bool(cart["within_budget"]),
        "requires_high_value_confirm": requires_high_value,
        "warning": " ".join(warnings) if warnings else None,
    }


def place_order(
    user: dict[str, object],
    confirmation_id: str,
    confirm_high_value: bool = False,
    db_path: str | None = None,
) -> dict[str, object]:
    """Atomically verify confirmation ID and guardrails, then place the order."""
    user_id: str = str(user["id"])
    now: float = time.time()
    conn: sqlite3.Connection = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conf: sqlite3.Row | None = conn.execute(
            "SELECT * FROM order_confirmations WHERE id = ?",
            (confirmation_id.strip(),),
        ).fetchone()
        if conf is None or str(conf["user_id"]) != user_id:
            raise CommerceError("Invalid confirmation_id for this user.")
        if int(conf["used"]) == 1:
            raise CommerceError("confirmation_id has already been used.")
        if float(conf["expires_at"]) <= now:
            raise CommerceError("confirmation_id has expired. Call preview_order again.")

        cart: dict[str, object] = _build_cart_payload(conn, user)
        items: list[dict[str, object]] = cart["items"]
        if not items:
            raise CommerceError("Cart is empty.")
        if compute_cart_hash(items) != str(conf["cart_hash"]):
            raise CommerceError("Cart changed after preview_order. Call preview_order again.")

        dish_ids: list[str] = [str(item["dish_id"]) for item in items]
        placeholders: str = ",".join("?" for _ in dish_ids)
        rows: list[sqlite3.Row] = conn.execute(
            f"""
            SELECT d.id, d.name, d.veg_type, d.jain_friendly, d.allergens_json, r.is_open
            FROM dishes d
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE d.id IN ({placeholders})
            """,
            dish_ids,
        ).fetchall()
        for row in rows:
            blocked: list[str] = find_blocked_reasons(
                str(user["diet"]),
                user["allergens"],
                str(row["veg_type"]),
                bool(row["jain_friendly"]),
                json.loads(str(row["allergens_json"])),
                bool(row["is_open"]),
            )
            if blocked:
                raise CommerceError(f"Order blocked on {row['id']}: {' '.join(blocked)}")

        total: int = int(cart["total"])
        if total > settings.high_value_threshold and not confirm_high_value:
            raise CommerceError(
                f"Order total {total} INR exceeds {settings.high_value_threshold} INR. "
                "Ask the user to confirm again and pass confirm_high_value=true."
            )

        order_id: str = f"ORD-{uuid.uuid4().hex[:10].upper()}"
        delivery_address: str = str(user["address"])
        eta_minutes: int = int(cart["eta_minutes"] or 20)
        conn.execute("UPDATE order_confirmations SET used = 1 WHERE id = ?", (confirmation_id.strip(),))
        conn.execute(
            """
            INSERT INTO orders
            (id, user_id, restaurant_id, restaurant_name, items_json, total, delivery_address,
             eta_minutes, status, confirmation_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PLACED', ?, ?, ?)
            """,
            (
                order_id,
                user_id,
                str(cart["restaurant_id"]),
                str(cart["restaurant_name"]),
                json.dumps(items),
                total,
                delivery_address,
                eta_minutes,
                confirmation_id.strip(),
                now,
                now,
            ),
        )
        conn.execute("DELETE FROM carts WHERE user_id = ?", (user_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "order_id": order_id,
        "restaurant_id": str(cart["restaurant_id"]),
        "restaurant_name": str(cart["restaurant_name"]),
        "items": items,
        "total": total,
        "delivery_address": delivery_address,
        "eta_minutes": eta_minutes,
        "status": "PLACED",
        "created_at": now,
        "updated_at": now,
    }


async def simulate_order_lifecycle(order_id: str, db_path: str | None = None) -> None:
    """Advance an order asynchronously through the delivery lifecycle until delivered or cancelled."""
    step_seconds: int = max(1, settings.order_step_seconds)
    for next_status in ORDER_LIFECYCLE[1:]:
        await asyncio.sleep(step_seconds)
        with db_session(db_path) as conn:
            row: sqlite3.Row | None = conn.execute(
                "SELECT status FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
            if row is None or str(row["status"]) in ("CANCELLED", "DELIVERED"):
                return
            conn.execute(
                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                (next_status, time.time(), order_id),
            )


def track_order(user: dict[str, object], order_id: str, db_path: str | None = None) -> dict[str, object]:
    """Return current status of an order belonging to the authenticated user."""
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM orders WHERE id = ? AND user_id = ?",
            (order_id.strip().upper(), str(user["id"])),
        ).fetchone()
        if row is None:
            raise CommerceError(f"Order '{order_id}' not found.")
        return _row_to_order(conn, row)


def list_orders(user: dict[str, object], db_path: str | None = None) -> list[dict[str, object]]:
    """Return all orders belonging to the authenticated user ordered newest first."""
    with db_session(db_path) as conn:
        rows: list[sqlite3.Row] = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC",
            (str(user["id"]),),
        ).fetchall()
        return [_row_to_order(conn, row) for row in rows]


def cancel_order(user: dict[str, object], order_id: str, db_path: str | None = None) -> dict[str, object]:
    """Cancel a user's order if it has not yet gone out for delivery."""
    oid: str = order_id.strip().upper()
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM orders WHERE id = ? AND user_id = ?",
            (oid, str(user["id"])),
        ).fetchone()
        if row is None:
            raise CommerceError(f"Order '{oid}' not found.")
        current: dict[str, object] = _row_to_order(conn, row)
        status: str = str(current["status"])
        if status not in CANCELLABLE_STATUSES:
            raise CommerceError(f"Order '{oid}' cannot be cancelled while status is {status}.")
        now: float = time.time()
        conn.execute(
            "UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE id = ?",
            (now, oid),
        )
        current["status"] = "CANCELLED"
        current["updated_at"] = now
        return current
