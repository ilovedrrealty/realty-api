"""Single hosted invocation:29 finite synthetic tests; no production capabilities."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import unittest
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
EXPECTED_SOURCE={
    "models/newsletter.py":"d6df6bd01abd23ff1b718af4f79dfcc3bd513163",
    "routes/newsletter.py":"136d3881f97dc8942f0ee71ebfa174d49f8b3d31",
    "services/newsletter.py":"1a94db5c165c0252068e977f269889c5eb503168",
    "alembic/versions/e6aa7d97d516_private_newsletter_subscriptions.py":"e0f03573ed175706f2849795baafb0b938ac15a1",
    "models/__init__.py":"0553e8eb82c1ddc1aa4ad7ac8acf3fabd2c306fe",
    "main.py":"2a31b463c1158e3e8c6250b3713ff3aa338b36f3",
    "config.py":"8a3f8ad13f34c953f27e834419493dac97984f94",
    "tests/test_newsletter.py":"6f9ad8ee1bcd0f68c91386c62dc4c004ac9c23a1",
    "NEWSLETTER.md":"d2969c0c65e503a0297e7d0c0835778b7dac494b",
    "alembic/versions/f8b2d4e6a109_private_internal_assistant_actions.py":"135b548c866a9d55c02204b6f6fe4e5f25cf1c19",
    "alembic/versions/fb12c7d8e111_signup_interests_and_viewing_requests.py":"8c9bbbbce927a1721a6f7a69ebcd918537d7de8c",
    "alembic/versions/a3c6e9f214b8_private_lead_contact_activity.py":"2186c93babd688ffdc74aa5597ed5409e3f3344d",
    "ci/newsletter-lifecycle-20261215/test_bootstrap_assistant.py":"f55127a4dd707e07271646db9f741be376c328a7",
    "ci/newsletter-lifecycle-20261215/test_bootstrap_signup.py":"7d8c5b35eceed95909025b6b01a42fd3507f1bf9",
    "ci/newsletter-lifecycle-20261215/test_bootstrap_contact.py":"cf97eb1c1f68e797fdcfaac90d2f7557045b809a",
}
assert sys.platform=="linux" and sys.flags.isolated and sys.dont_write_bytecode
assert not (ROOT/".env").exists()
commit=os.environ["CANDIDATE_COMMIT"]
assert re.fullmatch(r"[0-9a-f]{40}",commit)
assert os.environ["GITHUB_REPOSITORY"]=="ilovedrrealty/realty-api"
assert os.environ["GITHUB_REF"]=="refs/heads/codex/newsletter-lifecycle-port-20261215"
assert os.environ["GITHUB_EVENT_NAME"]=="push" and os.environ["GITHUB_RUN_ATTEMPT"]=="1"
assert subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()==commit
assert not subprocess.check_output(["git","status","--porcelain"],cwd=ROOT,text=True).strip()
for name,blob in EXPECTED_SOURCE.items():
    assert subprocess.check_output(["git","hash-object","--path",name,name],cwd=ROOT,text=True).strip()==blob,name
for name in ("GHL_ENABLED","CUSTOMER_MESSAGES_ENABLED","LEAD_DELIVERY_ENABLED","NEWSLETTER_INTAKE_ENABLED",
             "NEWSLETTER_CONFIRMATION_DELIVERY_ENABLED","PUBLIC_ASSISTANT_ENABLED","INTERNAL_ASSISTANT_ENABLED",
             "INTERNAL_ASSISTANT_ACTIONS_ENABLED","PUBLIC_ASSISTANT_CONTACTS_ENABLED"):
    assert os.environ[name]=="false",name
for name in ("RESEND_API_KEY","GHL_API_KEY","GHL_LOCATION_ID","SUPABASE_URL","SUPABASE_SERVICE_KEY",
             "PAYPAL_CLIENT_ID","PAYPAL_CLIENT_SECRET","PUBLIC_ASSISTANT_GATEWAY_KEY"):
    assert os.environ[name]=="",name
assert os.environ["NEWSLETTER_NATIVE_TESTS"]=="owned-loopback-only"
assert os.environ["DATABASE_URL"]=="sqlite+pysqlite:///:memory:"
sys.path.insert(0,str(ROOT))

# Libpq is limited by the exact validated PG URL below. Every Python network
# attempt is refused before DNS/connect; the wire adapter uses MockTransport only.
denied_network=[]
def audit(event,args):
    if event in {"socket.connect","socket.getaddrinfo","socket.sendto"}:
        denied_network.append(event)
        raise AssertionError("Real Python network transport is forbidden in this lane")
sys.addaudithook(audit)

from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
url=make_url(os.environ["SEARCH_FILTER_TEST_DATABASE_URL"])
assert url.get_backend_name()=="postgresql" and url.host=="127.0.0.1" and url.port==55451
assert url.database=="ildr_newsletter_test" and url.username=="newsletter_ci"
engine=create_engine(url)
owned=text("SELECT count(*) FROM pg_namespace WHERE nspname ~ '^newsletter_(test|model|fresh|forward|assistant)_[0-9a-f]{32}$'")
roles=("anon","authenticated","service_role")
nonce="newsletter-ci-"+uuid4().hex
created=[];result=None;schema_module=None;remaining=None;same_start=False;roles_restored=False;cleanup_ok=False
bootstrap_case_groups=[]
with engine.connect() as db:
    assert db.execute(text("SHOW server_version_num")).scalar_one()=="170006"
    assert db.execute(text("SELECT current_database()")).scalar_one()=="ildr_newsletter_test"
    assert db.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname='public'")).scalar_one()==0
    assert db.execute(owned).scalar_one()==0
    before_roles=db.execute(text("SELECT rolname FROM pg_roles ORDER BY rolname")).scalars().all()
    assert not set(roles)&set(before_roles),"Do not take over existing data-API roles"
    started=db.execute(text("SELECT pg_postmaster_start_time()")).scalar_one()
try:
    with engine.begin() as db:
        for role in roles:
            db.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS'))
            db.execute(text(f"COMMENT ON ROLE \"{role}\" IS '{nonce}'"))
            created.append(role)
    suite=unittest.defaultTestLoader.discover(str(ROOT/"tests"),pattern="test_newsletter.py")
    assert suite.countTestCases()==17,"Exactly17 frozen actual-service cases required"
    spec=importlib.util.spec_from_file_location("newsletter_schema_acceptance",Path(__file__).with_name("schema_acceptance.py"))
    schema_module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=schema_module;spec.loader.exec_module(schema_module)
    extra=unittest.defaultTestLoader.loadTestsFromTestCase(schema_module.NewsletterSchemaAcceptance)
    assert extra.countTestCases()==3
    suite.addTests(extra);assert suite.countTestCases()==20
    for filename,classname in (
        ("test_bootstrap_assistant.py","AssistantBootstrapTests"),
        ("test_bootstrap_signup.py","SignupBootstrapCompatibility"),
        ("test_bootstrap_contact.py","ContactBootstrapAcceptance"),
    ):
        spec=importlib.util.spec_from_file_location("newsletter_owned_"+filename[:-3],Path(__file__).with_name(filename))
        module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
        cases=unittest.defaultTestLoader.loadTestsFromTestCase(getattr(module,classname))
        assert cases.countTestCases()==3,"Exactly3 frozen bootstrap cases required per class"
        bootstrap_case_groups.append({"module":filename,"class":classname,"discovered_cases":cases.countTestCases()})
        suite.addTests(cases)
    assert len(bootstrap_case_groups)==3 and suite.countTestCases()==29
    assert "main" not in sys.modules
    result=unittest.TextTestRunner(stream=sys.stdout,verbosity=2).run(suite)
finally:
    with engine.begin() as db:
        remaining=db.execute(owned).scalar_one()
        public_tables_remaining=db.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname='public'")).scalar_one()
        same_start=db.execute(text("SELECT pg_postmaster_start_time()")).scalar_one()==started
        # Refuse role deletion unless all nonce-owned schemas are gone and the
        # fixed roles still carry this invocation's ownership comment.
        if remaining==0:
            for role in reversed(created):
                assert db.execute(text("SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=:role"),{"role":role}).scalar_one()==nonce
                db.execute(text(f'DROP ROLE "{role}"'))
        after_roles=db.execute(text("SELECT rolname FROM pg_roles ORDER BY rolname")).scalars().all()
        roles_restored=before_roles==after_roles
    engine.dispose()
    cleanup_ok=remaining==0 and public_tables_remaining==0 and same_start and roles_restored
    print("NEWSLETTER_OWNED_CLEANUP "+json.dumps({"owned_schemas_remaining":remaining,"same_postmaster_start":same_start,
        "role_inventory_restored":roles_restored,"public_tables_remaining":public_tables_remaining,
        "created_roles_removed":len(created) if roles_restored else None},sort_keys=True))
accepted=(result is not None and result.testsRun==29 and result.wasSuccessful() and not result.skipped
    and not result.failures and not result.errors and cleanup_ok and not denied_network and "main" not in sys.modules
    and schema_module is not None and len(schema_module.REPORTS)==3 and len(bootstrap_case_groups)==3)
report={"status":"PASS" if accepted else "FAIL","commit":commit,"run":os.environ["GITHUB_RUN_ID"],
    "tests":result.testsRun if result else None,"skipped":len(result.skipped) if result else None,
    "failures":len(result.failures) if result else None,"errors":len(result.errors) if result else None,
    "expected_tests":29,"frozen_service_cases":17,"additional_acceptance_cases":3,
    "expected_bootstrap_compatibility_cases":9,"bootstrap_case_groups":bootstrap_case_groups,"postgres_version_num":170006,
    "same_postmaster_start":same_start,"owned_schemas_remaining":remaining,"public_tables_remaining":public_tables_remaining,
    "role_inventory_restored":roles_restored,
    "main_imported":"main" in sys.modules,"python_network_attempts":len(denied_network),"production_database":False,
    "real_provider_calls":0,"newsletter_source_flags_default_off":True,
    "schema_checks":schema_module.REPORTS if schema_module else [],
    "live_catalog_and_encrypted_recovery_proven":False,"weekly_admin_delivery_complete":False}
destination=Path(os.environ["NEWSLETTER_RESULT_PATH"])
assert destination.is_absolute() and destination.parent.is_dir() and not destination.exists()
with destination.open("x",encoding="utf-8") as stream:json.dump(report,stream,indent=2,sort_keys=True);stream.write("\n")
print("NEWSLETTER_NATIVE_RESULT "+json.dumps(report,sort_keys=True))
raise SystemExit(0 if accepted else 1)
