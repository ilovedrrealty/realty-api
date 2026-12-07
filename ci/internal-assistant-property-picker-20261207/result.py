"""Strict finite process/new-picker17/compiled-UI receipt reader; no app imports."""
import json
from pathlib import Path
import re
import sys


def need(value):
    if not value:
        raise ValueError('owned_action_ui_receipt_refused')


def pairs(items):
    result = {}
    for key, value in items:
        need(key not in result)
        result[key] = value
    return result


def decoded(raw):
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


def exact(value, expected):
    need(type(value) is dict and value.keys() == expected.keys())
    need(all(type(value[key]) is type(want) and value[key] == want for key, want in expected.items()))


def process(state, native, uid, network, memory):
    actual = state['state']
    need(type(native) is int and native == 0 and type(actual['ExitCode']) is int and actual['ExitCode'] == 0
         and actual['Running'] is False and actual['OOMKilled'] is False and actual['Status'] == 'exited')
    need(state['memory'] == state['swap'] == memory and state['pids'] == 256 and state['nano_cpus'] == 2_000_000_000
         and state['read_only'] is True and state['cap_drop'] == ['ALL'] and state['security'] == ['no-new-privileges:true']
         and state['network'] == network and state['user'] == uid)


def tap(text):
    count = 17
    need(not re.search(r'(?mi)^\s*(?:not ok\b|Bail out!)', text))
    need(len(re.findall(r'(?m)^TAP version 13\s*$', text)) == 1)
    need(re.findall(r'(?m)^1\.\.([0-9]+)\s*$', text) == [str(count)])
    need(re.findall(r'(?m)^ok ([0-9]+) - .+$', text) == list(map(str, range(1, count + 1))))
    need(not re.search(r'(?mi)^ok .*(?:#\s*(?:SKIP|TODO))\b', text))
    for key, number in (('tests', count), ('suites', 0), ('pass', count), ('fail', 0), ('cancelled', 0), ('skipped', 0), ('todo', 0)):
        need(re.findall(r'(?m)^# ' + key + r' ([0-9]+)\s*$', text) == [str(number)])


def browser_counters(value):
    fields = {'page_errors', 'unexpected_requests', 'blocked_external', 'blocked_known_google', 'blocked_known_font_stylesheet',
        'blocked_unknown_external', 'unexpected_external_writes', 'unexpected_owned_writes', 'contexts', 'closed_contexts', 'remaining_browser_contexts'}
    need(type(value) is dict and set(value) == fields)
    need(all(type(v) is int and 0 <= v <= 10000 for v in value.values()))
    return value


def isolation_passed(value):
    need(value['page_errors'] == value['unexpected_requests'] == value['blocked_unknown_external']
         == value['unexpected_external_writes'] == value['unexpected_owned_writes'] == value['remaining_browser_contexts'] == 0)
    need(value['contexts'] == value['closed_contexts'] == 14 and 0 < value['blocked_known_font_stylesheet'] <= 56
         and value['blocked_external'] <= 56 and value['blocked_external'] == value['blocked_known_google'] + value['blocked_known_font_stylesheet'])


def accepted(phase, raw, state, native, uid, network, root):
    text = raw.decode('utf-8', errors='strict')
    extra = {}
    if phase in ('install', 'tests', 'typecheck', 'build-on'):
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
            need(bundles and all(p.is_file() and not p.is_symlink() and p.stat().st_size <= 16 * 1024**2 for p in bundles))
            need(any(b'127.0.0.1:8918' in p.read_bytes() for p in bundles))
    elif phase == 'browser':
        process(state, native, uid, network, 2 * 1024**3)
        records = []
        for line in text.splitlines():
            if not line:
                continue
            match = re.fullmatch(r'PROPERTY_PICKER_UI_BROWSER_(FINAL_COUNTERS|RESULT) (.+)', line)
            need(match is not None)
            records.append((match[1], decoded(match[2])))
        need([k for k, v in records] == ['FINAL_COUNTERS', 'RESULT'])
        counters = browser_counters(records[0][1]); isolation_passed(counters)
        exact(records[1][1], {'status': 'PASS', 'locales': 2, 'journeys': 14, 'geometries': 4, 'closed_contexts': 14,
            'current_session_before_after': True, 'title_location_status_browse_pages': True, 'selection_exact_uuid_only': True,
            'enter_only_read': True, 'selected_preview_confirm_binding': True, 'manual_reference': True,
            'ignored_abort_stale_withheld': True, 'hide_workspace_identity_private_clear': True, 'four_field_projection': True,
            'previews': 4, 'executes': 2, 'applied': 2, 'page_errors': 0, 'unexpected_requests': 0,
            'blocked_known_google': counters['blocked_known_google'], 'blocked_known_font_stylesheet': counters['blocked_known_font_stylesheet'],
            'blocked_unknown_external': 0, 'external_provider_calls': 0, 'backend_auth_or_model_proof': False})
        extra['browser_counters'] = counters
    elif phase == 'fixture':
        process(state, native, uid, network, 192 * 1024**2)
        lines = text.splitlines()
        need(len(lines) == 1 and lines[0].startswith('PROPERTY_PICKER_UI_MOCK_RESULT '))
        exact(decoded(lines[0].split(' ', 1)[1]), {'status': 'PASS', 'no_pending': True, 'malformed': 0,
            'refused': 0, 'provider_calls': 0, 'real_authentication': False})
    else:
        raise ValueError('unknown_phase')
    return {'phase': phase, 'native': 0, 'actual_exit': 0, 'stopped': True, 'OOM': False,
        'resource_caps': True, 'network_exact': True, 'cases': 17 if phase == 'tests' else 0} | extra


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
        text = raw.decode('utf-8', errors='replace'); observed = state.get('state', {})
        diagnostic = {'phase': phase, 'exit': observed.get('ExitCode') if type(observed.get('ExitCode')) is int else None,
            'running': observed.get('Running') if type(observed.get('Running')) is bool else None,
            'OOM': observed.get('OOMKilled') if type(observed.get('OOMKilled')) is bool else None,
            'failed_test_ordinals': [int(x) for x in re.findall(r'(?m)^not ok ([0-9]{1,4}) - ', text)[:8]],
            'typescript_codes': sorted(set(re.findall(r'\berror (TS[0-9]{4})\b', text)))[:8]}
        for line in text.splitlines():
            if line.startswith('PROPERTY_PICKER_UI_BROWSER_FAILURE '):
                try:
                    value = decoded(line.split(' ', 1)[1])
                    need(set(value) == {'stage', 'substep', 'reason', 'counters'} and type(value['stage']) is str
                         and re.fullmatch(r'(?:fixture|final|(?:en|es)_(?:search_confirm|location_browse_pages|manual_reference|late_query|late_hide|late_workspace|late_identity))', value['stage'])
                         and value['substep'] in ['start', 'open', 'search', 'select', 'preview', 'confirm', 'browse', 'page', 'manual', 'hold', 'replace', 'release', 'assert', 'close']
                         and type(value['reason']) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,70}', value['reason']))
                    browser_counters(value['counters'])
                    diagnostic['browser'] = value
                except (ValueError, TypeError, KeyError):
                    pass
        print('PROPERTY_PICKER_UI_DIAGNOSTIC ' + json.dumps(diagnostic, sort_keys=True, separators=(',', ':')), flush=True)
        raise SystemExit(1)
    print('PROPERTY_PICKER_UI_PHASE ' + json.dumps(result, sort_keys=True, separators=(',', ':')), flush=True)
