"""Finite first-stage business actions; no model-generated execute authority."""
from typing import Literal
from uuid import UUID
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Action = Literal["listing.create_draft", "listing.edit", "listing.archive"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DraftFields(Strict):
    title: str = Field(min_length=1, max_length=300)
    type: Literal["villa", "apartment", "condo", "land", "commercial"]
    transaction: Literal["sale", "rent", "both"]
    price: str = Field(pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?$")
    location: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=6000)
    description_es: str | None = Field(default=None, max_length=6000)
    bedrooms: int | None = Field(default=None, ge=0, le=100)
    bathrooms: float | None = Field(default=None, ge=0, le=99, multiple_of=0.5)
    area_sqft: int | None = Field(default=None, ge=0, le=2_000_000_000)
    lot_size_sqft: int | None = Field(default=None, ge=0, le=2_000_000_000)
    currency: Literal["USD", "DOP", "EUR", "CAD"] = "USD"

    @field_validator("price")
    @classmethod
    def money(cls, value):
        return format(Decimal(value).quantize(Decimal("0.01")), "f")

    @field_validator("title", "location", "description", "description_es")
    @classmethod
    def plain(cls, value):
        if value is None:
            return None
        if not value.strip() or any(ord(c) < 32 and c not in "\n\t" for c in value):
            raise ValueError("Use bounded plain text")
        return value.strip()


class PatchFields(DraftFields):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    type: Literal["villa", "apartment", "condo", "land", "commercial"] | None = None
    transaction: Literal["sale", "rent", "both"] | None = None
    price: str | None = Field(default=None, pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?$")
    location: str | None = Field(default=None, min_length=1, max_length=200)
    currency: Literal["USD", "DOP", "EUR", "CAD"] | None = None

    @field_validator("price", mode="before")
    @classmethod
    def no_null_money(cls, value):
        if value is None:
            raise ValueError("Omit unchanged price")
        return value


class PreviewInput(Strict):
    request_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    action: Action
    target_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    payload: dict = Field(default_factory=dict, max_length=12)

    @model_validator(mode="after")
    def target(self):
        if (self.action == "listing.create_draft") != (self.target_id is None):
            raise ValueError("Use the exact existing target for edit/archive")
        UUID(self.request_id)
        return self


class ExecuteInput(Strict):
    request_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    preview_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: Literal[True]
    confirmation: str = Field(min_length=1, max_length=80)

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_boolean(cls, value):
        if value is not True:
            raise ValueError("Explicit confirmation is required")
        return value


class StatusInput(Strict):
    request_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
