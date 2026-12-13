"""Private, append-only-through-API lead contact observations."""
from sqlalchemy import Column, ForeignKey, Index, Text, TIMESTAMP, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from database import Base


class LeadContactActivity(Base):
    __tablename__ = "lead_contact_activity"
    __table_args__ = (
        UniqueConstraint("actor_id", "request_id", name="uq_lead_contact_activity_request"),
        Index("ix_lead_contact_activity_page", "lead_id", "occurred_at", "created_at", "id"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True)
    lead_id = Column(UUID(as_uuid=True), ForeignKey("leads.id", ondelete="RESTRICT"), nullable=False)
    actor_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    request_id = Column(UUID(as_uuid=True), nullable=False)
    intent_sha256 = Column(Text, nullable=False)
    channel = Column(Text, nullable=False)
    action = Column(Text, nullable=False)
    direction = Column(Text, nullable=False)
    occurred_at = Column(TIMESTAMP(timezone=True), nullable=False)
    outcome = Column(Text, nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
