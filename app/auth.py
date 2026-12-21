from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid

from app.db import db_session
from app.guardrails import get_city_coords, normalize_allergens, normalize_city, normalize_diet


def hash_password(password: str) -> str:
    """Hash a plaintext password using scrypt with a random 16-byte salt."""
    salt: bytes = secrets.token_bytes(16)
    digest: bytes = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored scrypt hash."""
    parts: list[str] = stored_hash.split(":")
    if len(parts) != 2:
        return False
    salt: bytes = bytes.fromhex(parts[0])
    expected: bytes = bytes.fromhex(parts[1])
    actual: bytes = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return hmac.compare_digest(actual, expected)


def hash_token(raw_token: str) -> str:
    """Return SHA-256 hex digest for opaque bearer token storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def row_to_user_dict(row: sqlite3.Row) -> dict[str, object]:
    """Convert a SQLite users row into a safe public profile dict."""
    return {
        "id": str(row["id"]),
        "email": str(row["email"]),
        "name": str(row["name"]),
        "address": str(row["address"]),
        "city": str(row["city"]),
        "lat": float(row["lat"]) if row["lat"] is not None else None,
        "lng": float(row["lng"]) if row["lng"] is not None else None,
        "diet": str(row["diet"]),
        "allergens": json.loads(str(row["allergens_json"])),
        "budget": int(row["budget"]),
    }


def issue_token(conn: sqlite3.Connection, user_id: str) -> str:
    """Create and persist a fresh opaque bearer token for a user."""
    raw_token: str = secrets.token_urlsafe(32)
    now_iso: str = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO tokens (token_hash, user_id, created_at) VALUES (?, ?, ?)",
        (hash_token(raw_token), user_id, now_iso),
    )
    return raw_token


def create_user_with_token(
    email: str,
    password: str,
    name: str,
    address: str,
    city: str,
    diet: str,
    allergens: list[str],
    budget: int,
    lat: float | None = None,
    lng: float | None = None,
    db_path: str | None = None,
) -> tuple[str, dict[str, object]]:
    """Persist a new user and return an opaque bearer token with their profile."""
    canonical_city: str = normalize_city(city)
    user_lat, user_lng = get_city_coords(canonical_city, lat, lng)
    user_id: str = f"U-{uuid.uuid4().hex[:12]}"
    norm_allergens: list[str] = normalize_allergens(allergens)
    now_iso: str = datetime.now(timezone.utc).isoformat()
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO users
            (id, email, password_hash, name, address, city, lat, lng, diet, allergens_json, budget, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                email.strip().lower(),
                hash_password(password),
                name.strip(),
                address.strip(),
                canonical_city,
                user_lat,
                user_lng,
                normalize_diet(diet),
                json.dumps(norm_allergens),
                int(budget),
                now_iso,
            ),
        )
        token: str = issue_token(conn, user_id)
        row: sqlite3.Row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return token, row_to_user_dict(row)


def authenticate_user(
    email: str, password: str, db_path: str | None = None
) -> tuple[str, dict[str, object]] | None:
    """Validate credentials and issue a bearer token, or return None on mismatch."""
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()
        if row is None or not verify_password(password, str(row["password_hash"])):
            return None
        token: str = issue_token(conn, str(row["id"]))
        return token, row_to_user_dict(row)


def get_user_by_token(raw_token: str, db_path: str | None = None) -> dict[str, object] | None:
    """Resolve a bearer token to its owning user profile dict."""
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = conn.execute(
            """
            SELECT u.* FROM users u
            JOIN tokens t ON t.user_id = u.id
            WHERE t.token_hash = ?
            """,
            (hash_token(raw_token),),
        ).fetchone()
        if row is None:
            return None
        return row_to_user_dict(row)


def revoke_token(raw_token: str, db_path: str | None = None) -> None:
    """Delete a bearer token hash so it can no longer authenticate requests."""
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM tokens WHERE token_hash = ?", (hash_token(raw_token),))


def update_user_profile(
    user_id: str,
    updates: dict[str, object],
    db_path: str | None = None,
) -> dict[str, object]:
    """Update allowed fields on a user's profile and return the updated record."""
    with db_session(db_path) as conn:
        row: sqlite3.Row | None = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("User not found.")
        city: str = normalize_city(str(updates["city"])) if updates.get("city") is not None else str(row["city"])
        lat_val: float | None = (
            updates.get("lat")
            if updates.get("lat") is not None
            else (float(row["lat"]) if row["lat"] is not None else None)
        )
        lng_val: float | None = (
            updates.get("lng")
            if updates.get("lng") is not None
            else (float(row["lng"]) if row["lng"] is not None else None)
        )
        if updates.get("city") is not None and updates.get("lat") is None and updates.get("lng") is None:
            lat_val, lng_val = get_city_coords(city, None, None)
        allergens_json: str = (
            json.dumps(normalize_allergens(updates["allergens"]))
            if updates.get("allergens") is not None
            else str(row["allergens_json"])
        )
        conn.execute(
            """
            UPDATE users
            SET name = ?, address = ?, city = ?, lat = ?, lng = ?, diet = ?, allergens_json = ?, budget = ?
            WHERE id = ?
            """,
            (
                str(updates["name"]).strip() if updates.get("name") is not None else str(row["name"]),
                str(updates["address"]).strip() if updates.get("address") is not None else str(row["address"]),
                city,
                lat_val,
                lng_val,
                normalize_diet(str(updates["diet"])) if updates.get("diet") is not None else str(row["diet"]),
                allergens_json,
                int(updates["budget"]) if updates.get("budget") is not None else int(row["budget"]),
                user_id,
            ),
        )
        updated: sqlite3.Row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return row_to_user_dict(updated)

