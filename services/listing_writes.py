"""Existing listing domain stages. Callers authorize, lock and commit.

No provider, storage, share-image generation or transaction completion occurs
here. The ordinary routes retain their existing post-stage image behavior.
"""
from datetime import datetime, timezone

from models.listing import Listing
from models.listing_event import ListingEvent
from utils.location_quality import stage_location_change
from utils import listing_room_tour as room_tour


def stage_create(db, body, user, *, draft=False, listing_id=None):
    submitted = body.model_dump()
    location = {key: submitted.pop(key) for key in ("latitude", "longitude", "maps_url")}
    listing = Listing(**submitted, submitted_by=user.id,
        status="draft" if draft else "active" if user.role == "admin" else "pending_approval",
        **({"owner_id": user.id} if user.role == "owner" else {}))
    if listing_id is not None:
        listing.id = listing_id
    db.add(listing)
    db.flush()
    stage_location_change(db, listing, location, user.id, new_submission=True)
    event = ListingEvent(listing_id=listing.id, event_type="submitted", actor_id=user.id)
    db.add(event)
    return listing, event


def stage_direct_edit(db, listing, body, user):
    update_data = body.model_dump(exclude_unset=True)
    changed = {key: value for key, value in update_data.items()
               if value is not None or key in {"latitude", "longitude", "maps_url"}}
    if room_tour.changed_gallery(listing, changed):
        room_tour.invalidate_room_tour(db, listing)
    stage_location_change(db, listing, changed, user.id)
    was_rejected = listing.status == "rejected"
    for key, value in changed.items():
        setattr(listing, key, value)
    if was_rejected:
        listing.status, listing.rejection_reason = "pending_approval", None
    listing.updated_at = datetime.now(timezone.utc)
    return changed


def stage_archive(db, listing):
    # The existing DELETE contract archives and retains the listing/history.
    listing.status = "archived"
    room_tour.invalidate_room_tour(db, listing)
