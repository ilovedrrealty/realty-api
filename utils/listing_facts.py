"""Declared public listing facts; false/default never means a verified negative."""
from dataclasses import dataclass
import re
from typing import Iterable, Literal

from sqlalchemy import func


INVALID_FACTS = "Check the listed property-fact filters"
FACT_PARAMETERS = ("seller_financing", "gated_community", "tax_exempt", "construction_status")
CONSTRUCTION_STATUSES = ("pre_construction", "under_construction", "completed")
ListedFact = Literal["", "listed"]
ConstructionFact = Literal["", "pre_construction", "under_construction", "completed"]
# ECMAScript trim/\s plus ASCII case folding for canonical English stages.
JS_WHITESPACE = "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_SEPARATORS = re.compile("[" + re.escape(JS_WHITESPACE) + "-]+")
_ASCII_CASE = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def normalized_construction(value: str | None) -> str:
    return _SEPARATORS.sub("_", (value or "").strip(JS_WHITESPACE).translate(_ASCII_CASE))


def construction_column(column):
    # Explicit whitespace prevents PostgreSQL locale/POSIX and JS \s drift.
    trimmed = func.btrim(func.coalesce(column, ""), JS_WHITESPACE).collate("C")
    folded = func.translate(trimmed, "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    return func.regexp_replace(folded, "[" + JS_WHITESPACE + "-]+", "_", "g")


@dataclass(frozen=True)
class ListingFacts:
    seller_financing: ListedFact = ""
    gated_community: ListedFact = ""
    tax_exempt: ListedFact = ""
    construction_status: ConstructionFact = ""


def parse_listing_facts(pairs: Iterable[tuple[str, str]]) -> ListingFacts:
    values = {}
    for name, value in pairs:
        if any(name.startswith(parameter + "[") for parameter in FACT_PARAMETERS):
            raise ValueError(INVALID_FACTS)
        if name not in FACT_PARAMETERS:
            continue
        if name in values or not isinstance(value, str):
            raise ValueError(INVALID_FACTS)
        if name == "construction_status":
            if value != "" and (value not in CONSTRUCTION_STATUSES or normalized_construction(value) != value):
                raise ValueError(INVALID_FACTS)
        elif value not in ("", "listed"):
            raise ValueError(INVALID_FACTS)
        values[name] = value
    return ListingFacts(**values)
