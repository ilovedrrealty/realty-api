"""One private durable action journal: prepared public schema108 ->109 tables.

No backfill, enqueue, provider request, activation or existing table alteration.
"""
from alembic import op

revision = "f8b2d4e6a109"
down_revision = "f7a9c3e2d114"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE internal_assistant_actions (
        id UUID PRIMARY KEY, actor_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        actor_role TEXT NOT NULL CHECK(actor_role='admin'),
        session_sha256 TEXT NOT NULL CHECK(session_sha256 ~ '^[a-f0-9]{64}$'),
        request_id UUID NOT NULL, intent_sha256 TEXT NOT NULL CHECK(intent_sha256 ~ '^[a-f0-9]{64}$'),
        action TEXT NOT NULL CHECK(action IN ('listing.create_draft','listing.edit','listing.archive')),
        target_id UUID NOT NULL, target_sha256 TEXT NOT NULL CHECK(target_sha256 ~ '^[a-f0-9]{64}$'),
        payload JSONB NOT NULL CHECK(jsonb_typeof(payload)='object' AND octet_length(payload::text)<=16384),
        payload_sha256 TEXT NOT NULL CHECK(payload_sha256 ~ '^[a-f0-9]{64}$'),
        preview JSONB NOT NULL CHECK(jsonb_typeof(preview)='object' AND octet_length(preview::text)<=32768),
        preview_sha256 TEXT NOT NULL CHECK(preview_sha256 ~ '^[a-f0-9]{64}$'),
        state TEXT NOT NULL CHECK(state IN ('pending','executed','refused','expired')),
        result JSONB CHECK(result IS NULL OR (jsonb_typeof(result)='object' AND octet_length(result::text)<=2048)),
        created_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL, executed_at TIMESTAMPTZ,
        CONSTRAINT uq_assistant_actor_request UNIQUE(actor_id,request_id),
        CONSTRAINT ck_assistant_preview_ttl CHECK(expires_at>created_at AND expires_at<=created_at+interval '10 minutes'),
        CONSTRAINT ck_assistant_result CHECK((state='pending' AND result IS NULL AND executed_at IS NULL) OR
            (state='executed' AND result IS NOT NULL AND executed_at IS NOT NULL) OR
            (state IN ('refused','expired') AND result IS NOT NULL AND executed_at IS NULL))
    )""")
    op.execute("CREATE INDEX ix_assistant_actor_history ON internal_assistant_actions(actor_id,created_at,id)")
    op.execute("""CREATE FUNCTION internal_assistant_guard_action() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$ BEGIN
        IF TG_OP='INSERT' THEN
            IF NEW.state<>'pending' THEN RAISE EXCEPTION USING ERRCODE='23000',MESSAGE='Assistant action must begin as a preview'; END IF;
            RETURN NEW;
        END IF;
        IF TG_OP='DELETE' THEN RAISE EXCEPTION USING ERRCODE='23000',MESSAGE='Assistant journal is retained'; END IF;
        IF OLD.state<>'pending' OR NEW.state='pending' OR
            ROW(NEW.id,NEW.actor_id,NEW.actor_role,NEW.session_sha256,NEW.request_id,NEW.intent_sha256,
                NEW.action,NEW.target_id,NEW.target_sha256,NEW.payload,NEW.payload_sha256,NEW.preview,
                NEW.preview_sha256,NEW.created_at,NEW.expires_at)
            IS DISTINCT FROM
            ROW(OLD.id,OLD.actor_id,OLD.actor_role,OLD.session_sha256,OLD.request_id,OLD.intent_sha256,
                OLD.action,OLD.target_id,OLD.target_sha256,OLD.payload,OLD.payload_sha256,OLD.preview,
                OLD.preview_sha256,OLD.created_at,OLD.expires_at)
        THEN RAISE EXCEPTION USING ERRCODE='23000',MESSAGE='Assistant action binding or outcome is immutable'; END IF;
        RETURN NEW; END $$""")
    op.execute("CREATE TRIGGER internal_assistant_action_immutable BEFORE INSERT OR UPDATE OR DELETE ON internal_assistant_actions FOR EACH ROW EXECUTE FUNCTION internal_assistant_guard_action()")
    op.execute("ALTER TABLE internal_assistant_actions ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON internal_assistant_actions FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION internal_assistant_guard_action() FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='{role}') THEN REVOKE ALL ON internal_assistant_actions FROM {role}; REVOKE ALL ON FUNCTION internal_assistant_guard_action() FROM {role}; END IF; END $$")


def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS(SELECT FROM internal_assistant_actions) THEN RAISE EXCEPTION USING ERRCODE='23000',MESSAGE='Assistant history requires retained schema'; END IF; END $$")
    op.execute("DROP TABLE internal_assistant_actions")
    op.execute("DROP FUNCTION internal_assistant_guard_action()")
