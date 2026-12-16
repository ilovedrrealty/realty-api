"""Private assistant journal; reconcile only exact known model-bootstrap shape."""
from alembic import op
import sqlalchemy as sa

revision = "f8b2d4e6a109"
down_revision = "f7a9c3e2d114"
branch_labels = None
depends_on = None

_TABLE_SQL = """CREATE TABLE internal_assistant_actions (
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
    )"""
_INDEX_SQL = """CREATE INDEX ix_assistant_actor_history ON internal_assistant_actions(actor_id,created_at,id)"""
_FUNCTION_SQL = """CREATE FUNCTION internal_assistant_guard_action() RETURNS trigger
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
        RETURN NEW; END $$"""
_TRIGGER_SQL = """CREATE TRIGGER internal_assistant_action_immutable BEFORE INSERT OR UPDATE OR DELETE ON internal_assistant_actions FOR EACH ROW EXECUTE FUNCTION internal_assistant_guard_action()"""

_FUNCTION_BODY = _FUNCTION_SQL.split("$$")[1]

_CHECKS = {
    "internal_assistant_actions_actor_role_check": "actor_role='admin'",
    "internal_assistant_actions_session_sha256_check": "session_sha256 ~ '^[a-f0-9]{64}$'",
    "internal_assistant_actions_intent_sha256_check": "intent_sha256 ~ '^[a-f0-9]{64}$'",
    "internal_assistant_actions_action_check": "action IN ('listing.create_draft','listing.edit','listing.archive')",
    "internal_assistant_actions_target_sha256_check": "target_sha256 ~ '^[a-f0-9]{64}$'",
    "internal_assistant_actions_payload_check": "jsonb_typeof(payload)='object' AND octet_length(payload::text)<=16384",
    "internal_assistant_actions_payload_sha256_check": "payload_sha256 ~ '^[a-f0-9]{64}$'",
    "internal_assistant_actions_preview_check": "jsonb_typeof(preview)='object' AND octet_length(preview::text)<=32768",
    "internal_assistant_actions_preview_sha256_check": "preview_sha256 ~ '^[a-f0-9]{64}$'",
    "internal_assistant_actions_state_check": "state IN ('pending','executed','refused','expired')",
    "internal_assistant_actions_result_check": "result IS NULL OR (jsonb_typeof(result)='object' AND octet_length(result::text)<=2048)",
    "ck_assistant_preview_ttl": "expires_at>created_at AND expires_at<=created_at+interval '10 minutes'",
    "ck_assistant_result": "(state='pending' AND result IS NULL AND executed_at IS NULL) OR (state='executed' AND result IS NOT NULL AND executed_at IS NOT NULL) OR (state IN ('refused','expired') AND result IS NOT NULL AND executed_at IS NULL)",
}
_COLUMNS = (
    ("id","uuid",True), ("actor_id","uuid",True), ("actor_role","text",True),
    ("session_sha256","text",True), ("request_id","uuid",True), ("intent_sha256","text",True),
    ("action","text",True), ("target_id","uuid",True), ("target_sha256","text",True),
    ("payload","jsonb",True), ("payload_sha256","text",True), ("preview","jsonb",True),
    ("preview_sha256","text",True), ("state","text",True), ("result","jsonb",False),
    ("created_at","timestamp with time zone",True), ("expires_at","timestamp with time zone",True),
    ("executed_at","timestamp with time zone",False),
)


def _require(value, component):
    if not value:
        raise RuntimeError("Incompatible assistant journal bootstrap: " + component)


