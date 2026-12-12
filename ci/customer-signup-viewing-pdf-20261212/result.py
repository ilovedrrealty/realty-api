"""Finite actual process/result validation; never equate mocks with backend proof."""
import json
from pathlib import Path
import re
import sys

phase, log, state, native, uid, network = sys.argv[1:7]
assert len(sys.argv) == 7
assert phase in ('install', 'node20', 'landing-tsc', 'dashboard-tsc', 'landing-build', 'dashboard-build', 'browser', 'fixture', 'unit14', 'migration7')
raw = Path(log).read_bytes()
assert len(raw) <= 4 * 1024 * 1024
text = raw.decode('utf-8', errors='strict')
for line in text.splitlines():
    if line.startswith('CUSTOMER_NATIVE_FAILURE '):
        failed = json.loads(line.removeprefix('CUSTOMER_NATIVE_FAILURE '))
        diagnostics = failed.get('diagnostics', [])
        assert isinstance(diagnostics, list) and len(diagnostics) <= 24
        for row in diagnostics:
            assert set(row) == {'test','error_type','frame_file','frame_line'}
            assert re.fullmatch(r'(?:SignupInterestInputTests|SignupViewingRequestTests|framework)\.[a-zA-Z_0-9]{1,180}', row['test'])
            assert re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,79}', row['error_type'])
            assert row['frame_file'] is None or re.fullmatch(r'test_[a-zA-Z_0-9]{1,100}\.py', row['frame_file'])
            assert row['frame_line'] is None or type(row['frame_line']) is int and 1 <= row['frame_line'] <= 10000
        print('CUSTOMER_NATIVE_FINITE_DIAGNOSTICS ' + json.dumps({'phase': phase, 'cases': diagnostics}, separators=(',', ':')))
        raise SystemExit(1)
    if line.startswith('CUSTOMER_BROWSER_FAILURE '):
        failed = json.loads(line.removeprefix('CUSTOMER_BROWSER_FAILURE '))
        assert re.fullmatch(r'[a-z_]{1,80}', failed['stage']) and re.fullmatch(r'[A-Z_0-9]{1,100}', failed['reason'])
        print('CUSTOMER_BROWSER_FINITE_DIAGNOSTIC ' + json.dumps({'stage':failed['stage'],'reason':failed['reason']},separators=(',',':')))
        raise SystemExit(1)
assert native == '0'
value = json.loads(Path(state).read_bytes())
assert value['state']['ExitCode'] == 0 and not value['state']['Running'] and not value['state']['OOMKilled'] and not value['state']['Error']
assert value['read_only'] is True and value['swap'] == value['memory'] and value['network'] == network and value['user'] == uid
assert value['cap_drop'] == ['ALL'] and 'no-new-privileges:true' in value['security'] and value['pids'] in (192, 256) and value['nano_cpus'] == 2000000000
expected_memory = 1536 * 1024 * 1024 if phase in ('unit14', 'migration7') else 2 * 1024**3 if phase == 'browser' else 192 * 1024**2 if phase == 'fixture' else 8 * 1024**3
assert value['memory'] == expected_memory and value['pids'] == (192 if phase in ('unit14', 'migration7') else 256)
assert not any(token in text for token in ('CUSTOMER_NATIVE_FAILURE', 'CUSTOMER_BROWSER_FAILURE', 'CUSTOMER_FIXTURE_FAILURE'))
if phase == 'node20':
    assert '# tests 20' in text and '# pass 20' in text and '# fail 0' in text and '# skipped 0' in text
elif phase == 'browser':
    rows = [line.removeprefix('CUSTOMER_BROWSER_RESULT ') for line in text.splitlines() if line.startswith('CUSTOMER_BROWSER_RESULT ')]
    assert len(rows) == 1
    result = json.loads(rows[0])
    assert result['status'] == 'PASS' and result['locales'] == 2 and len(result['journeys']) == 12 and len(result['geometries']) == 6
    assert len(result['fault_cases']) == 8 and len(result['pdfs']) == 12 and all(row['pages'] >= 1 and row['canonical_link'] and row['all_page_geometry_and_text_bounds'] for row in result['pdfs'])
    assert all(result[name] == 0 for name in ('unexpected_requests', 'external_writes', 'unexpected_owned_writes', 'page_errors', 'remaining_contexts', 'real_provider_calls'))
    assert result['contexts'] == result['closed_contexts'] == 12 and result['native_backend_connected'] is False and result['visual_review_pending'] is True
elif phase == 'fixture':
    rows = [line.removeprefix('CUSTOMER_FIXTURE_RESULT ') for line in text.splitlines() if line.startswith('CUSTOMER_FIXTURE_RESULT ')]
    assert len(rows) == 1
    result = json.loads(rows[0]); assert result['status'] == 'PASS' and result['refused'] == result['malformed'] == 0 and result['held'] is False
elif phase == 'unit14':
    rows = [line.removeprefix('CUSTOMER_NATIVE_RESULT ') for line in text.splitlines() if line.startswith('CUSTOMER_NATIVE_RESULT ')]
    assert len(rows) == 1
    result = json.loads(rows[0]); assert result['status'] == 'PASS' and result['tests'] == 14 and result['skips'] == result['errors'] == result['failures'] == result['refused_transport'] == 0 and result['fixture_schemas_absent']
elif phase == 'migration7':
    rows = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
    assert len(rows) == 1
    result = rows[0]; assert result['passed'] and result['case_count'] == 7 and result['owned_schemas_cleaned'] and all(row['passed'] for row in result['cases'])
    assert result['actual_migration_operations'] and result['isolation'] == 'READ COMMITTED'
    assert all(not result[name] for name in ('providers_called', 'app_lifespan_loaded', 'old_test_dispatch'))
elif phase in ('landing-build', 'dashboard-build'):
    assert 'error TS' not in text and 'Build failed' not in text and 'Failed to compile' not in text
print('CUSTOMER_PROCESS ' + json.dumps({'phase': phase, 'native_exit': 0, 'stopped': True, 'oom': False,
    'network': network, 'memory': value['memory'], 'finite_result_accepted': True}, separators=(',', ':')))
