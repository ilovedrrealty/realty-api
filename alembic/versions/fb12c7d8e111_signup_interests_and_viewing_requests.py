"""Private onboarding preferences and viewing-interest details; no role changes.

Revision ID: fb12c7d8e111
Revises: f8b2d4e6a109
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "fb12c7d8e111"
down_revision = "f8b2d4e6a109"
branch_labels = None
depends_on = None

_ALLOWED = '["buyer","seller","renter","owner","investor","realtor","professional","property_manager"]'


def upgrade():
    for table in ("pending_users", "users"):
        op.add_column(table, sa.Column("signup_interests", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
        op.create_check_constraint("ck_" + table + "_signup_interests", table,
            "jsonb_typeof(signup_interests) = 'array' AND jsonb_array_length(signup_interests) <= 8 AND signup_interests <@ '" + _ALLOWED + "'::jsonb")
    op.add_column("leads", sa.Column("viewing_request", postgresql.JSONB(), nullable=True))
    op.create_check_constraint("ck_leads_viewing_request_object", "leads", "viewing_request IS NULL OR jsonb_typeof(viewing_request) = 'object'")


def downgrade():
    db = op.get_bind()
    # Hold these fixed, ordered relation locks through the existing Alembic
    # transaction: no writer may populate a checked column before its DDL.
    # Unqualified names preserve the migration's configured schema/search_path.
    db.execute(sa.text("LOCK TABLE leads, pending_users, users IN ACCESS EXCLUSIVE MODE"))
    populated = db.execute(sa.text("SELECT EXISTS(SELECT FROM users WHERE signup_interests <> '[]'::jsonb) OR EXISTS(SELECT FROM pending_users WHERE signup_interests <> '[]'::jsonb) OR EXISTS(SELECT FROM leads WHERE viewing_request IS NOT NULL)")).scalar()
    if populated:
        raise RuntimeError("Retained onboarding or viewing-request data must not be discarded")
    op.drop_constraint("ck_leads_viewing_request_object", "leads", type_="check")
    op.drop_column("leads", "viewing_request")
    for table in ("pending_users", "users"):
        op.drop_constraint("ck_" + table + "_signup_interests", table, type_="check")
        op.drop_column(table, "signup_interests")
