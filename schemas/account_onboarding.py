"""Own-account onboarding guidance, separate from authorization decisions."""
from typing import Literal

from pydantic import BaseModel, ConfigDict

from schemas.signup_interests import SignupInterest


AccessStatus = Literal[
    "available", "approved", "review_required", "pending_review", "review_rejected",
    "profile_setup", "profile_draft", "profile_pending_review", "profile_rejected",
    "profile_approved", "profile_suspended",
]
NextAction = Literal[
    "browse_properties", "submit_seller_interest", "submit_rental_interest", "open_investment_tools",
    "open_owner_workspace", "open_realtor_workspace", "submit_access_request", "view_access_request",
    "contact_team", "create_professional_profile", "edit_professional_profile", "wait_for_profile_review",
]


class AccountTypeGuidance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_type: SignupInterest
    access_status: AccessStatus
    next_action: NextAction
    requested_role: Literal["owner", "realtor"] | None = None
    published: bool = False


class AccountOnboarding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorization_role: Literal["buyer", "owner", "realtor", "admin"]
    selected_types: list[SignupInterest]
    permissions_from_selection: Literal[False] = False
    types: list[AccountTypeGuidance]
