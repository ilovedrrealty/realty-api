"""Private lead contact observations only; existing access/provider settings unchanged."""
from alembic import op
import sqlalchemy as sa

revision = "a3c6e9f214b8"
down_revision = "fb12c7d8e111"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE lead_contact_activity (
        id UUID PRIMARY KEY,
        lead_id UUID NOT NULL REFERENCES leads(id) ON DELETE RESTRICT,
        actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
        request_id UUID NOT NULL,
        intent_sha256 TEXT NOT NULL,
        channel TEXT NOT NULL,
        action TEXT NOT NULL,
        direction TEXT NOT NULL,
        occurred_at TIMESTAMPTZ NOT NULL,
        outcome TEXT,
        note TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_lead_contact_activity_request UNIQUE(actor_id,request_id),
        CONSTRAINT ck_lead_contact_activity_intent CHECK(intent_sha256 ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_lead_contact_activity_channel CHECK(channel IN ('email','whatsapp','call')),
        CONSTRAINT ck_lead_contact_activity_direction CHECK(direction IN ('inbound','outbound')),
        CONSTRAINT ck_lead_contact_activity_action CHECK(
            (action IN ('draft_copied','composer_requested') AND channel IN ('email','whatsapp') AND direction='outbound' AND outcome IS NULL)
            OR (action='call_requested' AND channel='call' AND direction='outbound' AND outcome IS NULL)
            OR (action='user_reported_contact' AND (outcome IS NULL
                OR (channel IN ('email','whatsapp') AND outcome IN ('replied','no_reply'))
                OR (channel='call' AND outcome IN ('connected','voicemail','missed','no_answer','declined'))))),
        CONSTRAINT ck_lead_contact_activity_note CHECK(note IS NULL OR (
            char_length(note) BETWEEN 1 AND 1000 AND note=btrim(note,' '||chr(9)||chr(10)||chr(13))
            AND translate(note,chr(9)||chr(10)||chr(13),'') COLLATE "C" !~ '[[:cntrl:]]'
            AND note !~ ('['||chr(128)||'-'||chr(159)||']'))),
        CONSTRAINT ck_lead_contact_activity_time CHECK(
            occurred_at>='1970-01-01T00:00:00Z'::timestamptz AND occurred_at<=created_at+interval '5 minutes')
    )""")
    op.execute("CREATE INDEX ix_lead_contact_activity_page ON lead_contact_activity(lead_id,occurred_at DESC,created_at DESC,id ASC)")
    # Supabase default ACLs grant newly created tables to these roles. Revoke
    # only this new private table, matching the existing native Inbox pattern.
    op.execute("ALTER TABLE lead_contact_activity ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON lead_contact_activity FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"""DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='{role}') THEN
            REVOKE ALL ON lead_contact_activity FROM {role}; END IF; END $$""")


def downgrade():
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE lead_contact_activity IN ACCESS EXCLUSIVE MODE"))
    if db.execute(sa.text("SELECT EXISTS(SELECT FROM lead_contact_activity)")).scalar():
        raise RuntimeError("Retained lead contact history must not be discarded")
    op.drop_table("lead_contact_activity")
