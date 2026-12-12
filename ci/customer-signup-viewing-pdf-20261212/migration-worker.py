"""SOURCE-ONLY proposal: isolated native fb12 upgrade/guard/race acceptance.

CI must execute this as a fresh process with an exact clean parent3ff checkout,
not the new model metadata. No server, providers, old test dispatch or live DB.
Example (reviewed hosted lane only):
  python migration-acceptance-proposal.py --parent-root PARENT3FF --migration-file FROZEN3AF_FILE
Requires SEARCH_FILTER_TEST_DATABASE_URL for the existing disposable loopback DB.
This file has not been run. Schema ownership is UUID-bound and cleanup is local.
"""
from __future__ import annotations
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event
import time
from uuid import uuid4

PARENT = "3ff0e1b0034bf376194dfa1ef32321028a1b2125"
MIGRATION_HEAD = "3afcc88734af2c12aa0b41afd870e980c8c0232d"
MIGRATION_SHA = "bdfeccb4171946ac4a6249f1d205d77ef796e62d710380bd87bb49d81b285ac2"
REVISION, DOWN = "fb12c7d8e111", "f8b2d4e6a109"
LOCK = "LOCK TABLE leads, pending_users, users IN ACCESS EXCLUSIVE MODE"
EXPECTED_PARENT_TABLES = frozenset((
    'activity_log',
    'anonymous_leads',
    'assignment_email_jobs',
    'assignment_events',
    'bookings',
    'bulk_import_jobs',
    'client_shortlist_grants',
    'client_shortlist_items',
    'client_shortlists',
    'deal_requests',
    'development_inventories',
    'development_inventory_events',
    'development_inventory_revisions',
    'editorial_events',
    'editorial_pages',
    'editorial_revisions',
    'inbox_audit',
    'inbox_blocks',
    'inbox_commands',
    'inbox_conversations',
    'inbox_entries',
    'inbox_preferences',
    'inbox_read_states',
    'inquiries',
    'internal_assistant_actions',
    'lead_delivery_jobs',
    'lead_delivery_worker_state',
    'leads',
    'listing_arrival_guides',
    'listing_daily_views',
    'listing_edits',
    'listing_events',
    'listing_floor_plans',
    'listing_location_review_revisions',
    'listing_location_reviews',
    'listing_performance_entries',
    'listing_view_coverage',
    'listings',
    'network_audit',
    'network_blocks',
    'network_due_work_actions',
    'network_due_work_dispositions',
    'network_due_work_preferences',
    'network_group_actions',
    'network_group_comments',
    'network_group_invite_links',
    'network_group_media',
    'network_group_memberships',
    'network_group_posts',
    'network_groups',
    'network_history_share_actions',
    'network_history_shares',
    'network_maintenance_actions',
    'network_maintenance_occurrences',
    'network_maintenance_preferences',
    'network_maintenance_schedules',
    'network_media',
    'network_milestones',
    'network_post_comments',
    'network_posts',
    'network_project_comments',
    'network_project_members',
    'network_project_updates',
    'network_projects',
    'network_properties',
    'network_property_custody_actions',
    'network_property_custody_transfers',
    'network_service_actions',
    'network_service_conversation_messages',
    'network_service_favorites',
    'network_service_negotiation_messages',
    'network_service_preferences',
    'network_service_proposals',
    'network_service_recipients',
    'network_service_referral_events',
    'network_service_referrals',
    'network_service_requests',
    'network_service_reviews',
    'network_service_work',
    'network_service_work_actions',
    'pending_users',
    'professional_profile_revisions',
    'professional_profiles',
    'property_management_records',
    'property_management_revisions',
    'property_viewings',
    'research_workspaces',
    'saved_homes',
    'seller_valuation_comparables',
    'seller_valuation_follow_ups',
    'seller_valuation_intakes',
    'seller_valuation_workspaces',
    'settings',
    'social_network_profiles',
    'trade_contact_sources',
    'trade_contacts',
    'transaction_document_versions',
    'transaction_documents',
    'transaction_room_events',
    'transaction_room_grants',
    'transaction_room_milestones',
    'transaction_room_tasks',
    'transaction_rooms',
    'upgrade_requests',
    'users',
    'viewing_itineraries',
    'website_settings',
    'website_settings_revisions',
))
COLUMNS = {("users", "signup_interests"), ("pending_users", "signup_interests"), ("leads", "viewing_request")}
CHECKS = {"ck_users_signup_interests", "ck_pending_users_signup_interests", "ck_leads_viewing_request_object"}
SCHEMA = re.compile(r"signup_viewing_native_[a-f0-9]{32}\Z")


