"""Four-state availability classification for each (PIN, keyword) combination."""
from __future__ import annotations

from typing import Iterable, Optional

from .models import Availability, Serviceability, TechState


def classify(serviceability: Serviceability, matched_in_stock: Iterable[bool]) -> tuple[Optional[Availability], Optional[TechState]]:
    """Return (business classification, technical state).

    Exactly one of the two is non-None:
      * technical failures (invalid PIN, verification failed, temp errors) never become a
        business classification - especially never "Unserviceable".
      * Unserviceable only when Blinkit itself said it does not deliver there.
      * In Stock if at least one relevant product is orderable,
        Out of Stock if relevant products are listed but none is orderable,
        Product Unavailable if the PIN is serviceable but nothing relevant was listed.
    """
    if serviceability == Serviceability.INVALID_PIN:
        return None, TechState.INVALID_PIN
    if serviceability == Serviceability.VERIFICATION_FAILED:
        return None, TechState.VERIFICATION_PENDING
    if serviceability == Serviceability.TEMP_ERROR:
        return None, TechState.TEMP_ERROR
    if serviceability == Serviceability.UNSERVICEABLE:
        return Availability.UNSERVICEABLE, None
    flags = list(matched_in_stock)
    if not flags:
        return Availability.PRODUCT_UNAVAILABLE, None
    if any(flags):
        return Availability.IN_STOCK, None
    return Availability.OUT_OF_STOCK, None