def _existing_shape(db, oid):
    schema = db.execute(sa.text("SELECT current_schema()")).scalar_one()
    _require(schema is not None, "current_schema")
    quote = db.dialect.identifier_preparer.quote_identifier
    qualified = quote(schema) + '."internal_assistant_actions"'
    db.execute(sa.text("LOCK TABLE " + qualified + " IN ACCESS EXCLUSIVE MODE"))
    current = db.execute(sa.text("""SELECT to_regclass(:qualified)::oid,
        to_regclass('internal_assistant_actions')::oid"""), {"qualified": qualified}).one()
    _require(tuple(current) == (oid, oid), "relation_changed_before_lock")
    relation = db.execute(sa.text("""SELECT relkind,relpersistence,relnamespace=current_schema()::regnamespace,
        relispartition,relforcerowsecurity,EXISTS(SELECT FROM pg_inherits WHERE inhrelid=pg_class.oid OR inhparent=pg_class.oid)
        FROM pg_class WHERE oid=:oid"""), {"oid":oid}).one()
    _require(tuple(relation)==('r','p',True,False,False,False),"relation")
    columns = db.execute(sa.text("""SELECT a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
        pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE a.attrelid=:oid AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum"""),{"oid":oid}).all()
    _require([tuple(row) for row in columns]==[item+(None,'','') for item in _COLUMNS],"columns")
    rows = db.execute(sa.text("""SELECT conname,contype,conkey::int[],confrelid,confkey::int[],confupdtype,confdeltype,
        confmatchtype,condeferrable,condeferred,convalidated,connoinherit
        FROM pg_constraint WHERE conrelid=:oid ORDER BY conname"""),{"oid":oid}).mappings().all()
    base={row['conname']:row for row in rows if row['contype']!='c'}
    expected={'internal_assistant_actions_pkey':('p',[1]),'uq_assistant_actor_request':('u',[2,5]),
              'internal_assistant_actions_actor_id_fkey':('f',[2])}
    _require(set(base)==set(expected),"constraints")
    user_oid=db.execute(sa.text("SELECT to_regclass(quote_ident(current_schema())||'.users')::oid")).scalar_one()
    user_id=db.execute(sa.text("SELECT attnum FROM pg_attribute WHERE attrelid=:oid AND attname='id' AND NOT attisdropped"),{"oid":user_oid}).scalar_one()
    for name,(kind,keys) in expected.items():
        row=base[name]
        _require(row['contype']==kind and row['conkey']==keys and not row['condeferrable']
                 and not row['condeferred'] and row['convalidated'],"key")
        if kind=='f':
            _require(row['confrelid']==user_oid and row['confkey']==[user_id] and row['confupdtype']=='a'
                     and row['confdeltype']=='r' and row['confmatchtype']=='s',"foreign_key")
    checks={row['conname']:row for row in rows if row['contype']=='c'}
    _require(not checks or set(checks)==set(_CHECKS),"check_names")
    for name,row in checks.items():
        _require(row['convalidated'] and not row['connoinherit'],"check_state")
        # Parse both expressions against the same attribute numbers. This avoids
        # accepting an arbitrary constraint solely because its name was reused.
        db.execute(sa.text("ALTER TABLE internal_assistant_actions ADD CONSTRAINT _ildr_expected_assistant_check CHECK ("+_CHECKS[name]+") NOT VALID"))
        expressions=db.execute(sa.text("""SELECT conname,pg_get_expr(conbin,conrelid) FROM pg_constraint
            WHERE conrelid=:oid AND conname IN (:actual,'_ildr_expected_assistant_check')"""),{"oid":oid,"actual":name}).all()
        parsed=dict(expressions)
        matches=parsed[name]==parsed['_ildr_expected_assistant_check']
        db.execute(sa.text("ALTER TABLE internal_assistant_actions DROP CONSTRAINT _ildr_expected_assistant_check"))
        _require(matches,"check_expression")
    index_rows=db.execute(sa.text("""SELECT c.relname,i.indisunique,i.indisprimary,i.indisexclusion,i.indimmediate,
        i.indisvalid,i.indisready,i.indislive,i.indnkeyatts,i.indnatts,i.indkey::text,i.indoption::text,
        i.indcollation::text,i.indnullsnotdistinct,pg_get_expr(i.indexprs,i.indrelid),pg_get_expr(i.indpred,i.indrelid),am.amname,
        ARRAY(SELECT o.opcname FROM unnest(i.indclass) WITH ORDINALITY q(opclass,position)
              JOIN pg_opclass o ON o.oid=q.opclass ORDER BY q.position)
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid JOIN pg_am am ON am.oid=c.relam
        WHERE i.indrelid=:oid ORDER BY c.relname"""),{"oid":oid}).all()
    indexes={row[0]:tuple(row[1:]) for row in index_rows}
    signatures={
        'internal_assistant_actions_pkey':(True,True,False,True,True,True,True,1,1,'1','0','0',False,None,None,'btree',['uuid_ops']),
        'uq_assistant_actor_request':(True,False,False,True,True,True,True,2,2,'2 5','0 0','0 0',False,None,None,'btree',['uuid_ops','uuid_ops']),
        'ix_assistant_actor_history':(False,False,False,True,True,True,True,3,3,'2 16 1','0 0 0','0 0 0',False,None,None,'btree',['uuid_ops','timestamptz_ops','uuid_ops']),
    }
    history='ix_assistant_actor_history' in indexes
    _require(set(indexes)==set(signatures) if history else set(indexes)==set(signatures)-{'ix_assistant_actor_history'},"index_names")
    _require(all(indexes[name]==signatures[name] for name in indexes),"index_shape")
    functions=db.execute(sa.text("""SELECT p.oid,p.prosrc,p.pronargs,p.prorettype='trigger'::regtype,p.proretset,p.provolatile,
        p.proisstrict,p.prosecdef,p.proleakproof,p.proparallel,p.prokind,p.provariadic,p.proconfig,l.lanname
        FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        WHERE p.pronamespace=current_schema()::regnamespace AND p.proname='internal_assistant_guard_action'""")).all()
    _require(len(functions)<=1,"function_overloads")
    function_oid=None
    if functions:
        row=functions[0];function_oid=row[0]
        _require(tuple(row[1:12])==(_FUNCTION_BODY,0,True,False,'v',False,False,False,'u','f',0)
                 and row[13]=='plpgsql' and row[12] is not None
                 and [value.replace(' ','') for value in row[12]]==['search_path=pg_catalog,public'],"function_shape")
    triggers=db.execute(sa.text("""SELECT tgname,tgtype,tgenabled,tgfoid,tgnargs,tgargs,tgattr::text,
        pg_get_expr(tgqual,tgrelid),tgdeferrable,tginitdeferred,tgoldtable,tgnewtable
        FROM pg_trigger WHERE tgrelid=:oid AND NOT tgisinternal ORDER BY tgname"""),{"oid":oid}).all()
    _require(len(triggers)<=1,"triggers")
    if triggers:
        t=triggers[0]
        _require(tuple(t[:5])==('internal_assistant_action_immutable',31,'O',function_oid,0)
                 and bytes(t[5])==b'' and tuple(t[6:])==('',None,False,False,None,None),"trigger_shape")
    _require(db.execute(sa.text("SELECT count(*) FROM pg_policy WHERE polrelid=:oid"),{"oid":oid}).scalar_one()==0,"policies")
    state=bool(checks),history,bool(functions),bool(triggers)
    _require(state in {(False,False,False,False),(True,True,True,True)},"partial_shape")
    return 'canonical' if all(state) else 'bootstrap'