def check(value, label):
    if not value:
        raise AssertionError(label)


def sqlstate(error):
    return getattr(getattr(error, "orig", None), "sqlstate", None) or getattr(getattr(error, "orig", None), "pgcode", None)


def bounded_wait(predicate, label, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        # Polling alone never proves blocking; predicate must query pg_locks.
        Event().wait(0.025)
    raise AssertionError(label)


def source_guard(parent_root, migration_file):
    parent_root, migration_file = parent_root.resolve(strict=True), migration_file.resolve(strict=True)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(parent_root), *args], timeout=15).decode("utf-8").strip()
    check(git("rev-parse", "HEAD") == PARENT, "exact parent3ff checkout required")
    check(not git("status", "--porcelain"), "parent checkout must be clean")
    data = migration_file.read_bytes().replace(b"\r\n", b"\n")
    check(hashlib.sha256(data).hexdigest() == MIGRATION_SHA, "actual frozen3af migration required")
    ast.parse(data.decode("utf-8"))
    check(not any(name == "database" or name == "models" or name.startswith("models.") for name in sys.modules), "fresh process only")
    sys.path.insert(0, str(parent_root))
    # Parent metadata imports only; never import main, routes, app lifespan or services.
    os.environ.update(DATABASE_URL="sqlite+pysqlite:///:memory:", JWT_SECRET="synthetic-native-migration",
        GHL_ENABLED="false", GHL_API_KEY="", GHL_LOCATION_ID="", RESEND_API_KEY="",
        SUPABASE_URL="", SUPABASE_SERVICE_KEY="", PAYPAL_CLIENT_ID="", PAYPAL_CLIENT_SECRET="")
    import models
    # These two existing parent models are not registered by models/__init__.py.
    from models.trade_contact import TradeContact, TradeContactSource
    from database import Base
    check(set(Base.metadata.tables) == EXPECTED_PARENT_TABLES,
        "parent model inventory mismatch: expected108, observed" + str(len(Base.metadata.tables)))
    check(all(column not in Base.metadata.tables[table].c for table, column in COLUMNS), "new-model shortcut refused")
    spec = importlib.util.spec_from_file_location("synthetic_frozen_fb12", migration_file)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    check(migration.revision == REVISION and migration.down_revision == DOWN, "revision identity")
    return Base, migration


