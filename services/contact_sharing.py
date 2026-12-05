"""Read current assignment in SQL before projecting only three contact fields."""
from fastapi import HTTPException
from sqlalchemy import func, or_
from models.lead import Lead
from models.user import User
from models.trade_contact import TradeContact


def _staff(actor):
    if actor.role not in {"admin", "realtor"}:
        raise HTTPException(403, "Staff contact access required")


def contact_preview(db, actor, kind, contact_id):
    _staff(actor)
    if kind == "lead":
        query = db.query(Lead.name, Lead.email, Lead.phone).filter(Lead.id == contact_id)
        if actor.role == "realtor":
            query = query.filter(Lead.assigned_realtor_id == actor.id)
        row = query.one_or_none()
    elif kind == "user":
        query = db.query(User.display_name, User.email, User.phone).filter(User.id == contact_id)
        if actor.role == "realtor":
            query = query.filter(User.assigned_realtor_id == actor.id, User.role.in_(["buyer", "owner"]))
        row = query.one_or_none()
    elif kind == "trade" and actor.role == "admin":
        row = db.query(TradeContact.name, TradeContact.details).filter(TradeContact.id == contact_id).one_or_none()
        if row is not None:
            details = row[1] if isinstance(row[1], dict) else {}
            row = (row[0], details.get("email"), details.get("phone"))
    else:
        # Same response for unavailable, removed or unauthorized records.
        row = None
    if row is None:
        raise HTTPException(404, "Contact unavailable")
    return {"name": row[0], "email": row[1], "phone": row[2]}


def assigned_clients(db, actor, *, page, q):
    _staff(actor)
    query = db.query(User.id, User.display_name, User.email, User.phone).filter(
        User.assigned_realtor_id == actor.id, User.role.in_(["buyer", "owner"]))
    if q:
        query = query.filter(or_(func.lower(User.display_name).contains(q.lower(), autoescape=True),
            func.lower(User.email).contains(q.lower(), autoescape=True), User.phone.contains(q, autoescape=True)))
    total = query.order_by(None).count()
    rows = query.order_by(func.lower(User.display_name), User.id).offset((page - 1) * 50).limit(50).all()
    return {"items": [{"id": row[0], "name": row[1], "email": row[2], "phone": row[3]} for row in rows],
            "total": total, "page": page, "page_size": 50}
