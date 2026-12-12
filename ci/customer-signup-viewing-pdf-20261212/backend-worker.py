"""Only new 14 native signup/viewing definitions against one owned PG fixture.

No production main/lifespan, HTTP server, provider or old TestCase discovery.
The parent runner owns the marked database and checks removal separately.
"""
import ast
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import sys
import traceback
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PLAN = json.loads((HERE / 'PLAN.json').read_bytes())
NAME = 'ildr_platform_test_20261025'
URL = 'postgresql+psycopg2://postgres@127.0.0.1:55449/' + NAME
COUNTS = {'pg_connects': 0, 'socket_connects': 0, 'refused_transport': 0}
DIAGNOSTICS = []
REPORT_BUDGET = 96 * 1024


def emit_failure_report(report):
    """Bound actual synthetic unit/import error context before outer cleanup."""
    global REPORT_BUDGET
    if REPORT_BUDGET <= 1024:
        return
    clean = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', report)
    clean = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', '', clean)
    limit = min(48 * 1024, (REPORT_BUDGET - 512) // 2)
    tail = clean.encode('utf-8', errors='replace')[-limit:].decode('utf-8', errors='ignore')
    # JSON escapes every embedded newline/control; no report text becomes a
    # standalone GitHub workflow command. The parent parser adds its own prefix.
    line = 'CUSTOMER_NATIVE_SYNTHETIC_REPORT ' + json.dumps({'mode':'unit14', 'error_report_tail':tail},
        ensure_ascii=False, separators=(',', ':')) + '\n'
    size = len(line.encode('utf-8'))
    assert size <= REPORT_BUDGET
    REPORT_BUDGET -= size
    print(line, end='', flush=True)


class FiniteResult(unittest.TextTestResult):
    def record(self, test, error):
        case = getattr(test, 'test_case', test)
        method = type(case).__name__ + '.' + getattr(case, '_testMethodName', '')
        if method not in PLAN['backend_tests']:
            method = next((name + '.fixture_setup_or_cleanup' for name in ('SignupInterestInputTests', 'SignupViewingRequestTests')
                if name in test.id()), 'framework.fixture_setup_or_cleanup')
        frames = [item for item in traceback.extract_tb(error[2]) if item.filename.startswith('/application/tests/')]
        frame = frames[-1] if frames else None
        error_type = error[0].__name__
        assert re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,79}', error_type)
        assert len(DIAGNOSTICS) < 24
        DIAGNOSTICS.append({'test': method, 'error_type': error_type,
            'frame_file': Path(frame.filename).name if frame else None, 'frame_line': frame.lineno if frame else None})

    def addFailure(self, test, error):
        self.record(test, error); super().addFailure(test, error)

    def addError(self, test, error):
        self.record(test, error); super().addError(test, error)

    def addSubTest(self, test, subtest, error):
        if error is not None:
            self.record(test, error)
        super().addSubTest(test, subtest, error)


def check(value):
    if not value:
        raise RuntimeError('owned_signup_viewing_refused')


