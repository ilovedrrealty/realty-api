"""Minimal private contact projections; sharing never grants record access."""
from uuid import UUID
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ContactSharePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=240)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=160)


class AssignedClient(ContactSharePreview):
    id: UUID


class AssignedClientPage(BaseModel):
    items: list[AssignedClient]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: Literal[50] = 50
