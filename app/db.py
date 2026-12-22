from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Iterator

from app.config import settings

SCHEMA_SQL: str = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    lat REAL,
    lng REAL,
    diet TEXT NOT NULL CHECK (diet IN ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens_json TEXT NOT NULL,
    budget INTEGER NOT NULL DEFAULT 500 CHECK (budget >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    description TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    rating REAL NOT NULL,
    open_hours TEXT NOT NULL,
    is_open INTEGER NOT NULL,
    price_band INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    veg_type TEXT NOT NULL CHECK (veg_type IN ('veg', 'egg', 'nonveg')),
    jain_friendly INTEGER NOT NULL,
    spice_level INTEGER NOT NULL,
    allergens_json TEXT NOT NULL,
    price INTEGER NOT NULL,
    prep_minutes INTEGER NOT NULL,
    rating REAL NOT NULL,
    FOREIGN KEY (restaurant_id) REFERENCES restaurants (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS carts (
    user_id TEXT NOT NULL,
    dish_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (user_id, dish_id),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (dish_id) REFERENCES dishes (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS order_confirmations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    items_json TEXT NOT NULL,
    cart_hash TEXT NOT NULL,
    total INTEGER NOT NULL,
    requires_high_value_confirm INTEGER NOT NULL,
    confirm_stage INTEGER NOT NULL DEFAULT 0,
    created_turn_id TEXT,
    last_confirmed_turn_id TEXT,
    expires_at REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    restaurant_id TEXT NOT NULL,
    restaurant_name TEXT NOT NULL,
    items_json TEXT NOT NULL,
    total INTEGER NOT NULL,
    delivery_address TEXT NOT NULL,
    eta_minutes INTEGER NOT NULL,
    status TEXT NOT NULL,
    confirmation_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_calls_json TEXT,
    created_at REAL NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_restaurants_city_open ON restaurants (city, is_open, cuisine);
CREATE INDEX IF NOT EXISTS idx_dishes_rest_filters ON dishes (restaurant_id, veg_type, jain_friendly, price, spice_level);
CREATE INDEX IF NOT EXISTS idx_carts_user ON carts (user_id);
CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_confirmations_user ON order_confirmations (user_id);
CREATE INDEX IF NOT EXISTS idx_chat_user_session ON chat_messages (user_id, session_id, id);
"""


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and foreign keys."""
    target: str = db_path or settings.db_path
    conn: sqlite3.Connection = sqlite3.connect(target, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db_session(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a managed SQLite connection that commits on success and closes cleanly."""
    conn: sqlite3.Connection = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | None = None, data_dir: str | None = None) -> None:
    """Create schema tables and idempotently seed restaurants and dishes from JSON."""
    data_root: Path = Path(data_dir or settings.data_dir)
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        rest_count: int = int(conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0])
        if rest_count == 0:
            restaurants: list[dict[str, object]] = json.loads(
                (data_root / "restaurants.json").read_text(encoding="utf-8")
            )
            conn.executemany(
                """
                INSERT INTO restaurants
                (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["id"],
                        r["name"],
                        r["city"],
                        r["cuisine"],
                        r["description"],
                        float(r["lat"]),
                        float(r["lng"]),
                        float(r["rating"]),
                        r["open_hours"],
                        1 if r["is_open"] else 0,
                        int(r["price_band"]),
                    )
                    for r in restaurants
                ],
            )
        dish_count: int = int(conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0])
        if dish_count == 0:
            dishes: list[dict[str, object]] = json.loads(
                (data_root / "dishes.json").read_text(encoding="utf-8")
            )
            conn.executemany(
                """
                INSERT INTO dishes
                (id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens_json, price, prep_minutes, rating)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        d["id"],
                        d["restaurant_id"],
                        d["name"],
                        d["veg_type"],
                        1 if d["jain_friendly"] else 0,
                        int(d["spice_level"]),
                        json.dumps(d["allergens"]),
                        int(d["price"]),
                        int(d["prep_minutes"]),
                        float(d["rating"]),
                    )
                    for d in dishes
                ],
            )
        demo_exists: sqlite3.Row | None = conn.execute(
            "SELECT id FROM users WHERE email = ?", ("demo@twiggy.local",)
        ).fetchone()
        if demo_exists is None:
            salt: bytes = secrets.token_bytes(16)
            digest: bytes = hashlib.scrypt(b"DemoPass123!", salt=salt, n=16384, r=8, p=1)
            conn.execute(
                """
                INSERT INTO users
                (id, email, password_hash, name, address, city, lat, lng, diet, allergens_json, budget, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "U-DEMO00000001",
                    "demo@twiggy.local",
                    f"{salt.hex()}:{digest.hex()}",
                    "Demo User",
                    "Indiranagar, Bengaluru",
                    "Bengaluru",
                    12.9680,
                    77.5871,
                    "veg",
                    json.dumps(["peanut"]),
                    500,
                    "2026-12-21T00:00:00+00:00",
                ),
            )