def main():
    check(sys.platform == 'linux' and os.environ.get('GITHUB_ACTIONS') == 'true')
    check(os.environ.get('GITHUB_REPOSITORY') == 'ilovedrrealty/realty-api')
    nonce = os.environ.get('ILDR_BROWSER_CI_NONCE', '')
    check(re.fullmatch(r'[a-f0-9]{32}', nonce))
    import psycopg2
    from psycopg2.extensions import parse_dsn
    actual_connect = psycopg2.connect
    actual_socket = socket.socket.connect
    actual_connect_ex = socket.socket.connect_ex
    actual_resolve = socket.getaddrinfo
    actual_connection = socket.create_connection

    def allowed(address):
        check(isinstance(address, tuple) and len(address) == 2)
        if address[0] not in ('127.0.0.1', 'localhost') or address[1] != 55449:
            COUNTS['refused_transport'] += 1
            raise RuntimeError('external_transport_refused')

    def pg(*args, **kwargs):
        dsn = parse_dsn(args[0]) if args and args[0] else {}
        dsn.update(kwargs)
        check(dsn.get('host') in ('127.0.0.1', 'localhost'))
        check(str(dsn.get('port')) == '55449' and dsn.get('dbname') == NAME)
        check(dsn.get('user') == 'postgres' and not dsn.get('password'))
        check(not set(dsn) & {'service', 'hostaddr', 'passfile'})
        COUNTS['pg_connects'] += 1
        check(COUNTS['pg_connects'] <= 300)
        return actual_connect(*args, **kwargs)

    def connect(client, address):
        allowed(address); COUNTS['socket_connects'] += 1
        return actual_socket(client, address)

    def connect_ex(client, address):
        allowed(address); COUNTS['socket_connects'] += 1
        return actual_connect_ex(client, address)

    def connection(address, *args, **kwargs):
        allowed(address)
        return actual_connection(address, *args, **kwargs)

    def resolve(host, port, *args, **kwargs):
        allowed((host, port))
        return actual_resolve(host, port, *args, **kwargs)

    with ExitStack() as guards:
        for target, name, value in ((psycopg2, 'connect', pg), (socket.socket, 'connect', connect),
                (socket.socket, 'connect_ex', connect_ex), (socket, 'create_connection', connection),
                (socket, 'getaddrinfo', resolve)):
            guards.enter_context(patch.object(target, name, value))
        with psycopg2.connect(host='127.0.0.1', port=55449, dbname=NAME, user='postgres', connect_timeout=4) as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT current_database(), current_setting('server_version_num')::int, shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()")
                check(cursor.fetchone() == (NAME, 170006, 'ildr-signup-viewing-ci:unit14:' + nonce))
                cursor.execute("SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') AND nspname NOT LIKE 'pg_%'")
                check(cursor.fetchone() == (0,))
        os.environ.update(SEARCH_FILTER_TEST_DATABASE_URL=URL, DATABASE_URL='sqlite+pysqlite:///:memory:',
            JWT_SECRET='synthetic-signup-viewing-ci-secret', GHL_API_KEY='', GHL_SYNC_ENABLED='false',
            RESEND_API_KEY='', SUPABASE_URL='', SUPABASE_KEY='', PAYPAL_CLIENT_ID='', PAYPAL_CLIENT_SECRET='')
        root = Path('/application')
        path = root / 'tests/test_signup_interests_viewing_requests.py'
        definitions = [node.name + '.' + member.name for node in ast.parse(path.read_bytes()).body
            if isinstance(node, ast.ClassDef) for member in node.body
            if isinstance(member, ast.FunctionDef) and member.name.startswith('test_')]
        check(definitions == PLAN['backend_tests'] and len(definitions) == 14)
        sys.path.insert(0, str(root)); os.chdir(root)
        spec = importlib.util.spec_from_file_location('focused_signup_viewing_current', path)
        module = importlib.util.module_from_spec(spec)
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            spec.loader.exec_module(module)
            check('main' not in sys.modules)
            suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(getattr(module, class_name))
                for class_name in ('SignupInterestInputTests', 'SignupViewingRequestTests'))
            check(suite.countTestCases() == 14)
            result = unittest.TextTestRunner(stream=stream, verbosity=0, resultclass=FiniteResult).run(suite)
        if (result.testsRun != 14 or not result.wasSuccessful() or result.skipped or result.unexpectedSuccesses
                or len(stream.getvalue().encode()) > 2 * 1024 * 1024):
            emit_failure_report(stream.getvalue())
        check(len(stream.getvalue().encode()) <= 2 * 1024 * 1024)
        check(result.testsRun == 14 and result.wasSuccessful() and not result.skipped and not result.unexpectedSuccesses)
        check('main' not in sys.modules)
        check(COUNTS['pg_connects'] >= 3 and COUNTS['refused_transport'] == 0)
        with psycopg2.connect(host='127.0.0.1', port=55449, dbname=NAME, user='postgres', connect_timeout=4) as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') AND nspname NOT LIKE 'pg_%'")
                check(cursor.fetchone() == (0,))
                cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'")
                check(cursor.fetchone() == (0,))
    print('CUSTOMER_NATIVE_RESULT ' + json.dumps({'mode': 'unit14', 'status': 'PASS', 'tests': 14,
        'skips': 0, 'failures': 0, 'errors': 0, 'fixture_schemas_absent': True,
        'inprocess_real_router_jwt_pg': True, 'main_lifespan': False, 'real_provider': False,
        **COUNTS}, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    try:
        main()
    except BaseException as error:
        emit_failure_report(traceback.format_exc())
        print('CUSTOMER_NATIVE_FAILURE ' + json.dumps({'mode': 'unit14', 'reason': type(error).__name__,
            'counts': COUNTS, 'diagnostics': DIAGNOSTICS}, separators=(',', ':')), flush=True)
        raise SystemExit(1)
