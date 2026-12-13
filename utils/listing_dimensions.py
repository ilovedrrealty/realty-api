"""Bounded exact-decimal public search inputs; no database or configuration."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
import re
from typing import Iterable


SQFT_TO_M2 = Decimal("0.09290304")
MAX_AREA = Decimal("2000000000")
DIMENSION_PARAMETERS = frozenset({"baths", "min_area", "max_area", "area_unit"})
INVALID_DIMENSIONS = "Check the bathrooms and living-area filters"
_DECIMAL = re.compile(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _number(value: str | None, maximum: Decimal) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError(INVALID_DIMENSIONS)
    value = value.strip()
    if not _DECIMAL.fullmatch(value):
        raise ValueError(INVALID_DIMENSIONS)
    try:
        number = Decimal(value)
        if (not number.is_finite() or number.as_tuple().exponent < -8
                or number < 0 or number > maximum):
            raise ValueError(INVALID_DIMENSIONS)
    except (InvalidOperation, ValueError):
        raise ValueError(INVALID_DIMENSIONS) from None
    return Decimal(0) if number.is_zero() else number


@dataclass(frozen=True)
class ListingDimensions:
    baths: Decimal | None = None
    min_area: Decimal | None = None
    max_area: Decimal | None = None
    area_unit: str = "m2"

    def square_feet(self, value: Decimal | None) -> Decimal | None:
        if value is None or self.area_unit == "sqft":
            return value
        # Inputs have at most 8 decimal places and bounded magnitude; 50 digits
        # retain inclusive integer-square-foot boundaries without float drift.
        with localcontext() as context:
            context.prec = 50
            return value / SQFT_TO_M2


def parse_listing_dimensions(pairs: Iterable[tuple[str, str]]) -> ListingDimensions:
    values = {}
    for name, value in pairs:
        if name in DIMENSION_PARAMETERS:
            if name in values:
                raise ValueError(INVALID_DIMENSIONS)
            values[name] = value
    unit = values.get("area_unit", "m2")
    if unit not in {"m2", "sqft"}:
        raise ValueError(INVALID_DIMENSIONS)
    baths = _number(values.get("baths"), Decimal("99.5"))
    minimum = _number(values.get("min_area"), MAX_AREA)
    maximum = _number(values.get("max_area"), MAX_AREA)
    if ((baths is not None and baths % Decimal("0.5") != 0)
            or (minimum is not None and maximum is not None and minimum > maximum)):
        raise ValueError(INVALID_DIMENSIONS)
    return ListingDimensions(baths=baths, min_area=minimum, max_area=maximum, area_unit=unit)
