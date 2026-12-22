from dataclasses import dataclass
import os
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    db_path: str = os.getenv("DATABASE_PATH", str(BASE_DIR / "twiggy.db"))
    data_dir: str = os.getenv("DATA_DIR", str(BASE_DIR / "data"))
    mcp_base_url: str = os.getenv("MCP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    llm_base_url: str = os.getenv(
        "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"
    ).rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
    llm_input_cost_per_1m: float = float(os.getenv("LLM_INPUT_COST_PER_1M", "0.0"))
    llm_output_cost_per_1m: float = float(os.getenv("LLM_OUTPUT_COST_PER_1M", "0.0"))
    confirm_ttl_seconds: int = int(os.getenv("CONFIRM_TTL_SECONDS", "300"))
    order_step_seconds: int = int(os.getenv("ORDER_STEP_SECONDS", "15"))
    high_value_threshold: int = 2000


settings: Settings = Settings()

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}

CITY_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "chennai": "Chennai",
    "madras": "Chennai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "pune": "Pune",
}

ALLERGEN_ALIASES: dict[str, str] = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "nuts": "tree_nut",
    "nut": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "egg": "egg",
    "eggs": "egg",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "shellfish": "shellfish",
    "shell fish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
}

ORDER_LIFECYCLE: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)

CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED", "PREPARING"})

VALID_DIETS: tuple[str, ...] = ("veg", "vegetarian", "jain", "eggetarian", "nonveg")
