"""Domain models and status enumerations."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Serviceability(str, Enum):
    SERVICEABLE = "Serviceable"
    UNSERVICEABLE = "Unserviceable"
    INVALID_PIN = "Invalid PIN Code"
    VERIFICATION_FAILED = "Location Verification Failed"
    TEMP_ERROR = "Temporary Platform Error"

    @property
    def is_definitive(self) -> bool:
        """Only these outcomes may be turned into business classifications."""
        return self in (Serviceability.SERVICEABLE, Serviceability.UNSERVICEABLE, Serviceability.INVALID_PIN)


class Availability(str, Enum):
    """The four primary business classifications."""
    IN_STOCK = "In Stock"
    OUT_OF_STOCK = "Out of Stock"
    PRODUCT_UNAVAILABLE = "Product Unavailable"
    UNSERVICEABLE = "Unserviceable"


class TechState(str, Enum):
    """Technical states that live in execution logs, never in business sheets."""
    INVALID_PIN = "Invalid PIN"
    EXTRACTION_FAILED = "Extraction Failed"
    VERIFICATION_PENDING = "Verification Pending"
    TEMP_ERROR = "Temporary Platform Error"
    ACCESS_RESTRICTED = "Access Restricted"


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class MatchDecision(str, Enum):
    AUTO = "auto"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass
class LocationInfo:
    pin: str
    city: str = ""
    district: str = ""
    state: str = ""
    area: str = ""
    localities: list[str] = field(default_factory=list)
    postal_valid: Optional[bool] = None  # None = unknown (lookup not possible)
    source: str = ""


@dataclass
class RawProduct:
    """Product as captured from Blinkit, before validation/matching."""
    name: str
    selling_price: Optional[float] = None
    mrp: Optional[float] = None
    quantity: str = ""
    in_stock: Optional[bool] = None
    brand: str = ""
    category: str = ""
    product_id: str = ""
    url: str = ""
    image_url: str = ""
    delivery_eta: str = ""
    sponsored: bool = False
    source: str = ""  # "api" or "dom"


@dataclass
class ProductRecord:
    session_id: int
    task_id: int
    pin: str
    keyword: str
    name: str
    quantity: str
    mrp: Optional[float]
    selling_price: Optional[float]
    discount_pct: Optional[float]
    in_stock: bool
    delivery_eta: str
    brand: str = ""
    category: str = ""
    product_id: str = ""
    url: str = ""
    image_url: str = ""
    sponsored: bool = False
    relevance: float = 0.0
    is_match: bool = False
    city: str = ""
    area: str = ""
    observed_at: str = ""
    product_key: str = ""


@dataclass
class TaskOutcome:
    """Result of one (PIN, keyword) task."""
    pin: str
    keyword: str
    serviceability: Serviceability
    products: list[RawProduct] = field(default_factory=list)
    delivery_eta: str = ""
    error: str = ""
    tech_state: Optional[TechState] = None
