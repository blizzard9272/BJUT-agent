"""Only synthetic path/protocol rejection. Never starts WSL or claims DOC conversion."""
import importlib.util,json,os
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture
def worker(monkeypatch,tmp_path):
    spec=importlib.util.spec_from_file_location('offline_doc_preflight',ROOT/'services/document-parser/src/worker.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    from types import SimpleNamespace
    monkeypatch.setattr(module,'subprocess',SimpleNamespace(run=lambda *a,**k:pytest.fail('Real WSL subprocess forbidden'),CREATE_NO_WINDOW=0))
    monkeypatch.setenv('BJUT_PARSER_ROOT',str(tmp_path/'installation'))
    monkeypatch.setenv('BJUT_DOC_WSL_DISTRIBUTION','BJUT-DOC-Synthetic')
    return module

@pytest.mark.parametrize('case',['missing_root','relative_root','missing_config','wrong_executable','wrong_isolation'])
def test_invalid_doc_configuration_rejected_before_subprocess(worker,monkeypatch,tmp_path,case):
    installation=tmp_path/'installation';installation.mkdir()
    if case=='missing_root':monkeypatch.delenv('BJUT_PARSER_ROOT')
    if case=='relative_root':monkeypatch.setenv('BJUT_PARSER_ROOT','relative')
    if case in {'wrong_executable','wrong_isolation'}:
        raw=str(installation.resolve()).replace('\\','/');prefix='/mnt/'+raw[0].lower()+raw[2:]
        config={'linux_executable':'/outside/soffice' if case=='wrong_executable' else prefix+'/office-root/soffice','network_isolation':'disabled' if case=='wrong_isolation' else 'unshare-root-net'}
        (installation/'office-runtime.json').write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(ValueError,match='asset_office_runtime_'):worker.Parser(tmp_path/'output').legacy_doc(tmp_path/'synthetic.doc')

def test_valid_protocol_is_intercepted_without_running_wsl(worker,monkeypatch,tmp_path):
    installation=tmp_path/'installation';installation.mkdir();raw=str(installation.resolve()).replace('\\','/');prefix='/mnt/'+raw[0].lower()+raw[2:]
    (installation/'office-runtime.json').write_text(json.dumps({'linux_executable':prefix+'/office-root/soffice','network_isolation':'unshare-root-net','library_path':prefix+'/lib'}),encoding='utf-8')
    class Intercepted(Exception):pass
    calls=[]
    def intercept(command,**kwargs):calls.append((command,kwargs));raise Intercepted()
    monkeypatch.setattr(worker.subprocess,'run',intercept)
    with pytest.raises(Intercepted):worker.Parser(tmp_path/'output').legacy_doc(tmp_path/'synthetic.doc')
    command,options=calls[0];assert command[:9]==['wsl.exe','-d','BJUT-DOC-Synthetic','-u','root','-e','unshare','-n','--']
    assert '120' in command and options['timeout']==130
    assert command.count('-d')==1
    assert '<value>3</value>' in (tmp_path/'output/office-profile/user/registrymodifications.xcu').read_text('utf-8')

@pytest.mark.parametrize('value',[None,'',' ',' leading','trailing ','-Ubuntu','../guest','a/b','a\\b','guest\n','guest;echo','guest$()','guest name','中文','a'*65])
def test_missing_or_invalid_distribution_never_reaches_wsl(worker,monkeypatch,tmp_path,value):
    if value is None:monkeypatch.delenv('BJUT_DOC_WSL_DISTRIBUTION',raising=False)
    else:monkeypatch.setenv('BJUT_DOC_WSL_DISTRIBUTION',value)
    code='asset_office_distribution_missing' if not value else 'asset_office_distribution_invalid'
    with pytest.raises(ValueError,match=code):worker.Parser(tmp_path/'output').legacy_doc(tmp_path/'synthetic.doc')
    assert not (tmp_path/'output/office-profile').exists()


@pytest.fixture
def launcher(monkeypatch,tmp_path):
    from types import SimpleNamespace
    from core.paths import Paths
    fake=SimpleNamespace(state=tmp_path,runtime_file=tmp_path/'runtime.json',source=ROOT/'backend/src',version_file=ROOT/'VERSION')
    monkeypatch.setattr(Paths,'load',lambda:fake)
    for name in ['BJUT_SOURCE_ROOT','BJUT_RUNTIME_ROOT','BJUT_RUNTIME_FILE','BJUT_FRONTEND_DIST','BJUT_COLLECTOR_ROOT','BJUT_PARSER_ROOT','BJUT_PARSER_SOURCE_ROOT','BJUT_VERSION_FILE']:
        monkeypatch.setenv(name,str(tmp_path))
    fake.runtime_file.write_text('{}', encoding='utf-8')
    monkeypatch.setenv('BJUT_RUNTIME_FILE', str(fake.runtime_file))
    monkeypatch.setenv('BJUT_PARSER_SOURCE_ROOT',str(ROOT/'services/document-parser'))
    spec=importlib.util.spec_from_file_location('offline_doc_launcher',ROOT/'backend/src/core/launcher.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('value',[None,'','invalid guest','BJUT-DOC-Synthetic'])
def test_launcher_forwards_optional_guest_without_blocking_other_formats(launcher,monkeypatch,value):
    if value is None:monkeypatch.delenv('BJUT_DOC_WSL_DISTRIBUTION',raising=False)
    else:monkeypatch.setenv('BJUT_DOC_WSL_DISTRIBUTION',value)
    env=launcher.clean_environment()
    assert env.get('BJUT_DOC_WSL_DISTRIBUTION')==(value if value else None)
    assert 'BJUT_PARSER_ROOT' in env


@pytest.mark.parametrize('value',[None,'','invalid guest','BJUT-DOC-Synthetic'])
def test_real_asset_worker_boundary_preserves_guest_and_doc_rejection(worker,launcher,monkeypatch,tmp_path,value):
    from types import SimpleNamespace
    from documents import asset_service as service
    installation=tmp_path/'installation';installation.mkdir();raw=str(installation.resolve()).replace('\\','/');prefix='/mnt/'+raw[0].lower()+raw[2:]
    (installation/'office-runtime.json').write_text(json.dumps({'linux_executable':prefix+'/office-root/soffice','network_isolation':'unshare-root-net'}),encoding='utf-8')
    monkeypatch.setenv('BJUT_PARSER_ROOT',str(installation))
    if value is None:monkeypatch.delenv('BJUT_DOC_WSL_DISTRIBUTION',raising=False)
    else:monkeypatch.setenv('BJUT_DOC_WSL_DISTRIBUTION',value)
    cleaned=launcher.clean_environment()
    for key in list(os.environ):
        if key.startswith('BJUT_'):monkeypatch.delenv(key)
    for key,item in cleaned.items():monkeypatch.setenv(key,item)
    job=service.AssetService.__new__(service.AssetService);job.target=tmp_path/'synthetic.pg.json';job.runtime_python=tmp_path/'python.exe';job.runtime_python.touch()
    source=tmp_path/'synthetic.doc';source.write_bytes(b'SYNTHETIC-STUB-ONLY');output=tmp_path/'parsed';states=[];calls=[]
    monkeypatch.setattr(service.store,'current',lambda *a:({}, {'id':'v','original_name':'synthetic.doc','raw_path':'raw'},{}))
    monkeypatch.setattr(service.store,'read_raw',lambda *a:source.read_bytes())
    monkeypatch.setattr(service.store,'path_for',lambda *a:output if a[-1]=='parsed' else source)
    monkeypatch.setattr(service.store,'state',lambda *a:states.append(a[4:]))
    monkeypatch.setattr(service,'engine_for',lambda *a:pytest.fail('Database forbidden'))
    def run(command,**options):
        calls.append((command,options))
        if command[0]=='wsl.exe':return SimpleNamespace(returncode=1,stdout=b'',stderr=b'offline-stub')
        assert command==[str(job.runtime_python),str(ROOT/'services/document-parser/src/worker.py')]
        assert options['env'].get('BJUT_DOC_WSL_DISTRIBUTION')==(value if value else None)
        assert options['env']['BJUT_PARSER_ROOT']==str(installation.resolve())
        assert options['timeout']==180
        payload=json.loads(options['input']);assert payload['name']=='synthetic.doc'
        try:worker.Parser(output).legacy_doc(source)
        except ValueError as error:return SimpleNamespace(returncode=0,stdout=json.dumps({'error':str(error)}).encode())
        pytest.fail('Conversion must not succeed in stub')
    monkeypatch.setattr(service.subprocess,'run',run)
    monkeypatch.setattr(worker.subprocess,'run',run)
    job._parse('a','v','j')
    assert states[-1][0]=='failed'
    if value=='BJUT-DOC-Synthetic':
        assert len(calls)==2 and calls[1][0][:3]==['wsl.exe','-d',value]
        assert calls[1][1]['timeout']==130 and states[-1][1]=='asset_doc_conversion_failed'
    else:
        assert len(calls)==1 and states[-1][1].startswith('asset_office_distribution_')


def test_unified_entry_reads_example_and_forwards_guest_without_real_launcher(monkeypatch,tmp_path):
    import shutil,subprocess,sys
    shell=shutil.which('pwsh') or shutil.which('powershell');assert shell
    capture=tmp_path/'captured.json';fake=tmp_path/'core';fake.mkdir();(fake/'__init__.py').write_text('')
    (fake/'launcher.py').write_text('import os,sys,json\nfrom pathlib import Path\nPath('+repr(str(capture))+').write_text(json.dumps({"guest":os.environ.get("BJUT_DOC_WSL_DISTRIBUTION"),"argv":sys.argv[1:]}))\n',encoding='utf-8')
    config=json.loads((ROOT/'configs/deployment.example.json').read_text('utf-8-sig'));assert config['BJUT_DOC_WSL_DISTRIBUTION']==''
    config.update(BJUT_PYTHON=sys.executable,BJUT_SOURCE_ROOT=str(tmp_path),BJUT_DOC_WSL_DISTRIBUTION='BJUT-DOC-Synthetic')
    path=tmp_path/'config.json';path.write_text(json.dumps(config),encoding='utf-8')
    env=dict(os.environ,PYTHONPATH=str(tmp_path));env.pop('BJUT_DOC_WSL_DISTRIBUTION',None)
    result=subprocess.run([shell,'-NoProfile','-File',str(ROOT/'scripts/project.ps1'),'-Action','start','-Config',str(path)],cwd=tmp_path,env=env,capture_output=True,timeout=30)
    assert result.returncode==0,result.stderr.decode(errors='replace')
    assert json.loads(capture.read_text())=={'guest':'BJUT-DOC-Synthetic','argv':['start']}


@pytest.mark.parametrize('kind',['docx','pdf','txt'])
def test_non_doc_formats_work_without_guest_or_office(worker,monkeypatch,tmp_path,kind):
    monkeypatch.delenv('BJUT_DOC_WSL_DISTRIBUTION',raising=False);monkeypatch.delenv('BJUT_PARSER_ROOT',raising=False)
    if kind=='txt':
        from documents.file_documents import text_body
        assert text_body(b'SYNTHETIC text 42')=='SYNTHETIC text 42';return
    path=tmp_path/('synthetic.'+kind)
    if kind=='docx':
        from docx import Document
        doc=Document();doc.add_paragraph('SYNTHETIC paragraph 42');doc.save(path)
    else:
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
        doc=PdfWriter();page=doc.add_blank_page(width=612,height=792)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):doc._add_object(font)})})
        stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 72 720 Td (SYNTHETIC paragraph 42. Offline fixture only, no real campus data.) Tj ET')
        page[NameObject('/Contents')]=doc._add_object(stream)
        with path.open('wb') as output:doc.write(output)
    result=worker.Parser(tmp_path/'output').parse(path,path.name)
    assert 'SYNTHETIC paragraph 42' in result['body'] and result['status'] in {'ready','partial'}

