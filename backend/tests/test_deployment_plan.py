from pathlib import Path
import importlib.util,json
import pytest
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('deployment_plan',ROOT/'scripts/ops/deployment_plan.py');tool=importlib.util.module_from_spec(spec);spec.loader.exec_module(tool)

@pytest.fixture
def plan(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'synthetic.txt').write_text('Synthetic only',encoding='utf-8')
    identity=tmp_path/'identity.json';identity.write_text('{"space_id":"synthetic-1"}',encoding='utf-8')
    return {'schema':1,'plan_id':'synthetic-plan','space_factor':1,'reserve_bytes':0,'identities':[{'path':str(identity),'field':'space_id','expected':'synthetic-1'}],'components':[{'id':'synthetic','source':str(source),'destination':str(tmp_path/'destination'),'mode':'copy_frozen'}]}

def test_plan_and_repeat_check_do_not_create_or_change_target(plan):
    before=tool.inventory(plan['components'][0]['source']);first=tool.check(plan)
    assert tool.check(plan,first)['components']==first['components'] and tool.inventory(plan['components'][0]['source'])==before
    assert not Path(plan['components'][0]['destination']).exists()

@pytest.mark.parametrize('case',['same','nested','occupied','partial','different_identity','stale_source','missing_source','duplicate','changed_mapping','changed_plan','removed_component','removed_identity'])
def test_conflict_resume_interruption_and_stale_targets_fail_closed(plan,case,tmp_path):
    first=tool.check(plan);item=plan['components'][0]
    if case=='same':item['destination']=item['source']
    if case=='nested':item['destination']=str(Path(item['source'])/'nested')
    if case in {'occupied','partial'}:
        p=Path(item['destination']);p.mkdir();(p/'partial.json').write_text('{"status":"restoring"}')
    if case=='different_identity':plan['identities'][0]['expected']='stale'
    if case=='stale_source':(Path(item['source'])/'synthetic.txt').write_text('Changed source')
    if case=='missing_source':item['source']=str(tmp_path/'missing')
    if case=='duplicate':plan['components'].append(dict(item))
    if case=='changed_mapping':item['destination']=str(tmp_path/'different')
    if case=='changed_plan':plan['plan_id']='different'
    if case=='removed_component':plan['components']=[]
    if case=='removed_identity':plan['identities']=[]
    with pytest.raises(tool.PlanError):tool.check(plan,first)
    if case in {'occupied','partial'}:assert (Path(item['destination'])/'partial.json').read_text()=='{"status":"restoring"}'

def test_space_refusal_without_any_copy(plan,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(tool.shutil,'disk_usage',lambda p:SimpleNamespace(free=0))
    with pytest.raises(tool.PlanError,match='insufficient_space'):tool.check(plan)
    assert not Path(plan['components'][0]['destination']).exists()

def test_link_or_reparse_refused(plan,monkeypatch):
    original=Path.is_symlink;source=Path(plan['components'][0]['source'])
    monkeypatch.setattr(Path,'is_symlink',lambda p:p==source or original(p))
    with pytest.raises(tool.PlanError,match='link_or_reparse'):tool.check(plan)

def test_cli_has_no_apply_and_no_application_import(plan,tmp_path):
    import subprocess,sys
    file=tmp_path/'plan.json';file.write_text(json.dumps(plan),encoding='utf-8')
    result=subprocess.run([sys.executable,str(ROOT/'scripts/ops/deployment_plan.py'),'apply','--spec',str(file)],capture_output=True)
    assert result.returncode==2 and not Path(plan['components'][0]['destination']).exists()


def test_unc_path_is_refused_before_network_filesystem_access(monkeypatch):
    import os
    if os.name!='nt':pytest.skip('Windows UNC boundary')
    monkeypatch.setattr(Path,'exists',lambda p:pytest.fail('UNC must be rejected before filesystem access'))
    with pytest.raises(tool.PlanError,match='network_filesystem_refused'):tool.safe_path(r'\\unapproved-host\share\path')

@pytest.mark.parametrize('reverse',[False,True])
@pytest.mark.parametrize('relation',['equal','destination_inside_source','source_inside_destination'])
@pytest.mark.parametrize('protected_mode',['copy_frozen','keep_external'])
def test_every_destination_protects_every_component_source(plan,tmp_path,reverse,relation,protected_mode):
    protected=tmp_path/'protected'
    if relation=='equal':protected.mkdir();destination=protected
    elif relation=='destination_inside_source':protected.mkdir();destination=protected/'copy'
    else:destination=protected;protected=destination/'nested';protected.mkdir(parents=True)
    # All sources exist; global rejection must precede occupied-target checks.
    plan['components'][0]['destination']=str(destination)
    other={'id':'other','source':str(protected),'destination':str(tmp_path/'other-output'),'mode':protected_mode}
    plan['components'].append(other)
    if reverse:plan['components'].reverse()
    with pytest.raises(tool.PlanError,match='destination_protected_source_overlap'):tool.check(plan)
    assert not Path(other['destination']).exists()


def test_nested_sources_are_allowed_with_conservative_capacity(plan,tmp_path):
    parent=Path(plan['components'][0]['source']);child=parent/'nested';child.mkdir();(child/'x').write_text('nested')
    plan['components'].append({'id':'nested-source','source':str(child),'destination':str(tmp_path/'other-output'),'mode':'copy_frozen'})
    result=tool.check(plan)
    assert tool.check(plan,result)['components']==result['components']
    assert result['capacity_accounting']=='per_component_logical_bytes_nested_sources_counted_again'
    assert next(iter(result['volumes'].values()))['required_bytes']==tool.inventory(parent)['logical_bytes']+tool.inventory(child)['logical_bytes']
