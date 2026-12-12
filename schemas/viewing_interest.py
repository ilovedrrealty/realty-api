"""Viewing interest is a contact request, never a confirmed calendar booking."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from schemas.lead_tracking import LeadTracking
from schemas.viewing import DominicanTime
from utils.phone import normalize_phone


class ViewingInterestDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_source: Literal["guest", "profile"]
    mode: Literal["in_person", "virtual"] | None = None
    preferred_at: DominicanTime | None = None


class ViewingInterestCreate(ViewingInterestDetails):
    submission_id: UUID
    listing_id: UUID
    profile_user_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=50)
    note: str = Field(default="", max_length=1000)
    tracking: LeadTracking

    @field_validator("name", "email", "phone", "note", mode="before")
    @classmethod
    def plain(cls, value, info):
        if isinstance(value, str):
            if any(ord(c) < 32 and c not in "\n\t" or 0xD800 <= ord(c) <= 0xDFFF for c in value):
                raise ValueError("Use valid plain text")
            return value.strip() if info.field_name == "note" else value.strip() or None
        return value

    @field_validator("phone")
    @classmethod
    def phone_number(cls, value):
        return normalize_phone(value)

    @model_validator(mode="after")
    def contact(self):
        if self.contact_source == "profile":
            if self.profile_user_id is None:
                raise ValueError("Bind the current signed-in account")
            if any(v is not None for v in (self.name, self.email, self.phone)):
                raise ValueError("Profile contact comes from the signed-in account")
        elif self.profile_user_id is not None:
            raise ValueError("A guest request cannot select an account")
        elif not self.name or not (self.email or self.phone):
            raise ValueError("Provide your name and email or complete phone number")
        if self.tracking.form != "property_inquiry" or self.tracking.page_path.rstrip("/") != "/listing/" + str(self.listing_id):
            raise ValueError("Use this property's contact form")
        return self

    def details(self):
        return ViewingInterestDetails(contact_source=self.contact_source, mode=self.mode,
                                      preferred_at=self.preferred_at).model_dump(mode="json")
