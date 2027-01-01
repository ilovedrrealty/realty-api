"""Project an account's own selected types and existing review state.

No writes or permissions are derived from these preferences. Existing role,
upgrade-request, professional-profile and publication policies remain authority.
"""
from sqlalchemy.orm import Session

from models.professional_profile import ProfessionalProfile
from models.upgrade_request import UpgradeRequest
from models.user import User
from schemas.account_onboarding import AccountOnboarding, AccountTypeGuidance
from schemas.signup_interests import SIGNUP_INTERESTS


SELF_SERVICE = {
    "buyer": "browse_properties",
    "seller": "submit_seller_interest",
    "renter": "submit_rental_interest",
    "investor": "open_investment_tools",
}


def account_onboarding(db: Session, user: User) -> AccountOnboarding:
    # A legacy malformed preference never rewrites storage or prevents /auth/me.
    raw = user.signup_interests
    selected = [value for value in SIGNUP_INTERESTS if type(raw) is list and value in raw]
    requests = []
    pending = None
    if any(value in ("owner", "realtor") for value in selected):
        history = db.query(UpgradeRequest).filter(UpgradeRequest.user_id == user.id)
        ordered = history.order_by(UpgradeRequest.created_at.desc(), UpgradeRequest.id.desc())
        pending = ordered.filter(UpgradeRequest.status == "pending").first()
        for value in ("owner", "realtor"):
            if value in selected:
                latest = ordered.filter(UpgradeRequest.requested_role == value).first()
                if latest is not None:
                    requests.append(latest)
    profile = None
    if any(value in ("professional", "property_manager") for value in selected):
        profile = db.query(ProfessionalProfile).filter(ProfessionalProfile.user_id == user.id).first()
    types = []
    for value in selected:
        if value in SELF_SERVICE:
            state = AccountTypeGuidance(account_type=value, access_status="available", next_action=SELF_SERVICE[value])
        elif value in ("owner", "realtor"):
            state = _access_guidance(value, user.role, requests, pending)
        else:
            # A property-manager persona can offer moderated professional services;
            # it never confers owner access to another person's properties.
            state = _profile_guidance(value, profile)
        types.append(state)
    return AccountOnboarding(authorization_role=user.role, selected_types=selected, types=types)


def _access_guidance(value, role, requests, pending):
    common = {"account_type": value, "requested_role": value}
    if role in (value, "admin"):
        return AccountTypeGuidance(**common, access_status="approved", next_action=f"open_{value}_workspace")
    if pending:
        return AccountTypeGuidance(**common, access_status="pending_review" if pending.requested_role == value else "review_required",
                                   next_action="view_access_request")
    latest = next((row for row in requests if row.requested_role == value), None)
    if latest is not None and latest.status == "rejected":
        return AccountTypeGuidance(**common, access_status="review_rejected", next_action="view_access_request")
    # Approval history cannot override the CURRENT trusted role. Existing upgrade
    # POST permits buyers only; other roles must ask the team under that policy.
    return AccountTypeGuidance(**common, access_status="review_required",
                               next_action="submit_access_request" if role == "buyer" else "contact_team")


def _profile_guidance(value, profile):
    if profile is None:
        return AccountTypeGuidance(account_type=value, access_status="profile_setup", next_action="create_professional_profile")
    published = bool(profile.listing_status == "published" and profile.published_at is not None and profile.published_data)
    if profile.listing_status == "suspended":
        return AccountTypeGuidance(account_type=value, access_status="profile_suspended", next_action="contact_team")
    statuses = {"draft": "profile_draft", "pending": "profile_pending_review", "rejected": "profile_rejected", "approved": "profile_approved"}
    return AccountTypeGuidance(account_type=value, access_status=statuses[profile.review_status],
                               next_action="wait_for_profile_review" if profile.review_status == "pending" else "edit_professional_profile",
                               published=published)
