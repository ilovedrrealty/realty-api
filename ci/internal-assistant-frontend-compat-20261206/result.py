"""Strict finite process/TAP/browser receipts. Raw output never satisfies success."""
import json
from pathlib import Path
import re
import sys

def need(value):
    if not value:
        raise ValueError('assistant_receipt_refused')

def pairs(items):
    value = {}
    for key, item in items:
        need(key not in value); value[key] = item
    return value

def decoded(raw):
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))

def process(state, native, uid, network, memory):
    actual = state['state']
    need(type(native) is int and native == 0 and type(actual['ExitCode']) is int and actual['ExitCode'] == 0
         and actual['Running'] is False and actual['OOMKilled'] is False and actual['Status'] == 'exited')
    need(state['memory'] == state['swap'] == memory and state['pids'] == 256 and state['nano_cpus'] == 2_000_000_000
         and state['read_only'] is True and state['cap_drop'] == ['ALL'] and state['security'] == ['no-new-privileges:true']
         and state['network'] == network and state['user'] == uid)

def tap(text):
    count = 16
    need(not re.search(r'(?mi)^\s*(?:not ok\b|Bail out!)', text))
    need(len(re.findall(r'(?m)^TAP version 13\s*$', text)) == 1)
    need(re.findall(r'(?m)^1\.\.([0-9]+)\s*$', text) == [str(count)])
    need(re.findall(r'(?m)^ok ([0-9]+) - .+$', text) == list(map(str, range(1, count + 1))))
    need(not re.search(r'(?mi)^ok .*(?:#\s*(?:SKIP|TODO))\b', text))
    for key, number in (('tests', count), ('suites', 0), ('pass', count), ('fail', 0), ('cancelled', 0), ('skipped', 0), ('todo', 0)):
        need(re.findall(r'(?m)^# ' + key + r' ([0-9]+)\s*$', text) == [str(number)])

def exact(value, expected):
    need(type(value) is dict and value.keys() == expected.keys())
    need(all(type(value[key]) is type(want) and value[key] == want for key, want in expected.items()))

def accepted(phase, raw, state, native, uid, network, root):
    text = raw.decode('utf-8', errors='strict')
    if phase in ('install', 'tests', 'typecheck', 'build-off', 'build-on'):
        process(state, native, uid, network, 8 * 1024**3)
        if phase == 'install':
            need(re.search(r'(?m)^added [0-9]+ packages(?:,| in )', text) is not None and not re.search(r'(?mi)^npm (?:error|ERR!)', text))
        elif phase == 'tests':
            tap(text)
        elif phase == 'typecheck':
            need('tsc --noEmit' in text and not re.search(r'\berror TS[0-9]{4}\b', text))
        else:
            index = root / 'apps/dashboard/dist/index.html'
            need('vite build' in text and index.is_file() and not index.is_symlink())
            bundles = list((index.parent / 'assets').glob('*.js'))
            need(bundles and all(path.is_file() and not path.is_symlink() and path.stat().st_size <= 16 * 1024**2 for path in bundles))
            need(any(b'127.0.0.1:8918' in path.read_bytes() for path in bundles))
    elif phase == 'browser':
        process(state, native, uid, network, 2 * 1024**3)
        rows = []
        for line in text.splitlines():
            if 'INTERNAL_ASSISTANT_' not in line:
                continue
            need(line.startswith('INTERNAL_ASSISTANT_BROWSER_RESULT '))
            rows.append(decoded(line.split(' ', 1)[1]))
        need(len(rows) == 1)
        value = rows[0]
        need(type(value.get('blocked_known_google')) is int and 0 <= value['blocked_known_google'] <= 64)
        exact(value, {'status': 'PASS', 'locales': 2, 'journeys': 16, 'geometries': 8, 'closed_contexts': 16,
            'default_off_no_requests': True, 'same_role_identity_refused': True, 'ignored_abort_late_callback_checked': True,
            'logout_close_workspace_retired': True, 'modeled_visibility_retired': True, 'safe_plain_text_links': True,
            'page_errors': 0, 'unexpected_requests': 0, 'blocked_known_google': value['blocked_known_google'],
            'external_provider_calls': 0, 'backend_auth_or_model_proof': False})
    elif phase == 'fixture':
        process(state, native, uid, network, 192 * 1024**2)
        lines = text.splitlines()
        need(len(lines) == 1 and lines[0].startswith('INTERNAL_ASSISTANT_MOCK_RESULT '))
        exact(decoded(lines[0].split(' ', 1)[1]), {'status': 'PASS', 'no_pending': True, 'malformed': 0,
              'refused': 0, 'provider_calls': 0, 'real_authentication': False})
    else:
        raise ValueError('unknown_phase')
    return {'phase': phase, 'native': 0, 'actual_exit': 0, 'stopped': True, 'OOM': False,
            'resource_caps': True, 'network_exact': True, 'cases': 16 if phase == 'tests' else 0}

if __name__ == '__main__':
    need(len(sys.argv) == 8)
    phase, log, metadata, native, uid, network, root = sys.argv[1:]
    logfile, statefile = Path(log), Path(metadata)
    need(logfile.is_file() and not logfile.is_symlink() and logfile.stat().st_size <= 8 * 1024**2
         and statefile.is_file() and not statefile.is_symlink() and statefile.stat().st_size <= 16384)
    raw, state = logfile.read_bytes(), decoded(statefile.read_bytes())
    try:
        result = accepted(phase, raw, state, int(native), uid, network, Path(root))
    except (ValueError, TypeError, KeyError, OSError, UnicodeError):
        text = raw.decode('utf-8', errors='replace')
        observed = state.get('state', {})
        diagnostic = {'phase': phase, 'exit': observed.get('ExitCode') if type(observed.get('ExitCode')) is int else None,
            'running': observed.get('Running') if type(observed.get('Running')) is bool else None,
            'OOM': observed.get('OOMKilled') if type(observed.get('OOMKilled')) is bool else None,
            'failed_test_ordinals': [int(x) for x in re.findall(r'(?m)^not ok ([0-9]{1,4}) - ', text)[:8]],
            'typescript_codes': sorted(set(re.findall(r'\berror (TS[0-9]{4})\b', text)))[:8]}
        for line in text.splitlines():
            if line.startswith('INTERNAL_ASSISTANT_BROWSER_FAILURE '):
                try:
                    value = decoded(line.split(' ', 1)[1])
                    need(value.keys() == {'stage', 'reason'} and type(value['stage']) is str and re.fullmatch('[a-z_]{1,50}', value['stage'])
                         and type(value['reason']) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,70}', value['reason']))
                    diagnostic['browser'] = value
                except (ValueError, TypeError, KeyError):
                    pass
        print('INTERNAL_ASSISTANT_DIAGNOSTIC ' + json.dumps(diagnostic, sort_keys=True, separators=(',', ':')), flush=True)
        sys.exit(1)
    print('INTERNAL_ASSISTANT_PHASE ' + json.dumps(result, sort_keys=True, separators=(',', ':')), flush=True)
