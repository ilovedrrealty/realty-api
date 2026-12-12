"""Finite actual process/result validation; never equate mocks with backend proof."""
import json
from pathlib import Path
import re
import sys

phase, log, state, native, uid, network = sys.argv[1:7]
assert len(sys.argv) == 7
assert phase in ('install', 'node20', 'landing-tsc', 'dashboard-tsc', 'landing-build', 'dashboard-build', 'browser', 'fixture', 'unit14', 'migration7')
raw = Path(log).read_bytes()


def observer(value):
    assert set(value) == {'armed','paused_count','resume_attempts','truncated','mapping_truncated','command_failed','stop_complete','detached','events'}
    assert len(json.dumps(value,separators=(',',':')).encode()) <= 12288
    assert all(type(value[k]) is bool for k in ('armed','truncated','mapping_truncated','command_failed','stop_complete','detached'))
    assert value['armed'] is False and value['stop_complete'] is True and value['detached'] is True and value['command_failed'] is False
    assert all(type(value[k]) is int and 0 <= value[k] <= 1000000 for k in ('paused_count','resume_attempts'))
    assert value['resume_attempts'] >= value['paused_count'] and isinstance(value['events'],list) and len(value['events']) <= 16
    for index,row in enumerate(value['events'],1):
        assert set(row) == {'index','reason','class','uncaught','frames','unrecognized_frame_present'} and row['index'] == index
        assert row['reason'] in ('exception','promiseRejection','other') and row['class'] in ('Error','TypeError','RangeError','ReferenceError','SyntaxError','URIError','EvalError','AggregateError','DOMException','unknown')
        assert row['uncaught'] is None or type(row['uncaught']) is bool
        assert type(row['unrecognized_frame_present']) is bool and isinstance(row['frames'],list) and len(row['frames']) <= 4
        for frame in row['frames']:
            assert set(frame) == {'path','function','line','column'}
            assert isinstance(frame['path'],str) and len(frame['path']) <= 240 and re.fullmatch(r'/_next/static/chunks/(?:[A-Za-z0-9_.()%\[\]-]+/)*[A-Za-z0-9_.()%\[\]-]+\.js',frame['path'])
            assert frame['function'] is None or re.fullmatch(r'[A-Za-z_$][A-Za-z0-9_$]{0,47}',frame['function'])
            assert type(frame['line']) is int and 0 <= frame['line'] <= 1000000 and type(frame['column']) is int and 0 <= frame['column'] <= 10000000


def validate():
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
            raise SystemExit(1)
        if line.startswith('CUSTOMER_BROWSER_FAILURE '):
            failed = json.loads(line.removeprefix('CUSTOMER_BROWSER_FAILURE '))
            assert re.fullmatch(r'[a-z_]{1,80}', failed['stage']) and re.fullmatch(r'[A-Z_0-9]{1,100}', failed['reason'])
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
        expected_prompts = {locale + '_' + kind for locale in ('en','es') for kind in ('guest_modal_engagement','analysis_engagement','idle_prompt')}
        assert len(result['prompt_cases']) == 6 and {row['case'] for row in result['prompt_cases']} == expected_prompts
        assert all(set(row) == {'case','elapsed_ms','state_proved','no_contact_post'} and type(row['elapsed_ms']) is int
            and 9000 <= row['elapsed_ms'] < 390000 and row['state_proved'] is True and row['no_contact_post'] is True for row in result['prompt_cases'])
        assert all(result[name] == 0 for name in ('unexpected_requests', 'external_writes', 'unexpected_owned_writes', 'page_errors', 'remaining_contexts', 'real_provider_calls'))
        assert result['contexts'] == result['closed_contexts'] == 14 and result['native_backend_connected'] is False and result['visual_review_pending'] is True
        observer(result['oversize_exception_observer'])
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


def failure_excerpt(error):
    """Root-approved error evidence from public source/synthetic-only phases.

    No private DB, key or provider secrets are mounted in these containers.
    Installation is excluded. Every payload line is prefixed to prevent an
    error string from becoming a GitHub workflow command. The entire emitted
    excerpt including its typed header/footer is capped at128KiB.
    """
    if phase == 'install':
        print('CUSTOMER_ISOLATED_FAILURE ' + json.dumps({'phase':phase,'native_exit':native,
            'error_type':type(error).__name__,'install_log_private':True},separators=(',',':')))
        return
    process_facts = {'state_available':False}
    try:
        observed = json.loads(Path(state).read_bytes())
        process_facts = {'state_available':True, 'container_exit':observed['state']['ExitCode'],
            'running':observed['state']['Running'], 'oom':observed['state']['OOMKilled'],
            'memory':observed['memory'], 'network':observed['network']}
        assert type(process_facts['container_exit']) is int and type(process_facts['memory']) is int
        assert type(process_facts['running']) is bool and type(process_facts['oom']) is bool
        assert isinstance(process_facts['network'], str) and len(process_facts['network']) <= 100
    except Exception:
        process_facts = {'state_available':False}
    header='CUSTOMER_ISOLATED_FAILURE '+json.dumps({'phase':phase,'native_exit':native,
        'error_type':type(error).__name__,'process':process_facts,
        'source':'isolated_public_source_and_synthetic_fixtures_only'},separators=(',',':'))+'\n'
    footer='CUSTOMER_ISOLATED_ERROR_END max_emitted_bytes=131072\n'
    clean=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',raw.decode('utf-8',errors='replace'))
    clean=re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]','',clean)
    budget=128*1024-len(header.encode('utf-8'))-len(footer.encode('utf-8'))
    lines=[];prefix='CUSTOMER_ISOLATED_ERROR '
    for line in reversed(clean.splitlines()):
        encoded=(prefix+line+'\n').encode('utf-8')
        if len(encoded)>budget:
            remaining=budget-len((prefix+'\n').encode())
            if remaining>0:
                tail=line.encode('utf-8')[-remaining:].decode('utf-8',errors='ignore')
                lines.append(prefix+tail+'\n')
            break
        lines.append(encoded.decode('utf-8'));budget-=len(encoded)
    output=header+''.join(reversed(lines))+footer
    assert len(output.encode('utf-8'))<=128*1024
    print(output,end='',flush=True)


if __name__ == '__main__':
    try:
        validate()
    except BaseException as error:
        failure_excerpt(error)
        raise SystemExit(1)
