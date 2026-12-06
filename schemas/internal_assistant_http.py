"""Authenticated, stateless internal assistant HTTP projections."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

from schemas.internal_assistant import Role


class InternalHTTPModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class InternalTurnInput(InternalHTTPModel):
    locale: Literal["en", "es"]
    message: str = Field(min_length=1, max_length=1500)

    @field_validator("message")
    @classmethod
    def plain_message(cls, value):
        if not value.strip() or any(ord(character) < 32 and character not in "\n\t" for character in value):
            raise ValueError("Use a plain message")
        return value.strip()


class InternalSessionResponse(InternalHTTPModel):
    # Presentation guard for same-role cookie swaps; never caller authority.
    user_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    csrf_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    role: Role
    model_enabled: bool


class InternalCitation(InternalHTTPModel):
    surface: Literal["landing", "dashboard"]
    path: str = Field(min_length=1, max_length=180)
    label: str = Field(min_length=1, max_length=200)


class InternalTurnResponse(InternalHTTPModel):
    locale: Literal["en", "es"]
    answer: str = Field(min_length=1, max_length=4000)
    citations: list[InternalCitation] = Field(max_length=12)
    model_invoked: Literal[True]
    read_only: Literal[True] = True
    actions_performed: list[Literal["unavailable"]] = Field(default_factory=list, max_length=0)
    grounding_scope: Literal["current_authorized_read_facts"] = "current_authorized_read_facts"
