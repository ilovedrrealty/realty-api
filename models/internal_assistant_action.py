"""Private durable business-action previews and retained terminal receipts."""
from sqlalchemy import Column, Text, TIMESTAMP, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID, JSONB
from database import Base


class InternalAssistantAction(Base):
    __tablename__ = "internal_assistant_actions"
    __table_args__ = (UniqueConstraint("actor_id", "request_id", name="uq_assistant_actor_request"),)
    id = Column(UUID(as_uuid=True), primary_key=True)
    actor_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    actor_role = Column(Text, nullable=False)
    session_sha256 = Column(Text, nullable=False)
    request_id = Column(UUID(as_uuid=True), nullable=False)
    intent_sha256 = Column(Text, nullable=False)
    action = Column(Text, nullable=False)
    target_id = Column(UUID(as_uuid=True), nullable=False)
    target_sha256 = Column(Text, nullable=False)
    payload = Column(JSONB, nullable=False)
    payload_sha256 = Column(Text, nullable=False)
    preview = Column(JSONB, nullable=False)
    preview_sha256 = Column(Text, nullable=False)
    state = Column(Text, nullable=False)
    result = Column(JSONB)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False)
    expires_at = Column(TIMESTAMP(timezone=True), nullable=False)
    executed_at = Column(TIMESTAMP(timezone=True))
