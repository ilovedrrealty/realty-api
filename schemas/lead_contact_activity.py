"""Explicit staff-reported lead contact records; never delivery confirmations."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Channel = Literal["email", "whatsapp", "call"]
Action = Literal["draft_copied", "composer_requested", "call_requested", "user_reported_contact"]
Direction = Literal["inbound", "outbound"]
Outcome = Literal["replied", "no_reply", "connected", "voicemail", "missed", "no_answer", "declined"]


class ContactActivityFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Channel
    action: Action
    direction: Direction = "outbound"
    occurred_at: datetime
    outcome: Outcome | None = None
    note: str | None = Field(default=None, strict=True, max_length=1000)

    @field_validator("note", mode="before")
    @classmethod
    def plain_note(cls, value):
        if isinstance(value, str):
            if any((ord(c) < 32 and c not in "\t\r\n") or 127 <= ord(c) <= 159
                   or 0xD800 <= ord(c) <= 0xDFFF for c in value):
                raise ValueError("Control characters are not allowed")
            return value.strip() or None
        return value

    @field_validator("occurred_at", mode="before")
    @classmethod
    def iso_timestamp(cls, value):
        if not isinstance(value, (str, datetime)):
            raise ValueError("Use an ISO timestamp")
        return value

    @field_validator("occurred_at")
    @classmethod
    def aware_timestamp(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Use a timezone-aware timestamp")
        value = value.astimezone(timezone.utc)
        if value.year < 1970:
            raise ValueError("Use a supported timestamp")
        return value

    @model_validator(mode="after")
    def compatible_action(self):
        if self.action in ("draft_copied", "composer_requested") and self.channel == "call":
            raise ValueError("Choose email or WhatsApp for this action")
        if self.action == "call_requested" and self.channel != "call":
            raise ValueError("Choose call for this action")
        if self.action != "user_reported_contact":
            if self.direction != "outbound" or self.outcome is not None:
                raise ValueError("Only a reported contact can have an outcome or inbound direction")
        elif self.outcome is not None:
            allowed = ({"connected", "voicemail", "missed", "no_answer", "declined"}
                       if self.channel == "call" else {"replied", "no_reply"})
            if self.outcome not in allowed:
                raise ValueError("Choose an outcome for this channel")
        return self


class ContactActivityWrite(ContactActivityFields):
    request_id: UUID
    expected_actor_id: UUID


class ContactActivityEvent(ContactActivityFields):
    id: UUID
    lead_id: UUID
    request_id: UUID
    actor_id: UUID | None
    actor_name: str | None = Field(max_length=100)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def saved_timestamp(cls, value):
        return cls.aware_timestamp(value)


class ContactActivityPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lead_id: UUID
    viewer_id: UUID
    items: list[ContactActivityEvent]
    total: int = Field(ge=0, strict=True)
    limit: int = Field(ge=1, le=100, strict=True)
    offset: int = Field(ge=0, le=1_000_000, strict=True)


class ContactActivityResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: ContactActivityEvent
    replayed: bool = Field(strict=True)
