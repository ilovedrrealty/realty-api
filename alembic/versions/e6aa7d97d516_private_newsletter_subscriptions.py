"""One private newsletter consent row and durable confirmation slot; no historical rows."""
from alembic import op
import sqlalchemy as sa

revision = "e6aa7d97d516"
down_revision = "a3c6e9f214b8"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE IF NOT EXISTS newsletter_subscriptions (
        id UUID PRIMARY KEY,
        email TEXT NOT NULL UNIQUE,
        language TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        consent_at TIMESTAMPTZ NOT NULL,
        consent_version TEXT NOT NULL,
        consent_source TEXT NOT NULL,
        consent_text_sha256 TEXT NOT NULL,
        confirmation_nonce UUID,
        confirmation_payload JSONB,
        confirmation_expires_at TIMESTAMPTZ,
        last_attempt_at TIMESTAMPTZ,
        provider_accepted_at TIMESTAMPTZ,
        subscribed_at TIMESTAMPTZ,
        unsubscribed_at TIMESTAMPTZ,
        delivery_reference UUID NOT NULL,
        delivery_payload_sha256 TEXT NOT NULL,
        delivery_outcome TEXT NOT NULL DEFAULT 'prepared',
        delivery_first_attempt_at TIMESTAMPTZ,
        delivery_attempt_count INTEGER NOT NULL DEFAULT 0,
        delivery_claim_token UUID,
        delivery_claim_until TIMESTAMPTZ,
        delivery_provider_id TEXT,
        delivery_error_code TEXT,
        version INTEGER NOT NULL DEFAULT 0,
        suppressed_at TIMESTAMPTZ,
        suppression_reason TEXT,
        suppressed_by UUID,
        CONSTRAINT ck_newsletter_locale CHECK (language IN ('en','es')),
        CONSTRAINT ck_newsletter_status CHECK (status IN ('pending','subscribed','unsubscribed')),
        CONSTRAINT ck_newsletter_consent CHECK (consent_version='property_updates_weekly_v1' AND consent_source='blog_newsletter' AND consent_text_sha256 ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_newsletter_payload CHECK (confirmation_payload IS NULL OR jsonb_typeof(confirmation_payload)='object'),
        CONSTRAINT ck_newsletter_outcome CHECK (delivery_outcome IN ('prepared','dispatching','accepted','known_unsent','needs_review','recipient_confirmed')),
        CONSTRAINT ck_newsletter_digest CHECK (delivery_payload_sha256 ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_newsletter_attempt_version CHECK (delivery_attempt_count BETWEEN 0 AND 4 AND version>=0),
        CONSTRAINT ck_newsletter_claim CHECK ((delivery_claim_token IS NULL)=(delivery_claim_until IS NULL)),
        CONSTRAINT ck_newsletter_provider_id CHECK (delivery_provider_id IS NULL OR delivery_provider_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$'),
        CONSTRAINT ck_newsletter_accepted_id CHECK (delivery_outcome<>'accepted' OR delivery_provider_id IS NOT NULL),
        CONSTRAINT ck_newsletter_error CHECK (delivery_error_code IS NULL OR delivery_error_code ~ '^[a-z][a-z0-9_]{0,63}$'),
        CONSTRAINT ck_newsletter_suppression CHECK ((suppressed_at IS NULL AND suppression_reason IS NULL AND suppressed_by IS NULL) OR (suppressed_at IS NOT NULL AND suppression_reason IS NOT NULL AND suppression_reason IN ('manual','hard_bounce','complaint','provider_suppressed') AND (suppression_reason<>'manual' OR suppressed_by IS NOT NULL)))
    )""")
    op.execute("ALTER TABLE newsletter_subscriptions ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON newsletter_subscriptions FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='{role}') THEN
            REVOKE ALL ON newsletter_subscriptions FROM {role}; END IF; END $$""")


def downgrade():
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE newsletter_subscriptions IN ACCESS EXCLUSIVE MODE"))
    if db.execute(sa.text("SELECT EXISTS(SELECT FROM newsletter_subscriptions)")).scalar():
        raise RuntimeError("Retained newsletter consent and delivery outcomes must not be discarded")
    op.drop_table("newsletter_subscriptions")
