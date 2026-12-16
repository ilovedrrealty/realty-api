"""Private opt-in evidence and one durable confirmation-delivery slot."""
from sqlalchemy import CheckConstraint, DateTime, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import mapped_column

from database import Base


class NewsletterSubscription(Base):
    __tablename__ = "newsletter_subscriptions"
    __table_args__ = (
        CheckConstraint("language IN ('en','es')", name="ck_newsletter_locale"),
        CheckConstraint("status IN ('pending','subscribed','unsubscribed')", name="ck_newsletter_status"),
        CheckConstraint("consent_version='property_updates_weekly_v1' AND consent_source='blog_newsletter' AND consent_text_sha256 ~ '^[0-9a-f]{64}$'", name="ck_newsletter_consent"),
        CheckConstraint("confirmation_payload IS NULL OR jsonb_typeof(confirmation_payload)='object'", name="ck_newsletter_payload"),
        CheckConstraint("delivery_outcome IN ('prepared','dispatching','accepted','known_unsent','needs_review','recipient_confirmed')", name="ck_newsletter_outcome"),
        CheckConstraint("delivery_payload_sha256 ~ '^[0-9a-f]{64}$'", name="ck_newsletter_digest"),
        CheckConstraint("delivery_attempt_count BETWEEN 0 AND 4 AND version>=0", name="ck_newsletter_attempt_version"),
        CheckConstraint("(delivery_claim_token IS NULL)=(delivery_claim_until IS NULL)", name="ck_newsletter_claim"),
        CheckConstraint("delivery_provider_id IS NULL OR delivery_provider_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$'", name="ck_newsletter_provider_id"),
        CheckConstraint("delivery_outcome<>'accepted' OR delivery_provider_id IS NOT NULL", name="ck_newsletter_accepted_id"),
        CheckConstraint("delivery_error_code IS NULL OR delivery_error_code ~ '^[a-z][a-z0-9_]{0,63}$'", name="ck_newsletter_error"),
        CheckConstraint("(suppressed_at IS NULL AND suppression_reason IS NULL AND suppressed_by IS NULL) OR (suppressed_at IS NOT NULL AND suppression_reason IS NOT NULL AND suppression_reason IN ('manual','hard_bounce','complaint','provider_suppressed') AND (suppression_reason<>'manual' OR suppressed_by IS NOT NULL))", name="ck_newsletter_suppression"),
    )

    id = mapped_column(UUID(as_uuid=True), primary_key=True)
    email = mapped_column(Text, nullable=False, unique=True)
    language = mapped_column(Text, nullable=False)
    status = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    consent_at = mapped_column(DateTime(timezone=True), nullable=False)
    consent_version = mapped_column(Text, nullable=False)
    consent_source = mapped_column(Text, nullable=False)
    consent_text_sha256 = mapped_column(Text, nullable=False)
    confirmation_nonce = mapped_column(UUID(as_uuid=True))
    confirmation_payload = mapped_column(JSONB(none_as_null=True))
    confirmation_expires_at = mapped_column(DateTime(timezone=True))
    last_attempt_at = mapped_column(DateTime(timezone=True))
    provider_accepted_at = mapped_column(DateTime(timezone=True))
    subscribed_at = mapped_column(DateTime(timezone=True))
    unsubscribed_at = mapped_column(DateTime(timezone=True))
    delivery_reference = mapped_column(UUID(as_uuid=True), nullable=False)
    delivery_payload_sha256 = mapped_column(Text, nullable=False)
    delivery_outcome = mapped_column(Text, nullable=False, server_default=text("'prepared'"))
    delivery_first_attempt_at = mapped_column(DateTime(timezone=True))
    delivery_attempt_count = mapped_column(Integer, nullable=False, server_default=text("0"))
    delivery_claim_token = mapped_column(UUID(as_uuid=True))
    delivery_claim_until = mapped_column(DateTime(timezone=True))
    delivery_provider_id = mapped_column(Text)
    delivery_error_code = mapped_column(Text)
    version = mapped_column(Integer, nullable=False, server_default=text("0"))
    suppressed_at = mapped_column(DateTime(timezone=True))
    suppression_reason = mapped_column(Text)
    suppressed_by = mapped_column(UUID(as_uuid=True))