@pytest.mark.parametrize('outcome',['success_stub','timeout_stub','exit124_stub'])
def test_doc_conversion_outcome_and_timeout_contract_are_stubbed(worker,monkeypatch,tmp_path,outcome):
    import subprocess
    from types import SimpleNamespace
    from docx import Document
    installation=tmp_path/'installation';installation.mkdir();raw=str(installation.resolve()).replace('\\','/');prefix='/mnt/'+raw[0].lower()+raw[2:]
    (installation/'office-runtime.json').write_text(json.dumps({'linux_executable':prefix+'/office-root/soffice','network_isolation':'unshare-root-net'}),encoding='utf-8')
    parser=worker.Parser(tmp_path/'output')
    def run(command,**options):
        assert command[:9]==['wsl.exe','-d','BJUT-DOC-Synthetic','-u','root','-e','unshare','-n','--']
        assert ['timeout','-k','3','120']==command[command.index('timeout'):command.index('timeout')+4]
        assert options['timeout']==130
        if outcome=='timeout_stub':raise subprocess.TimeoutExpired(command,130)
        if outcome=='success_stub':
            document=Document();document.add_paragraph('SYNTHETIC DOC protocol 42');table=document.add_table(rows=1,cols=1);table.cell(0,0).text='SYNTHETIC table 42';document.save(tmp_path/'output/office/synthetic.docx')
        return SimpleNamespace(returncode=124 if outcome=='exit124_stub' else 0,stdout=b'',stderr=b'')
    monkeypatch.setattr(worker.subprocess,'run',run)
    if outcome=='timeout_stub':
        with pytest.raises(subprocess.TimeoutExpired):parser.legacy_doc(tmp_path/'synthetic.doc')
    elif outcome=='exit124_stub':
        with pytest.raises(ValueError,match='asset_doc_conversion_failed'):parser.legacy_doc(tmp_path/'synthetic.doc')
        assert json.loads((tmp_path/'output/office-conversion-status.json').read_text())['exit_code']==124
    else:
        parser.legacy_doc(tmp_path/'synthetic.doc')
        assert any('SYNTHETIC DOC protocol 42' in block['text'] for block in parser.blocks)
        assert any('SYNTHETIC table 42' in block['text'] for block in parser.blocks)
        assert parser.artifacts==['office/synthetic.docx']
        assert parser.warnings  # Stub-produced OOXML, never actual DOC/WSL acceptance.
