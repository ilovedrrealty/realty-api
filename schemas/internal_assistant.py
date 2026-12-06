"""Strict arguments for prepared internal read tools, never authority or actions."""
from decimal import Decimal
from typing import Annotated, Literal
import re

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from schemas.public_assistant_listing import (
    ID_PATTERN, PublicListingDetailInput, PublicListingSearchInput, StrictInput,
)

ToolName = Literal["internal_actor_context", "internal_feature_help", "search_public_listings",
                   "read_public_listing", "internal_my_listings", "internal_projects", "internal_lead_work"]
Role = Literal["buyer", "owner", "realtor", "admin"]
Locale = Literal["en", "es"]
Topic = Literal["overview", "buying", "selling", "renting", "contact", "signup", "lead_assignment",
                "manual_follow_up", "professionals_search", "professional_profile", "contact_import",
                "member_profile", "groups", "property_work"]
BoundedQuery = Annotated[str, StringConstraints(strict=True, max_length=100)]


class ActorContextInput(StrictInput):
    pass


class FeatureHelpInput(StrictInput):
    locale: Locale
    topic: Topic = "overview"


class MyListingsInput(StrictInput):
    page: int = Field(default=1, ge=1, le=1000)
    page_size: int = Field(default=12, ge=1, le=20)
    status: Literal["draft", "pending_approval", "active", "rejected", "archived"] | None = None
    q: BoundedQuery = ""

    @field_validator("q")
    @classmethod
    def plain_query(cls, value):
        if any(ord(character) < 32 for character in value):
            raise ValueError("Use a plain search term")
        return value.strip()


class ProjectsInput(StrictInput):
    operation: Literal["list", "read"] = "list"
    project_id: str | None = None
    page: int = Field(default=1, ge=1, le=1000)

    @field_validator("project_id")
    @classmethod
    def project_uuid(cls, value):
        if value is not None and re.fullmatch(ID_PATTERN, value) is None:
            raise ValueError("Use a project UUID")
        return value.lower() if value is not None else value

    @model_validator(mode="after")
    def exact_selection(self):
        if (self.operation == "read") != (self.project_id is not None):
            raise ValueError("Choose one project or the paginated list")
        if self.operation == "read" and self.page != 1:
            raise ValueError("A project read has no page")
        return self


class LeadWorkInput(StrictInput):
    page: int = Field(default=1, ge=1, le=1000)
    page_size: int = Field(default=12, ge=1, le=20)
    state: Literal["all", "open", "closed"] = "all"
    lead_id: str | None = None

    @field_validator("lead_id")
    @classmethod
    def lead_uuid(cls, value):
        if value is not None and re.fullmatch(ID_PATTERN, value) is None:
            raise ValueError("Use a lead UUID")
        return value.lower() if value is not None else value


TOOL_INPUTS = {
    "internal_actor_context": ActorContextInput,
    "internal_feature_help": FeatureHelpInput,
    "search_public_listings": PublicListingSearchInput,
    "read_public_listing": PublicListingDetailInput,
    "internal_my_listings": MyListingsInput,
    "internal_projects": ProjectsInput,
    "internal_lead_work": LeadWorkInput,
}


class InternalFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ActorContextFact(InternalFact):
    role: Role
    read_tools: list[ToolName] = Field(max_length=7)
    mutation_tools_available: Literal[False] = False
    capability_state: Literal["prepared_read_slice"] = "prepared_read_slice"


class ListingWorkFact(InternalFact):
    listing_id: str = Field(pattern="^" + ID_PATTERN + "$")
    title: str = Field(max_length=200)
    title_truncated: bool
    status: Literal["draft", "pending_approval", "active", "rejected", "archived"]
    declared_price: Decimal | None = Field(default=None, gt=0, le=1_000_000_000_000, allow_inf_nan=False)
    currency: Literal["USD", "DOP", "unknown"]
    price_is_confirmed_offer: Literal[False] = False
    pending_deal_review: bool
    pending_edit_review: bool
    updated_at: AwareDatetime | None


class ListingWorkPage(InternalFact):
    items: list[ListingWorkFact] = Field(max_length=20)
    total: int = Field(ge=0, le=2_147_483_647)
    page: int = Field(ge=1, le=1000)
    page_size: int = Field(ge=1, le=20)


class ProjectProgressFact(InternalFact):
    total: int = Field(ge=0, le=2_147_483_647)
    completed: int = Field(ge=0, le=2_147_483_647)
    percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class ProjectWorkFact(InternalFact):
    project_id: str = Field(pattern="^" + ID_PATTERN + "$")
    title: str = Field(max_length=180)
    title_truncated: bool
    status: Literal["open", "in_progress", "completed", "archived"]
    version: int = Field(ge=1)
    my_role: Literal["admin", "owner", "manager", "professional", "viewer"]
    progress: ProjectProgressFact
    updated_at: AwareDatetime | None


class ProjectWorkPage(InternalFact):
    items: list[ProjectWorkFact] = Field(max_length=20)
    total: int = Field(ge=0, le=2_147_483_647)
    page: int = Field(ge=1, le=1000)
    page_size: Literal[20] = 20


class LeadWorkFact(InternalFact):
    lead_id: str = Field(pattern="^" + ID_PATTERN + "$")
    type: Literal["property_inquiry", "booking", "buyer_interest", "seller_interest", "rental_interest", "unknown"]
    status: Literal["new", "assigned", "schedule", "contacted", "closed", "unknown"]
    property_title: str | None = Field(default=None, max_length=200)
    property_title_truncated: bool
    created_at: AwareDatetime | None
    assigned_at: AwareDatetime | None
    contacted_at: AwareDatetime | None
    closed_at: AwareDatetime | None


class LeadWorkPage(InternalFact):
    items: list[LeadWorkFact] = Field(max_length=20)
    total: int = Field(ge=0, le=2_147_483_647)
    page: int = Field(ge=1, le=1000)
    page_size: int = Field(ge=1, le=20)
