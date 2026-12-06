"""The existing My Listings ownership predicate, shared by minimized reads."""
from fastapi import HTTPException
from sqlalchemy import or_
from models.listing import Listing


def my_listing_scope(user):
    if user.role == "admin":
        return or_(Listing.submitted_by == user.id, Listing.owner_id == user.id,
                   Listing.assigned_realtor_id == user.id)
    if user.role == "owner":
        return or_(Listing.submitted_by == user.id, Listing.owner_id == user.id)
    if user.role == "realtor":
        return or_(Listing.submitted_by == user.id, Listing.assigned_realtor_id == user.id)
    raise HTTPException(403, "My listings is not available for this account")
