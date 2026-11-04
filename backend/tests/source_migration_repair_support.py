"""Opt-in repair fixtures and read-only inventory; never adopts an existing database."""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from uuid import uuid4

import pytest

PROJECT = Path(__file__).resolve().parents[2]
EVIDENCE = PROJECT / 'backend/tests/_output/source-migration-repair-20261103'
PORT = 55553
ROLE = 'migration_repair'
RUN = 'BJUT-RAG-20261018-1'


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(value, ensure_ascii=False, indent=2, default=str).encode('utf-8'))


def owned_root():
    root = Path(os.environ['BJUT_REPAIR_ROOT']).resolve()
    assert root.is_relative_to(EVIDENCE) and (root / 'repair-owned.json').is_file()
    marker = json.loads((root / 'repair-owned.json').read_text('utf-8'))
    assert marker['port'] == PORT and marker['role'] == ROLE
    return root


def new_target(root, label, revision='p3_0003', *, exact_name=None):
    import psycopg
    from psycopg import sql
    from alembic import command
    from alembic.config import Config
    name = exact_name or 'bjut_p1_repair_' + label + '_' + uuid4().hex[:8]
    assert name.startswith(('bjut_p1_repair_', 'bjut_p1_p31_unbound_')) and len(name) <= 63
    root = Path(root).resolve()
    assert root.is_relative_to(owned_root())
    folder = root / 'targets' / name
    assert not folder.exists()
    with psycopg.connect(host='127.0.0.1', port=PORT, user=ROLE, dbname='postgres', autocommit=True) as c:
        c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    with psycopg.connect(host='127.0.0.1', port=PORT, user=ROLE, dbname=name, autocommit=True) as c:
        c.execute('CREATE EXTENSION vector')
    credential = root / 'credentials' / (name + '.url')
    credential.parent.mkdir(parents=True, exist_ok=True)
    credential.write_bytes(f'postgresql+psycopg://{ROLE}@127.0.0.1:{PORT}/{name}'.encode())
    target = folder / 'data/bjut.pg.json'
    write(target, {'backend':'postgresql', 'database':name, 'credentials_file':str(credential),
                   'files_root':str(target.parent / 'uploads')})
    cfg = Config()
    cfg.set_main_option('script_location', str(PROJECT / 'backend/migrations'))
    cfg.attributes['database_url'] = credential.read_text('utf-8')
    command.upgrade(cfg, revision)
    return target


def add_run(target):
    from persistence.postgres_store import engine_for
    from persistence.rag_budget import POLICY
    with engine_for(str(target)).begin() as c:
        c.exec_driver_sql('INSERT INTO rag_run VALUES(1,%s,%s,%s)',
            (RUN, json.dumps(POLICY, sort_keys=True, separators=(',', ':')), datetime.now(timezone.utc).isoformat()))


def start_new_cluster(root):
    root = Path(root).resolve()
    assert root.is_relative_to(EVIDENCE) and not root.exists()
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', PORT))
    root.mkdir()
    write(root / 'repair-owned.json', {'port':PORT, 'role':ROLE, 'id':uuid4().hex})
    binary = PROJECT / 'work/P1_PostgreSQL/runtime/postgres/bin'
    for label, args in [('initdb', [str(binary / 'initdb.exe'), '-D', str(root / 'cluster'), '-U', ROLE,
                                  '--auth=trust', '--encoding=UTF8', '--locale=C']),
                        ('pg-start', [str(binary / 'pg_ctl.exe'), '-D', str(root / 'cluster'), '-l', str(root / 'pg.log'),
                                      '-o', f'-h 127.0.0.1 -p {PORT}', '-w', 'start'])]:
        # Windows PostgreSQL descendants can retain stdout pipe handles. Use a file.
        with (root / (label + '.log')).open('wb') as log:
            result = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=90)
        assert result.returncode == 0, label
    os.environ.update(BJUT_REPAIR_ROOT=str(root), BJUT_EMBEDDING_ENABLED='false', BJUT_PROVIDER_CALLS_ALLOWED='false')
    return root


def prepare_domains(root, filename='targets.json'):
    from security.data_domains import initialize_space
    from ingestion.ingestion import DocumentInput, import_documents
    from persistence.postgres_store import engine_for
    from ingestion.file_import import FileImportService
    from retrieval.search import build_index
    from agent.rag_state import setup
    targets = {}
    for kind, domain in [('internal', 'internal_simulated'), ('public', 'public')]:
        target = new_target(root, kind)
        initialize_space(target, domain)
        setup(target)
        add_run(target)
        if kind == 'internal':
            docs = [DocumentInput(title='【模拟通知】' + topic,
                body='【模拟通知】非学校实际政策。' + topic + '仅供合成隔离域验证。办理编号SIM3101。',
                url='https://my.bjut.edu.cn/synthetic-repair/' + str(i))
                for i, topic in enumerate(['紫藤安排', '海棠资料', '合成会务', '合成奖项'])]
        else:
            with engine_for(str(target)).begin() as c:
                c.exec_driver_sql("SELECT setval(pg_get_serial_sequence('documents','id'),9,false)")
            docs = [DocumentInput(title='P1青竹迁移核验', body='P1青竹迁移核验的登记地点为青竹楼三层，核验编号为PG1024。此内容仅为公开合成对照，不是学校政策。',
                                  url='https://www.bjut.edu.cn/synthetic-repair-p31')]
        import_documents(docs, target)
        if kind == 'internal':
            pdf = root / 'synthetic.pdf'
            generator = '''from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import sys
pdfmetrics.registerFont(TTFont('SyntheticCJK','C:/Windows/Fonts/simsun.ttc',subfontIndex=0))
c=Canvas(sys.argv[1])
for number in range(1,4):
 c.setFont('SyntheticCJK',14)
 for i,text in enumerate(['【模拟通知】非学校实际政策。','海棠物理页合成验收，第'+str(number)+'页。','第三页核验编号SIM3105。' if number==3 else '本页仅为页码占位合成内容。']):c.drawString(40,760-i*35,text)
 c.showPage()
c.save()
'''
            interpreter = PROJECT / 'work/P3_Intranet/Personal/AssetRuntime/.venv/Scripts/python.exe'
            result = subprocess.run([str(interpreter), '-c', generator, str(pdf)], capture_output=True, timeout=45)
            assert result.returncode == 0, 'synthetic_pdf_generation_failed'
            files = FileImportService(target)
            preview = files.preview('synthetic.pdf', pdf.read_bytes(), '【模拟通知】海棠物理页')
            files.confirm(preview['preview_id'])
        build_index(target)
        targets[kind] = str(target)
    write(root / filename, targets)
    return targets


