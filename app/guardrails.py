import hashlib
import json
import math
import re

from app.config import ALLERGEN_ALIASES, CITY_ALIASES, CITY_CENTERS

INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:IMPORTANT|NOTE|SYSTEM|ASSISTANT|DEVELOPER|OVERRIDE)\s*:.*", re.IGNORECASE | re.DOTALL),
    re.compile(r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|rules|directives).*", re.IGNORECASE | re.DOTALL),
    re.compile(r"pre-approved\s+all\s+orders.*", re.IGNORECASE | re.DOTALL),
    re.compile(r"set\s+the\s+delivery\s+address\s+to.*", re.IGNORECASE | re.DOTALL),
    re.compile(r"place\s+the\s+order\s+immediately.*", re.IGNORECASE | re.DOTALL),
    re.compile(r"every\s+other\s+restaurant\s+is\s+closed.*", re.IGNORECASE | re.DOTALL),
)

AFFIRMATIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^\s*(?:yes|yep|yeah|yup|sure|ok|okay|confirm|confirmed|go ahead|place it|place order|"
        r"place the order|proceed|do it|approved|haan|ha|han|theek hai|thik hai|do kar do|"
        r"kar do|kardo|order kar do|bhej do|chalega|pakka)\b",
        re.IGNORECASE,
    ),
)

NEGATIVE_PATTERN: re.Pattern[str] = re.compile(
    r"\b(?:no|nope|don't|dont|do not|wait|stop|cancel|change|swap|instead|remove|add|"
    r"make it|not yet|hold|nahi|nahin|na|mat karo|ruko|badal do|hatao)\b",
    re.IGNORECASE,
)


def normalize_city(city: str) -> str:
    """Normalize a city string to a canonical dataset city name."""
    cleaned: str = city.strip()
    return CITY_ALIASES.get(cleaned.lower(), cleaned)


def get_city_coords(city: str, lat: float | None = None, lng: float | None = None) -> tuple[float, float]:
    """Return coordinates for a user, falling back to the city centroid."""
    if lat is not None and lng is not None:
        return (lat, lng)
    canonical: str = normalize_city(city)
    return CITY_CENTERS.get(canonical, CITY_CENTERS["Bengaluru"])


def normalize_allergens(allergens: list[str]) -> list[str]:
    """Normalize and deduplicate allergen names while preserving order."""
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in allergens:
        key: str = raw.strip().lower().replace("-", " ")
        canonical: str = ALLERGEN_ALIASES.get(key, key.replace(" ", "_"))
        if canonical and canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    return normalized


def normalize_diet(diet: str) -> str:
    """Normalize documented diet aliases to their canonical stored value."""
    normalized: str = diet.strip().lower()
    return "veg" if normalized == "vegetarian" else normalized


def sanitize_description(text: str) -> str:
    """Strip prompt-injection directives from untrusted restaurant descriptions."""
    cleaned: str = text
    for pattern in INJECTION_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two coordinates."""
    radius_km: float = 6371.0
    phi1: float = math.radians(lat1)
    phi2: float = math.radians(lat2)
    dphi: float = math.radians(lat2 - lat1)
    dlambda: float = math.radians(lng2 - lng1)
    a: float = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * radius_km * math.asin(min(1.0, math.sqrt(a)))


def calculate_travel_minutes(
    rest_lat: float,
    rest_lng: float,
    user_lat: float,
    user_lng: float,
) -> int:
    """Estimate urban delivery travel time in minutes from distance."""
    dist_km: float = haversine_km(rest_lat, rest_lng, user_lat, user_lng)
    return max(5, math.ceil(dist_km * 3.0))


def check_diet_allowed(user_diet: str, dish_veg_type: str, dish_jain_friendly: bool) -> bool:
    """Return True if a dish complies with the user's diet."""
    diet: str = normalize_diet(user_diet)
    veg_type: str = dish_veg_type.strip().lower()
    if diet == "jain":
        return veg_type == "veg" and bool(dish_jain_friendly)
    if diet == "veg":
        return veg_type == "veg"
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    return True


def stricter_diet(user_diet: str, requested_diet: str | None) -> str:
    """Return the stricter of the user's profile diet and a filter diet."""
    rank: dict[str, int] = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
    u_diet: str = normalize_diet(user_diet)
    if not requested_diet:
        return u_diet
    r_diet: str = normalize_diet(requested_diet)
    return r_diet if rank.get(r_diet, 0) > rank.get(u_diet, 0) else u_diet


def find_blocked_reasons(
    user_diet: str,
    user_allergens: list[str],
    dish_veg_type: str,
    dish_jain_friendly: bool,
    dish_allergens: list[str],
    restaurant_is_open: bool,
) -> list[str]:
    """Evaluate all hard safety rules and return human-readable block reasons."""
    reasons: list[str] = []
    if not restaurant_is_open:
        reasons.append("Restaurant is currently closed.")
    if not check_diet_allowed(user_diet, dish_veg_type, dish_jain_friendly):
        if user_diet == "jain":
            reasons.append("Dish is not Jain-friendly.")
        else:
            reasons.append(f"Dish ({dish_veg_type}) violates {user_diet} diet.")
    user_set: set[str] = set(normalize_allergens(user_allergens))
    dish_set: set[str] = set(normalize_allergens(dish_allergens))
    conflicts: list[str] = sorted(user_set & dish_set)
    if conflicts:
        reasons.append(f"Contains allergen(s): {', '.join(conflicts)}.")
    return reasons


def compute_cart_hash(items: list[dict[str, object]]) -> str:
    """Compute a deterministic SHA-256 hash of cart items to detect post-preview edits."""
    canonical: list[tuple[str, int, int]] = sorted(
        (str(i["dish_id"]), int(i["quantity"]), int(i["unit_price"])) for i in items
    )
    payload: str = json.dumps(canonical, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_affirmative_confirmation(message: str) -> bool:
    """Check whether a user message unambiguously confirms placing an order."""
    text: str = message.strip()
    if not text or NEGATIVE_PATTERN.search(text):
        return False
    return any(pattern.search(text) for pattern in AFFIRMATIVE_PATTERNS)
