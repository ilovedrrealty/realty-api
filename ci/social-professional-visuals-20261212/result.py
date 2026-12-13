"""Typed bounded actual process acceptance for public-source synthetic fixtures."""
import json
from pathlib import Path
import re
import sys

phase,log,state,native,uid,network=sys.argv[1:7]
assert len(sys.argv)==7 and phase in ('install','affected-tests','dashboard-tsc','dashboard-build','browser','fixture')
plan=json.loads((Path(__file__).parent/'PLAN.json').read_bytes())
raw=Path(log).read_bytes()


def validate():
    assert len(raw)<=4*1024*1024
    text=raw.decode('utf-8',errors='strict');value=json.loads(Path(state).read_bytes())
    assert native=='0' and value['state']['ExitCode']==0 and not value['state']['Running'] and not value['state']['OOMKilled'] and not value['state']['Error']
    assert value['read_only'] is True and value['swap']==value['memory'] and value['network']==network and value['user']==uid
    assert value['cap_drop']==['ALL'] and 'no-new-privileges:true' in value['security'] and value['pids']==256 and value['nano_cpus']==2000000000
    assert value['memory']==(2*1024**3 if phase=='browser' else 192*1024**2 if phase=='fixture' else 8*1024**3)
    assert not any(k in text for k in ('PROFILE_VISUAL_BROWSER_FAILURE','PROFILE_VISUAL_FIXTURE_FAILURE','error TS','Build failed','Failed to compile'))
    if phase=='affected-tests':
        count=plan['affected_test_count'];assert f'# tests {count}' in text and f'# pass {count}' in text and '# fail 0' in text and '# skipped 0' in text
    if phase=='browser':
        rows=[json.loads(line.removeprefix('PROFILE_VISUAL_BROWSER_RESULT ')) for line in text.splitlines() if line.startswith('PROFILE_VISUAL_BROWSER_RESULT ')];assert len(rows)==1
        r=rows[0];assert r['status']=='PASS' and r['frontend']==plan['frontend']['commit'] and r['locales']==2 and r['viewports']==[390,1280]
        expected={f'{locale}-{width}-{kind}' for locale in ('en','es') for width in (390,1280) for kind in ('social','professional')}
        assert len(r['cases'])==8 and set(r['cases'])==expected
        presence_names={f'{locale}-{width}-{kind}' for locale in ('en','es') for width in (390,1280) for kind in ('own_social','member_social','professional_directory','professional_owner')}
        assert len(r['presence'])==16 and {v['case'] for v in r['presence']}==presence_names
        assert all(set(v)=={'case','before','modeled','after','visible'} and all(type(v[k]) is bool for k in ('before','modeled','after','visible'))
            and v['modeled']==(not v['before']) and v['after'] is True and v['visible'] is True for v in r['presence'])
        assert r['contexts']==r['closed_contexts']==4 and all(r[k]==0 for k in ('remaining_contexts','unexpected_requests','external_writes','page_errors','providers'))
        walls=r['wall_label_proofs'];assert isinstance(walls,list) and len(walls)==4 and {row['case'] for row in walls}=={f'{locale}-{width}' for locale in ('en','es') for width in (390,1280)}
        for row in walls:
            assert set(row)=={'case','connected','actual_root','textarea','one_label','own_label_equal','full_label_equal','contains_known_draft','default_value_known','text_content_known','value_known','exact_count','prefix_count'}
            assert all(type(row[key]) is bool and row[key] for key in ('connected','actual_root','textarea','one_label','own_label_equal','contains_known_draft','default_value_known','text_content_known','value_known'))
            assert row['full_label_equal'] is False and type(row['exact_count']) is int and row['exact_count']==0 and type(row['prefix_count']) is int and row['prefix_count']==1
        assert r['font_verification']=='compiled_assets_and_loaded_faces_verified'
        assert r['native_backend_connected'] is False and r['visual_review_pending'] is True and type(r['synthetic_photo_requests']) is int and 1<=r['synthetic_photo_requests']<=100
        names={f'{locale}-{width}-{kind}.png' for locale in ('en','es') for width in (390,1280) for kind in ('own-social','member-social','professional-directory','professional-complete','professional-sparse','professional-owner')}
        assert len(r['images'])==24 and {v['name'] for v in r['images']}==names
        assert len(r['font_proofs'])==24 and {v['case']+'.png' for v in r['font_proofs']}==names
        assert all(set(v)=={'case','matching_faces','loaded_faces','font_check','body_family','font_get_200','font_failed'}
            and type(v['matching_faces']) is int and type(v['loaded_faces']) is int and 1<=v['loaded_faces']<=v['matching_faces']<=10
            and v['font_check'] is True and v['body_family'] is True and type(v['font_get_200']) is int and 1<=v['font_get_200']<=100
            and type(v['font_failed']) is int and v['font_failed']==0 for v in r['font_proofs'])
        assert all(set(v)=={'name','bytes','sha256'} and type(v['bytes']) is int and 0<v['bytes']<=5*1024*1024 and re.fullmatch('[a-f0-9]{64}',v['sha256']) for v in r['images'])
        assert sum(v['bytes'] for v in r['images'])<=20*1024*1024
    if phase=='fixture':
        rows=[json.loads(line.removeprefix('PROFILE_VISUAL_FIXTURE_RESULT ')) for line in text.splitlines() if line.startswith('PROFILE_VISUAL_FIXTURE_RESULT ')];assert len(rows)==1
        r=rows[0];assert set(r)=={'status','refused','malformed','scenarios','providers'} and r['status']=='PASS' and r['refused']==r['malformed']==r['providers']==0 and r['scenarios']==13
    print('PROFILE_VISUAL_PROCESS '+json.dumps({'phase':phase,'native_exit':0,'stopped':True,'oom':False,'network':network,'memory':value['memory'],'finite_result_accepted':True},separators=(',',':')))


def failure(error):
    header='PROFILE_VISUAL_ISOLATED_FAILURE '+json.dumps({'phase':phase,'native_exit':native,'error_type':type(error).__name__,'source':'public_source_synthetic_only'},separators=(',',':'))+'\n'
    if phase=='install':
        print(header,end='');return
    clean=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',raw.decode('utf-8',errors='replace'))
    clean=re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]','',clean)
    lines=[];budget=128*1024-len(header.encode())-100;prefix='PROFILE_VISUAL_ISOLATED_ERROR '
    for line in reversed(clean.splitlines()):
        row=(prefix+line+'\n').encode()
        if len(row)>budget:break
        lines.append(row.decode());budget-=len(row)
    print(header+''.join(reversed(lines))+'PROFILE_VISUAL_ISOLATED_ERROR_END max_emitted_bytes=131072',flush=True)


if __name__=='__main__':
    try:validate()
    except BaseException as error:failure(error);raise SystemExit(1)