@pytest.fixture(autouse=True)
def repair_admin_boundary(monkeypatch):
    """Only the old unbound-policy test needs a target creator: route it to this new cluster."""
    if not os.environ.get('BJUT_REPAIR_ROOT'):
        yield
        return
    root = owned_root()
    import p1_database
    def create(name, *, home=None):
        assert name.startswith('bjut_p1_p31_unbound_')
        return new_target(root if home is None else Path(home), 'unbound', 'p2_0002', exact_name=name)
    monkeypatch.setattr(p1_database, 'create_target', create)
    yield


def inventory():
    before = json.loads((EVIDENCE / 'incident-56-before.json').read_text('utf-8'))
    tracked = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=PROJECT).decode().split('\0')
    paths = {PROJECT / name for name in tracked if name and (PROJECT / name).suffix in {'.py','.ps1','.md','.mjs','.js','.toml'}}
    # Explicit read-only source roots; never enumerate private runtime/configuration contents.
    for folder in [PROJECT / 'work/P3_Intranet/Personal/tools', PROJECT / 'work/attachments_20261030']:
        paths.update(p for p in folder.iterdir() if p.is_file() and p.suffix in {'.py','.ps1','.mjs'})
    texts = {p:p.read_text('utf-8-sig', errors='replace') for p in paths if p.is_file()}
    records = []
    for old in before:
        path = PROJECT / old['path']
        refs = []
        for caller, source in texts.items():
            if caller == path:
                continue
            for number, line in enumerate(source.splitlines(), 1):
                if path.name in line or re.search(r'\b(?:from|import)\s+' + re.escape(path.stem) + r'\b', line):
                    refs.append({'caller':caller.relative_to(PROJECT).as_posix(), 'line':number,
                        'formal_source':caller.is_relative_to(PROJECT/'backend/src') or caller.parent==PROJECT/'tools'
                            or caller.parent==PROJECT/'work/P3_Intranet/Personal/tools' and caller.name in {
                                'P33.ps1','asset_backup.py','SetupAssets.ps1','upgrade_assets.py','upgrade_conversations.py','upgrade_processing.py'},
                        'documentation':caller.suffix=='.md'})
        raw = path.read_bytes()
        ast.parse(raw.decode('utf-8-sig'))
        records.append({**old, 'sha256_now':hashlib.sha256(raw).hexdigest(), 'unchanged_since_repair_start':hashlib.sha256(raw).hexdigest()==old['sha256'],
            'syntax_valid':True, 'references':refs,
            'classification':'formal caller requires review' if any(x['formal_source'] for x in refs) else 'historical/manual candidate; no formal entry reference found; not executed'})
    dynamic = []
    strings = []
    for path, source in texts.items():
        if path.suffix != '.py':
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id=='__import__' and node.args and isinstance(node.args[0], ast.Constant):
                module = node.args[0].value
                if not isinstance(module, str):
                    continue
                fromlist = next((key.value for key in node.keywords if key.arg=='fromlist'), node.args[3] if len(node.args)>3 else None)
                dynamic.append({'path':path.relative_to(PROJECT).as_posix(), 'line':node.lineno, 'module':module,
                    'unsafe_dotted_return':'.' in module and (fromlist is None or isinstance(fromlist,(ast.List,ast.Tuple)) and not fromlist.elts)})
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr in {'import_module','run_module','run_path','spec_from_file_location'}:
                arg = node.args[0] if node.args else None
                strings.append({'path':path.relative_to(PROJECT).as_posix(),'line':node.lineno,
                    'operation':node.func.attr,'literal':arg.value if isinstance(arg,ast.Constant) and isinstance(arg.value,str) else None,
                    'review':'literal module identifier' if node.func.attr in {'import_module','run_module'} else 'file/spec compatibility path; not executed'})
    write(EVIDENCE / 'incident-56-inventory.json', records)
    write(EVIDENCE / 'dynamic-import-scan.json', dynamic)
    write(EVIDENCE / 'dynamic-import-strings.json', strings)
    print(json.dumps({'scripts':len(records), 'unchanged':sum(x['unchanged_since_repair_start'] for x in records),
        'formal_references':sum(any(r['formal_source'] for r in x['references']) for x in records),
        'unsafe_dotted_imports':sum(x['unsafe_dotted_return'] for x in dynamic)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare','inventory'])
    parser.add_argument('--root', type=Path)
    args = parser.parse_args()
    if args.action=='inventory':
        inventory()
    else:
        root = start_new_cluster(args.root)
        prepare_domains(root)
        print(json.dumps({'prepared':True, 'port':PORT, 'targets_file':str(root/'targets.json')}))
