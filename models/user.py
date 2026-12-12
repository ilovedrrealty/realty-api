import uuid
import sqlalchemy
from sqlalchemy import Column, Text, Boolean, Integer, Sequence, Enum as SAEnum, TIMESTAMP, ForeignKey, func
from sqlalchemy.dialects.postgresql import UUID, JSONB
from database import Base

user_role = SAEnum("buyer", "owner", "realtor", "admin", name="user_role", create_type=True)
user_status = SAEnum("active", "suspended", name="user_status", create_type=True)


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Human-readable sequential ID drawn from users_user_code_seq on insert.
    # The Sequence() must stay declared here: without it SQLAlchemy sends an
    # explicit NULL for this column, which overrides the DB-side DEFAULT and
    # leaves every newly created user without a code.
    user_code = Column(Integer, Sequence("users_user_code_seq"), nullable=True, unique=True)
    email = Column(Text, nullable=False, unique=True)
    password_hash = Column(Text, nullable=True)
    google_id = Column(Text, nullable=True, unique=True)
    avatar_url = Column(Text, nullable=True)
    role = Column(user_role, nullable=False, server_default="buyer")
    status = Column(user_status, nullable=False, server_default="active")
    display_name = Column(Text, nullable=False)
    # Preferences do not change the single approved authorization role.
    signup_interests = Column(JSONB, nullable=False, server_default="[]", default=list)
    phone = Column(Text)
    email_verified = Column(Boolean, nullable=False, default=False)
    verification_code = Column(Text, nullable=True)
    verification_code_expires_at = Column(TIMESTAMP(timezone=True), nullable=True)
    verification_attempts = Column(sqlalchemy.Integer, nullable=False, server_default="0")
    last_code_sent_at = Column(TIMESTAMP(timezone=True), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    deletion_requested_at = Column(TIMESTAMP(timezone=True), nullable=True)
    password_reset_token = Column(Text, nullable=True, index=True)
    password_reset_expires = Column(TIMESTAMP(timezone=True), nullable=True)
    calendly_url = Column(Text, nullable=True)  # public booking page: Calendly or Google Calendar appointment schedule (provider inferred from host)
    assigned_realtor_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    paypal_email = Column(Text, nullable=True)
