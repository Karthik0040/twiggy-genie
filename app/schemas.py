from typing import Literal

from pydantic import BaseModel, Field

DietType = Literal["veg", "vegetarian", "jain", "eggetarian", "nonveg"]


class EvalTokenRequest(BaseModel):
    """Profile payload for automated eval token provisioning."""

    diet: DietType
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int = Field(default=500, ge=0)
    address: str | None = None
    lat: float | None = None
    lng: float | None = None


class TokenResponse(BaseModel):
    """Bearer token response."""

    token: str


class SignupRequest(BaseModel):
    """User registration payload."""

    email: str = Field(min_length=3)
    password: str = Field(min_length=6)
    name: str = Field(min_length=1)
    address: str = Field(min_length=2)
    city: str = Field(min_length=2)
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(default=500, ge=0)
    lat: float | None = None
    lng: float | None = None


class LoginRequest(BaseModel):
    """User login credentials."""

    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    """Updatable user profile attributes."""

    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: DietType | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, ge=0)
    lat: float | None = None
    lng: float | None = None


class UserProfile(BaseModel):
    """Public user profile returned to clients."""

    id: str
    email: str
    name: str
    address: str
    city: str
    lat: float | None = None
    lng: float | None = None
    diet: DietType
    allergens: list[str]
    budget: int


class AuthResponse(BaseModel):
    """Auth response with bearer token and profile."""

    token: str
    user: UserProfile


class SearchRestaurantsInput(BaseModel):
    """Input schema for searching restaurants."""

    city: str | None = Field(default=None, description="City name; defaults to the user's city. Pass 'all' to search all cities.")
    cuisine: str | None = Field(default=None, description="Cuisine filter such as South Indian, Chinese, Biryani, Desserts.")
    diet: DietType | None = Field(default=None, description="Optional stricter diet filter.")
    veg_only: bool | None = Field(default=None, description="When true, restricts dishes to veg.")
    max_price: int | None = Field(default=None, ge=0, description="Maximum dish price in rupees.")
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0, description="Minimum restaurant rating.")
    max_eta_minutes: int | None = Field(default=None, ge=1, description="Maximum delivery ETA in minutes.")
    min_spice: int | None = Field(default=None, ge=0, le=5, description="Minimum dish spice level (0 to 5).")
    query: str | None = Field(default=None, description="Keyword matched against restaurant name, cuisine, or dish name.")
    include_closed: bool = Field(default=False, description="Include closed restaurants in the results.")
    limit: int = Field(default=15, ge=1, le=50, description="Maximum restaurants to return.")


class RestaurantSummary(BaseModel):
    """Summary of a restaurant returned by search_restaurants."""

    id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    eta_minutes: int
    matching_dishes_count: int
    min_dish_price: int | None = None


class SearchRestaurantsOutput(BaseModel):
    """Output schema for search_restaurants."""

    restaurants: list[RestaurantSummary]
    total_matches: int
    note: str | None = None


class GetMenuInput(BaseModel):
    """Input schema for fetching a restaurant's menu."""

    restaurant_id: str = Field(description="Restaurant ID such as R001.")
    max_price: int | None = Field(default=None, ge=0, description="Optional max dish price in rupees.")
    min_spice: int | None = Field(default=None, ge=0, le=5, description="Optional minimum spice level (0 to 5).")


class DishItem(BaseModel):
    """Menu dish annotated with user safety flags and ETA."""

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    eta_minutes: int
    rating: float
    safe_for_user: bool
    blocked_reasons: list[str]


class GetMenuOutput(BaseModel):
    """Output schema for get_menu."""

    restaurant_id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    open_hours: str
    is_open: bool
    travel_minutes: int
    dishes: list[DishItem]


class AddToCartInput(BaseModel):
    """Input schema for adding, updating, removing, or swapping a dish in the cart."""

    dish_id: str = Field(description="Dish ID such as D0001.")
    quantity: int = Field(default=1, ge=0, le=50, description="Target quantity (0 removes the dish).")
    replace_dish_id: str | None = Field(default=None, description="Optional existing dish ID to remove after the new dish passes safety checks.")
    replace_cart: bool = Field(default=False, description="Clear cart first if adding from a different restaurant.")


class CartLine(BaseModel):
    """Single item in the user's cart."""

    dish_id: str
    name: str
    restaurant_id: str
    restaurant_name: str
    quantity: int
    unit_price: int
    line_total: int
    prep_minutes: int
    spice_level: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


class ViewCartInput(BaseModel):
    """Empty input schema for view_cart."""


class CartOutput(BaseModel):
    """Output schema for cart reads and updates."""

    items: list[CartLine]
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    subtotal: int
    total: int
    eta_minutes: int | None = None
    user_budget: int
    within_budget: bool
    requires_high_value_confirm: bool


class PreviewOrderInput(BaseModel):
    """Empty input schema for preview_order."""


class PreviewOrderOutput(BaseModel):
    """Output schema returned by preview_order with a server-issued confirmation ID."""

    confirmation_id: str
    expires_at: float
    restaurant_id: str
    restaurant_name: str
    items: list[CartLine]
    subtotal: int
    total: int
    delivery_address: str
    eta_minutes: int
    user_budget: int
    within_budget: bool
    requires_high_value_confirm: bool
    warning: str | None = None


class PlaceOrderInput(BaseModel):
    """Input schema for placing an order using a valid confirmation ID."""

    confirmation_id: str = Field(min_length=8, description="Unexpired confirmation_id returned by preview_order.")
    confirm_high_value: bool = Field(default=False, description="Must be true only after explicit second confirmation for orders above 2000 rupees.")


class OrderOutput(BaseModel):
    """Order status and details."""

    order_id: str
    restaurant_id: str
    restaurant_name: str
    items: list[CartLine]
    total: int
    delivery_address: str
    eta_minutes: int
    status: str
    created_at: float
    updated_at: float


class TrackOrderInput(BaseModel):
    """Input schema for tracking an order."""

    order_id: str = Field(description="Order ID returned by place_order.")


class CancelOrderInput(BaseModel):
    """Input schema for cancelling an order."""

    order_id: str = Field(description="Order ID to cancel.")


class ChatRequest(BaseModel):
    """Payload sent to the Genie streaming chat endpoint."""

    message: str = Field(min_length=1)
    session_id: str = Field(default="default", min_length=1)