class Acceptance:
    def __init__(self, base, migration, url):
        from sqlalchemy import create_engine, text
        from sqlalchemy.engine import make_url
        self.sa_text = text
        target = make_url(url)
        check(target.get_backend_name() == "postgresql" and target.host in ("127.0.0.1", "localhost", "::1")
            and target.port == 55449 and target.database == "ildr_platform_test_20261025", "owned loopback test venue only")
        check(target.username == "postgres" and target.password is None and not target.query, "synthetic credentialless postgres URL without overrides only")
        nonce = os.environ.get("ILDR_SIGNUP_VIEWING_CI_NONCE", "")
        check(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and re.fullmatch(r"[a-f0-9]{32}", nonce), "nonce-bound GitHub-hosted lane only")
        self.url, self.base, self.migration, self.nonce = target, base, migration, nonce
        self.bootstrap = create_engine(target, isolation_level="READ COMMITTED", connect_args={"options":"-cstatement_timeout=15000 -clock_timeout=15000"})
        self.results = []
        with self.bootstrap.connect() as db:
            check(self.scalar(db, "SHOW server_version_num") == "170006", "exact disposable PG17.6 required")
            check(self.scalar(db, "SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()")
                == "ildr-signup-viewing-ci:migration7:" + nonce, "exact CI database nonce marker required")
            check(self.scalar(db, "SELECT count(*) FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname NOT IN ('public','information_schema')") == 0, "no prior owned/application schemas")
            check(self.scalar(db, "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'") == 0, "public relations empty")
            check(self.scalar(db, "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'") == 0, "public functions empty")
            check(self.scalar(db, "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname='public'") == 0, "public types empty")

    def scalar(self, db, sql, **params):
        return db.execute(self.sa_text(sql), params).scalar_one()

    @contextmanager
    def owned(self):
        from sqlalchemy import create_engine
        schema = "signup_viewing_native_" + uuid4().hex
        check(SCHEMA.fullmatch(schema), "owned schema name")
        with self.bootstrap.begin() as db:
            db.execute(self.sa_text('CREATE SCHEMA "' + schema + '"'))
        engine = create_engine(self.url, isolation_level="READ COMMITTED", pool_size=5, max_overflow=0,
            connect_args={"options":"-csearch_path=" + schema + " -cstatement_timeout=15000 -clock_timeout=15000"})
        try:
            self.base.metadata.create_all(engine)
            with engine.begin() as db:
                check(self.scalar(db, "SHOW transaction_isolation") == "read committed", "READ COMMITTED required")
                check(self.scalar(db, "SELECT current_schema()") == schema, "owned search_path")
                db.execute(self.sa_text("CREATE TABLE alembic_version(version_num varchar(32) PRIMARY KEY)"))
                db.execute(self.sa_text("INSERT INTO alembic_version VALUES (:revision)"), {"revision":DOWN})
                ids = {key:str(uuid4()) for key in ("user", "pending", "lead")}
                db.execute(self.sa_text("INSERT INTO users(id,email,display_name,email_verified) VALUES (:id,'native-user@example.test','Synthetic user',true)"), {"id":ids["user"]})
                db.execute(self.sa_text("INSERT INTO pending_users(id,email,password_hash,display_name,expires_at) VALUES (:id,'native-pending@example.test','synthetic','Synthetic pending',now()+interval '1 day')"), {"id":ids["pending"]})
                db.execute(self.sa_text("INSERT INTO leads(id,type,name,email) VALUES (:id,'property_inquiry','Synthetic lead','native-lead@example.test')"), {"id":ids["lead"]})
            yield schema, engine, ids
        finally:
            engine.dispose()
            # Fixed owned prefix and exact schema identifier; never public/live cleanup.
            check(SCHEMA.fullmatch(schema), "cleanup ownership")
            with self.bootstrap.begin() as db:
                db.execute(self.sa_text('DROP SCHEMA "' + schema + '" CASCADE'))
            with self.bootstrap.connect() as db:
                check(self.scalar(db,"SELECT count(*) FROM pg_namespace WHERE nspname=:schema",schema=schema)==0,"owned schema absence after cleanup")

    def apply(self, db, direction):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        check(self.scalar(db, "SHOW transaction_isolation") == "read committed", "migration isolation")
        context = MigrationContext.configure(db, opts={"transactional_ddl":True})
        # The caller's real transaction retains relation locks through revision DDL+commit.
        with Operations.context(context):
            getattr(self.migration, direction)()
        db.execute(self.sa_text("UPDATE alembic_version SET version_num=:revision"), {"revision":REVISION if direction == "upgrade" else DOWN})

    def columns(self, db, schema):
        return {(r[0],r[1]) for r in db.execute(self.sa_text("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema=:schema"), {"schema":schema})}

    def catalog(self, db, schema):
        # Compare these five bounded model-created catalog sets only; this is not
        # evidence of full role-grant/default-ACL/index-owner/function preservation.
        params = {"schema":schema}
        rows = {}
        queries = {
            "columns":"SELECT c.table_name,c.column_name,c.data_type,c.is_nullable,c.column_default FROM information_schema.columns c WHERE c.table_schema=:schema ORDER BY 1,2",
            "relations":"SELECT c.relname,c.relkind,c.relrowsecurity,c.relforcerowsecurity,c.relacl::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:schema ORDER BY 1",
            "constraints":"SELECT c.relname,p.conname,p.contype,pg_get_constraintdef(p.oid) FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:schema ORDER BY 1,2",
            "policies":"SELECT tablename,policyname,permissive,roles::text,cmd,qual,with_check FROM pg_policies WHERE schemaname=:schema ORDER BY 1,2",
            "triggers":"SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:schema AND NOT t.tgisinternal ORDER BY 1,2"}
        for key, sql in queries.items():
            values = [tuple(r) for r in db.execute(self.sa_text(sql), params)]
            if key == "columns":values=[r for r in values if (r[0],r[1]) not in COLUMNS]
            if key == "constraints":values=[r for r in values if r[1] not in CHECKS]
            rows[key] = values
        return rows

    def data(self, db):
        return {table:[tuple(r) for r in db.execute(self.sa_text("SELECT " + columns + " FROM " + table + " ORDER BY id"))]
            for table,columns in (("users","id,email,display_name,role,status,email_verified"), ("pending_users","id,email,password_hash,display_name,expires_at"), ("leads","id,type,name,email,status"))}

    def try_constraint(self, engine, sql, params, accepted):
        from sqlalchemy.exc import DBAPIError
        try:
            with engine.begin() as db:db.execute(self.sa_text(sql), params)
        except DBAPIError as error:
            check(not accepted and sqlstate(error) == "23514", "must fail native CHECK")
            return
        check(accepted, "invalid native value accepted")

    def lock_wait(self, schema, pid):
        with self.bootstrap.connect() as db:
            return bool(self.scalar(db, """SELECT EXISTS(SELECT FROM pg_locks l JOIN pg_class c ON c.oid=l.relation
                JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_stat_activity a ON a.pid=l.pid
                WHERE l.pid=:pid AND n.nspname=:schema AND c.relname IN ('leads','pending_users','users')
                AND NOT l.granted AND a.wait_event_type='Lock')""", schema=schema, pid=pid))

    def exclusive_all(self, schema, pid):
        with self.bootstrap.connect() as db:
            return self.scalar(db, """SELECT count(DISTINCT c.relname) FROM pg_locks l JOIN pg_class c ON c.oid=l.relation
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE l.pid=:pid AND n.nspname=:schema
                AND c.relname IN ('leads','pending_users','users') AND l.granted AND l.mode='AccessExclusiveLock'""", schema=schema,pid=pid) == 3

    def writer_sql(self, table):
        if table == "users":return "INSERT INTO users(id,email,display_name,email_verified,signup_interests) VALUES (:id,'race-user@example.test','Race user',true,'[\"seller\"]'::jsonb)"
        if table == "pending_users":return "INSERT INTO pending_users(id,email,password_hash,display_name,expires_at,signup_interests) VALUES (:id,'race-pending@example.test','synthetic','Race pending',now()+interval '1 day','[\"owner\"]'::jsonb)"
        check(table == "leads", "fixed writer table")
        return "INSERT INTO leads(id,type,name,viewing_request) VALUES (:id,'property_inquiry','Race lead','{\"contact_source\":\"guest\"}'::jsonb)"

    def basic(self):
        from sqlalchemy.exc import DBAPIError
        with self.owned() as (schema,engine,ids):
            with engine.begin() as db:
                check(self.scalar(db,"SELECT count(*) FROM information_schema.tables WHERE table_schema=:schema",schema=schema)==109,"parent109 tables including version")
                before, data = self.catalog(db,schema),self.data(db)
                self.apply(db,"upgrade")
                check(COLUMNS <= self.columns(db,schema),"three actual new columns")
                check(self.catalog(db,schema)==before and self.data(db)==data,"upgrade preserves five captured parent catalog sets and seeded data")
                check(self.scalar(db,"SELECT count(*) FROM users WHERE signup_interests='[]'::jsonb")==1,"user backfill default")
                check(self.scalar(db,"SELECT count(*) FROM pending_users WHERE signup_interests='[]'::jsonb")==1,"pending backfill default")
                check(self.scalar(db,"SELECT count(*) FROM leads WHERE viewing_request IS NULL")==1,"lead legacy null")
                check(self.scalar(db,"SELECT count(*) FROM pg_constraint p JOIN pg_namespace n ON n.oid=p.connamespace WHERE n.nspname=:schema AND p.conname IN ('ck_users_signup_interests','ck_pending_users_signup_interests','ck_leads_viewing_request_object')",schema=schema)==3,"actual native constraints")
            for table,key in (("users","user"),("pending_users","pending")):
                for value in ('["buyer","seller"]','["property_manager","investor"]'):
                    self.try_constraint(engine,"UPDATE " + table + " SET signup_interests=CAST(:value AS jsonb) WHERE id=:id",{"value":value,"id":ids[key]},True)
                for value in ('{}','null','["admin"]','[1]','["buyer","buyer","buyer","buyer","buyer","buyer","buyer","buyer","buyer"]'):
                    self.try_constraint(engine,"UPDATE " + table + " SET signup_interests=CAST(:value AS jsonb) WHERE id=:id",{"value":value,"id":ids[key]},False)
                with engine.begin() as db:db.execute(self.sa_text("UPDATE " + table + " SET signup_interests='[]'::jsonb"))
            for value in ('[]','"guest"','null'):
                self.try_constraint(engine,"UPDATE leads SET viewing_request=CAST(:value AS jsonb) WHERE id=:id",{"value":value,"id":ids["lead"]},False)
            self.try_constraint(engine,"UPDATE leads SET viewing_request=CAST(:value AS jsonb) WHERE id=:id",{"value":'{"contact_source":"guest"}',"id":ids["lead"]},True)
            # Every new column individually blocks destructive downgrade; rollback retains the revision.
            for table,key,column,value in (("users","user","signup_interests",'["buyer"]'),("pending_users","pending","signup_interests",'["owner"]'),("leads","lead","viewing_request",'{}')):
                with engine.begin() as db:
                    db.execute(self.sa_text("UPDATE users SET signup_interests='[]'::jsonb"));db.execute(self.sa_text("UPDATE pending_users SET signup_interests='[]'::jsonb"));db.execute(self.sa_text("UPDATE leads SET viewing_request=NULL"))
                    db.execute(self.sa_text("UPDATE " + table + " SET " + column + "=CAST(:value AS jsonb) WHERE id=:id"),{"value":value,"id":ids[key]})
                try:
                    with engine.begin() as db:self.apply(db,"downgrade")
                except RuntimeError as error:check(str(error)=="Retained onboarding or viewing-request data must not be discarded","real guard refusal")
                else:raise AssertionError("populated downgrade unexpectedly succeeded")
                with engine.connect() as db:
                    check(COLUMNS <= self.columns(db,schema),"refusal retains columns")
                    check(self.scalar(db,"SELECT version_num FROM alembic_version")==REVISION,"refusal retains version")
                    check(self.scalar(db,"SELECT " + column + "=CAST(:value AS jsonb) FROM " + table + " WHERE id=:id",value=value,id=ids[key]),"refusal retains exact data")
            with engine.begin() as db:
                db.execute(self.sa_text("UPDATE users SET signup_interests='[]'::jsonb"));db.execute(self.sa_text("UPDATE pending_users SET signup_interests='[]'::jsonb"));db.execute(self.sa_text("UPDATE leads SET viewing_request=NULL"))
                self.apply(db,"downgrade")
                check(not COLUMNS.intersection(self.columns(db,schema)),"empty downgrade removes additions")
                check(self.catalog(db,schema)==before and self.data(db)==data,"empty downgrade preserves five captured parent catalog sets and seeded data")
                check(self.scalar(db,"SELECT version_num FROM alembic_version")==DOWN,"version restored")
            self.results.append({"case":"native_upgrade_constraints_each_populated_guard_empty_downgrade","passed":True})

    def writer_first(self, table):
        from sqlalchemy import event
        with self.owned() as (schema,engine,ids):
            with engine.begin() as db:self.apply(db,"upgrade")
            trying, release = Event(), Event()
            migration_pid = {}
            with engine.connect() as writer:
                transaction = writer.begin()
                new_id = str(uuid4())
                writer.execute(self.sa_text(self.writer_sql(table)), {"id":new_id})
                check(transaction.is_active,"writer transaction held")
                def before_execute(db,cursor,statement,parameters,context,executemany):
                    if statement.strip() == LOCK:trying.set()
                def downgrade():
                    with engine.connect() as db:
                        with db.begin():
                            migration_pid["pid"]=self.scalar(db,"SELECT pg_backend_pid()")
                            event.listen(db,"before_cursor_execute",before_execute)
                            try:self.apply(db,"downgrade")
                            except RuntimeError as error:
                                check(str(error)=="Retained onboarding or viewing-request data must not be discarded","writer-first real guard")
                                raise
                    return "incorrect-success"
                with ThreadPoolExecutor(max_workers=1,thread_name_prefix="synthetic-downgrade") as pool:
                    future=pool.submit(downgrade)
                    try:
                        check(trying.wait(5),"migration reaches actual lock statement")
                        bounded_wait(lambda:self.lock_wait(schema,migration_pid["pid"]),"actual migration pg_locks wait")
                        check(not future.done(),"downgrade cannot pass held writer")
                        transaction.commit()
                        try:future.result(timeout=20)
                        except RuntimeError as error:check(str(error)=="Retained onboarding or viewing-request data must not be discarded","guard after committed writer")
                        else:raise AssertionError("writer-first downgrade lost retained data")
                    finally:
                        if transaction.is_active:transaction.rollback()
                        release.set()
                with engine.connect() as db:
                    check(COLUMNS <= self.columns(db,schema),"writer-first preserves all columns")
                    check(self.scalar(db,"SELECT version_num FROM alembic_version")==REVISION,"writer-first rollback keeps version")
                    check(self.scalar(db,"SELECT count(*) FROM " + table + " WHERE id=:id",id=new_id)==1,"committed writer row preserved")
                    column="viewing_request" if table=="leads" else "signup_interests"
                    check(self.scalar(db,"SELECT " + column + " IS NOT NULL FROM " + table + " WHERE id=:id",id=new_id),"retained payload preserved")
                self.results.append({"case":"writer_first_"+table,"passed":True,"real_ungranted_relation_lock":True,"guard_refused_after_writer_commit":True})

    def downgrade_first(self, table):
        from sqlalchemy import event
        from sqlalchemy.exc import DBAPIError
        with self.owned() as (schema,engine,ids):
            with engine.begin() as db:self.apply(db,"upgrade")
            locked, release, writer_ready = Event(),Event(),Event()
            pids = {}
            def after_execute(db,cursor,statement,parameters,context,executemany):
                if statement.strip()==LOCK:
                    locked.set()
                    check(release.wait(10),"bounded migration lock checkpoint release")
            def downgrade():
                with engine.begin() as db:
                    pids["migration"]=self.scalar(db,"SELECT pg_backend_pid()")
                    event.listen(db,"after_cursor_execute",after_execute)
                    # Executes actual frozen guard+DDL; hook observes only completed LOCK.
                    self.apply(db,"downgrade")
                return "committed"
            new_id = str(uuid4())
            def write():
                try:
                    with engine.begin() as db:
                        pids["writer"]=self.scalar(db,"SELECT pg_backend_pid()")
                        writer_ready.set()
                        db.execute(self.sa_text(self.writer_sql(table)), {"id":new_id})
                    return {"committed":True}
                except DBAPIError as error:
                    return {"committed":False,"sqlstate":sqlstate(error)}
            with ThreadPoolExecutor(max_workers=2,thread_name_prefix="synthetic-native-race") as pool:
                migration_future=pool.submit(downgrade)
                writer_future=None
                try:
                    check(locked.wait(5),"actual migration lock completed")
                    check(self.exclusive_all(schema,pids["migration"]),"all three actual AccessExclusive relation locks")
                    writer_future=pool.submit(write)
                    check(writer_ready.wait(5),"writer backend identified")
                    bounded_wait(lambda:self.lock_wait(schema,pids["writer"]),"actual writer pg_locks wait")
                    check(not writer_future.done(),"writer cannot pass migration locks")
                    release.set()
                    check(migration_future.result(timeout=20)=="committed","real empty guard+DDL transaction commits")
                    result=writer_future.result(timeout=20)
                    check(result=={"committed":False,"sqlstate":"42703"},"late writer safely rejects absent column and rolls back")
                finally:
                    release.set()
                    # Drain both bounded SQL/event workers before any owned schema cleanup.
                    for future in (migration_future,writer_future):
                        if future is not None:
                            try:future.result(timeout=20)
                            except Exception:pass
            with engine.connect() as db:
                check(not COLUMNS.intersection(self.columns(db,schema)),"downgrade-first columns removed")
                check(self.scalar(db,"SELECT version_num FROM alembic_version")==DOWN,"downgrade-first version restored")
                check(self.scalar(db,"SELECT count(*) FROM " + table + " WHERE id=:id",id=new_id)==0,"blocked late writer never commits row")
            self.results.append({"case":"downgrade_first_"+table,"passed":True,"three_real_exclusive_locks":True,"real_writer_lock_wait":True,"late_writer_sqlstate":"42703"})

    def run(self):
        try:
            self.basic()
            for table in ("users","pending_users","leads"):
                self.writer_first(table)
                self.downgrade_first(table)
            with self.bootstrap.connect() as db:
                check(self.scalar(db,"SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'signup_viewing_native_%'")==0,"all generated schemas absent")
            return {"passed":True,"case_count":len(self.results),"cases":self.results,
                "parent":PARENT,"migration_head":MIGRATION_HEAD,"migration_sha256":MIGRATION_SHA,
                "venue":"owned UUID schema in disposable loopback Postgres","isolation":"READ COMMITTED",
                "actual_migration_operations":True,"providers_called":False,"app_lifespan_loaded":False,
                "old_test_dispatch":False,"owned_schemas_cleaned":True,
                "catalog_scope":["columns_except3additions","relations","constraints_except3additions","policies","user_triggers"],
                "full_role_grants_default_acl_index_owner_function_proof":False}
        finally:self.bootstrap.dispose()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-root",type=Path,required=True)
    parser.add_argument("--migration-file",type=Path,required=True)
    args=parser.parse_args()
    try:
        base,migration=source_guard(args.parent_root,args.migration_file)
        url=os.environ.get("SEARCH_FILTER_TEST_DATABASE_URL","")
        check(bool(url),"explicit disposable loopback database URL required")
        result=Acceptance(base,migration,url).run()
    except Exception as error:
        # Finite, secret-free result. Stack/query/connection strings are not printed.
        result={"passed":False,"error_type":type(error).__name__,"sqlstate":sqlstate(error),
            "assertion":str(error)[:200] if isinstance(error,AssertionError) else None,
            "parent":PARENT,"migration_head":MIGRATION_HEAD,"providers_called":False}
    print(json.dumps(result,separators=(",",":"),default=str))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