def upgrade():
    db=op.get_bind()
    oid=db.execute(sa.text("SELECT to_regclass('internal_assistant_actions')::oid")).scalar_one()
    if oid is None:
        op.execute(_TABLE_SQL)
        state='absent'
    else:
        state=_existing_shape(db,oid)
    if state=='bootstrap':
        for name,expression in _CHECKS.items():
            op.execute('ALTER TABLE internal_assistant_actions ADD CONSTRAINT '+name+' CHECK ('+expression+')')
    if state!='canonical':
        op.execute(_INDEX_SQL)
        op.execute(_FUNCTION_SQL)
        op.execute(_TRIGGER_SQL)
    op.execute("ALTER TABLE internal_assistant_actions ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON internal_assistant_actions FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION internal_assistant_guard_action() FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"DO $$ BEGIN IF EXISTS(SELECT FROM pg_roles WHERE rolname='{role}') THEN REVOKE ALL ON internal_assistant_actions FROM {role}; REVOKE ALL ON FUNCTION internal_assistant_guard_action() FROM {role}; END IF; END $$")


def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS(SELECT FROM internal_assistant_actions) THEN RAISE EXCEPTION USING ERRCODE='23000',MESSAGE='Assistant history requires retained schema'; END IF; END $$")
    op.execute("DROP TABLE internal_assistant_actions")
    op.execute("DROP FUNCTION internal_assistant_guard_action()")
