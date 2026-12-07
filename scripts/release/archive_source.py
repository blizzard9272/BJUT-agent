"""Local source audit/snapshot. Never imports or starts the application."""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from uuid import uuid4
import zipfile

ROOT = Path(__file__).resolve().parents[2]
RELEASES = ROOT / 'var/releases/source-audit'
REQUIRED = {
    '.gitignore', '.gitattributes', 'README.md', 'VERSION', 'CHANGELOG.md',
    'backend/pyproject.toml', 'backend/requirements.lock.txt', 'backend/.env.example',
    'backend/src/main.py', 'backend/src/core/paths.py', 'backend/src/core/launcher.py',
    'backend/src/agent/rag_graph.py', 'backend/src/agent/personal_graph.py',
    'backend/src/retrieval/evidence_retrieval.py', 'backend/src/retrieval/index_maintenance.py',
    'backend/src/security/cloud_scope.py', 'backend/src/security/cloud_embedding.py',
    'backend/src/documents/cloud_ocr.py', 'backend/src/ingestion/notice_cleaning.py',
    'backend/migrations/versions/p3_0006.py', 'backend/migrations/cloud_versions/cloud_0001.py',
    'frontend/package-lock.json', 'frontend/src/App.vue',
    'services/portal-collector/src/collector.mjs', 'services/portal-collector/package-lock.json',
    'services/document-parser/src/worker.py', 'services/document-parser/requirements.lock.txt',
    'scripts/project.ps1', 'scripts/dev/backend.ps1', 'scripts/test.ps1',
    'scripts/ops/asset_backup.py', 'scripts/ops/local_services.py',
    'configs/deployment.example.json', 'docs/SETUP.md', 'docs/ARCHITECTURE.md',
    'docs/TESTING.md', 'scripts/release/archive_source.py',
    'backend/tests/conftest.py', 'backend/tests/test_source_archive.py',
    'backend/tests/personal/test_conversations.py',
    'services/portal-collector/tests/runtime-budget.test.mjs',
}

PRIVATE_PROBES = (
    'services/portal-collector/private/edge-profile/Default/Cookies',
    'services/portal-collector/node_modules/playwright/index.mjs',
    'services/document-parser/.venv/pyvenv.cfg',
    'services/document-parser/office-runtime.json',
    'configs/deployment.local.json',
    'var/runtime/personal.json',
    'backend/src/core/.env', 'backend/src/persistence/private/secret.json',
    'backend/tests/_output/source-migration/private-evidence.json',
    'backend/src/parsing/runtime/office-runtime.json',
    'backend/.env', 'backend/data/bjut.sqlite3', 'backend/.venv/pyvenv.cfg',
    'frontend/node_modules/example/index.js', 'frontend/dist/index.html',
    'work/P1_PostgreSQL/runtime/.private/admin.url',
    'work/P1_PostgreSQL/runtime/cluster/PG_VERSION',
    'work/P3_Intranet/Personal/runtime/personal.json',
    'work/P3_Intranet/Personal/private/edge-profile/Default/Cookies',
    'work/P3_Intranet/Personal/private/approved-origins.json',
    'work/P3_Intranet/Personal/runs/example/network.jsonl',
    'work/P3_Intranet/Personal/review_20261022_daily/real-final.json',
    'work/P3_Intranet/Personal/frontend/node_modules/vue/index.js',
    'work/P3_Intranet/Personal/frontend/dist/index.html',
    'work/P3_Intranet/Personal/portal/node_modules/playwright/index.mjs',
    'work/P3_Intranet/Ollama/models/blobs/example', 'work/releases/example/source.zip',
    'output/example.png', '.playwright-cli/example.yml', 'unknown-private-file.txt',
    'work/P3_Intranet/Personal/AssetRuntime/.venv/pyvenv.cfg',
    'work/P3_Intranet/Personal/AssetRuntime/office-runtime.json',
    'work/P3_Intranet/Personal/AssetRuntime/downloads/private-package.tar.gz',
    'work/P3_Intranet/Personal/AssetRuntime/office-root/program/soffice',
)
PRIVATE_PARTS = {'.venv', 'node_modules', 'dist', '__pycache__', '.pytest_cache', 'private',
    '.private', 'runtime', 'runs', 'targets', 'backups', 'uploads', 'models', 'edge-profile', '_output'}
PRIVATE_EXTENSIONS = {'.log', '.jsonl', '.db', '.dump', '.zip', '.7z', '.gz', '.tar', '.pem', '.key'}
TEXT_EXTENSIONS = {'.py', '.ps1', '.md', '.json', '.txt', '.toml', '.js', '.mjs', '.vue', '.css', '.html', '.svg'}
PLACEHOLDERS = {'test', 'password', 'test-password', 'fake-password', 'example', 'placeholder', 'dummy', 'x', 'y'}
SECRET_RULES = (
    ('provider_key', re.compile(r'\bsk-[A-Za-z0-9_-]{24,}')),
    ('private_key', re.compile(r'-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----')),
    ('database_password', re.compile(r'postgres(?:ql)?(?:\+\w+)?://[^/\s:\'"{}]+:([^@\s\'"{}]+)@')),
    ('literal_credential', re.compile(r'''(?im)\b(?:DASHSCOPE_API_KEY|FIRECRAWL_API_KEY|api_key|access_token|client_secret|password)\s*[:=]\s*['"]([A-Za-z0-9_./+=-]{24,})['"]''')),
)


def git(arguments, prefix=()):
    result = subprocess.run(['git', *prefix, *arguments], cwd=ROOT, capture_output=True)
    if result.returncode:
        raise RuntimeError('git_operation_failed: ' + arguments[0])
    return result.stdout


def allowed_source(relative):
    parts = PurePosixPath(relative).parts
    if len(parts) == 1:
        return parts[0] in {'.gitignore', '.gitattributes', 'AGENTS.md', 'README.md', 'VERSION', 'CHANGELOG.md'}
    if parts[0] == 'backend':
        return parts[1] in {'src', 'migrations', 'tests', 'seed'} or relative in {
            'backend/.gitignore', 'backend/.env.example', 'backend/pyproject.toml',
            'backend/requirements.txt', 'backend/requirements.lock.txt',
            'backend/requirements-test.txt', 'backend/README.md'}
    if parts[0] == 'frontend':
        return parts[1] in {'src', 'public'} or parts[1] in {
            '.gitignore', 'index.html', 'package.json', 'package-lock.json', 'vite.config.js', 'README.md'}
    if parts[0] == 'services' and len(parts) > 2:
        return (parts[1] in {'portal-collector', 'document-parser'} and
                (parts[2] in {'src', 'tests'} or parts[2] in {'package.json', 'package-lock.json',
                 'README.md', 'requirements.lock.txt', 'office-runtime.example.json'}))
    return parts[0] in {'scripts', 'docs', 'configs'}


def private_path(relative):
    parts = PurePosixPath(relative.lower()).parts
    name = parts[-1]
    return (any(part in PRIVATE_PARTS for part in parts) or relative.lower().startswith('backend/data/')
        or name.endswith('.local.json') or name == 'office-runtime.json'
        or (name.startswith('.env') and name != '.env.example')
        or Path(name).suffix in PRIVATE_EXTENSIONS or '.sqlite' in name)


def audit(prefix):
    names = sorted(set(git(['ls-files', '--cached', '--others', '--exclude-standard', '-z'], prefix)
        .decode('utf-8').split('\0')) - {''})
    names = [name for name in names if (ROOT/name).is_file()]
    findings = [{'path': name, 'kind': 'required_source_missing'} for name in sorted(REQUIRED - set(names))]
    ignored = subprocess.run(['git', *prefix, 'check-ignore', '--no-index', '--stdin', '-z'], cwd=ROOT,
        input=('\0'.join(PRIVATE_PROBES) + '\0').encode(), capture_output=True)
    if ignored.returncode not in (0, 1):
        raise RuntimeError('ignore_probe_failed')
    private_ignored = set(ignored.stdout.decode('utf-8').split('\0')) - {''}
    findings += [{'path': name, 'kind': 'private_ignore_probe_exposed'} for name in sorted(set(PRIVATE_PROBES) - private_ignored)]
    payloads, manifest, placeholders, seen_case = {}, [], [], set()
    for relative in names:
        path = ROOT / relative
        if relative.lower() in seen_case:
            findings.append({'path': relative, 'kind': 'case_collision'})
        seen_case.add(relative.lower())
        if private_path(relative) or not allowed_source(relative):
            findings.append({'path': relative, 'kind': 'not_source_allowlisted'})
            continue  # Never read accidentally included private files.
        if not path.is_file() or path.resolve() != path.absolute():
            findings.append({'path': relative, 'kind': 'missing_or_linked_source'})
            continue
        if path.stat().st_size > 2_000_000:
            findings.append({'path': relative, 'kind': 'large_file_needs_review'})
            continue
        payload = path.read_bytes()
        if path.suffix in TEXT_EXTENSIONS or path.name in {'.gitignore', '.env.example', 'VERSION'}:
            try:
                content = payload.decode('utf-8-sig')
            except UnicodeDecodeError:
                findings.append({'path': relative, 'kind': 'non_utf8_text'})
                continue
            for kind, pattern in SECRET_RULES:
                for match in pattern.finditer(content):
                    value = match.group(1) if match.lastindex else match.group()
                    if value.lower() in PLACEHOLDERS or value.startswith(('sk-test-', 'sk-example-', 'sk-fake-')):
                        placeholders.append({'path': relative, 'kind': kind})
                    else:
                        findings.append({'path': relative, 'line': content.count('\n', 0, match.start()) + 1, 'kind': kind})
        payloads[relative] = payload
        manifest.append({'path': relative, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()})
    return payloads, {'files': manifest, 'file_count': len(manifest), 'total_bytes': sum(r['bytes'] for r in manifest),
        'private_probes': len(PRIVATE_PROBES), 'private_probes_ignored': len(private_ignored),
        'findings': findings, 'synthetic_placeholders': placeholders}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not RELEASES.resolve().is_relative_to(ROOT):
        raise RuntimeError('release_directory_outside_workspace')
    audit_dir = RELEASES / '_audit' / uuid4().hex
    audit_dir.mkdir(parents=True, exist_ok=False)
    empty = audit_dir / 'empty-excludes'
    empty.write_text('', encoding='utf-8')
    options = ['-c', 'core.excludesFile=' + str(empty)]
    existing = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=ROOT, capture_output=True)
    if existing.returncode == 0:
        if Path(existing.stdout.decode('utf-8').strip()).resolve() != ROOT:
            raise RuntimeError('refusing_parent_repository')
        prefix = options
    else:
        repo = audit_dir / 'review.git'
        git(['init', '--bare', '--quiet', str(repo)])
        prefix = [*options, '--git-dir=' + str(repo), '--work-tree=' + str(ROOT)]
    payloads, report = audit(prefix)
    report.update({'checked_at': datetime.now().astimezone().isoformat(), 'formal_git_existed': existing.returncode == 0,
        'formal_git_modified': False, 'application_actions': 0, 'network_calls': 0})
    with (audit_dir / 'audit.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    if report['findings']:
        print(json.dumps({'passed': False, 'file_count': report['file_count'], 'findings': report['findings'],
            'audit': str(audit_dir.relative_to(ROOT))}, ensure_ascii=False))
        return 1
    result = {'passed': True, 'file_count': report['file_count'], 'total_bytes': report['total_bytes'],
        'private_probes_ignored': report['private_probes_ignored'], 'audit': str(audit_dir.relative_to(ROOT))}
    if args.output:
        output = args.output.resolve()
        if not output.is_relative_to(RELEASES.resolve()) or output == RELEASES.resolve() or os.path.lexists(output):
            raise RuntimeError('output_must_be_new_directory_inside_work_releases')
        output.mkdir(parents=True, exist_ok=False)
        version = payloads['VERSION'].decode('utf-8').strip()
        if not re.fullmatch(r'\d+\.\d+\.\d+', version):
            raise RuntimeError('invalid_archive_version')
        archive = output / f'BJUT-agent-v{version}-source.zip'
        with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as bundle:
            for relative, payload in sorted(payloads.items()):
                info = zipfile.ZipInfo(f'BJUT-agent-v{version}/' + relative, date_time=(2026, 10, 23, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                bundle.writestr(info, payload)
        with zipfile.ZipFile(archive) as bundle:
            for row in report['files']:
                if hashlib.sha256(bundle.read(f'BJUT-agent-v{version}/' + row['path'])).hexdigest() != row['sha256']:
                    raise RuntimeError('archive_verification_failed')
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        report.update({'archive': archive.name, 'archive_sha256': checksum, 'archive_verified': True})
        with (output / 'manifest.json').open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
        (output / 'SHA256SUMS.txt').write_text(checksum + '  ' + archive.name + '\n', encoding='ascii')
        result.update({'archive': str(archive.relative_to(ROOT)), 'archive_sha256': checksum})
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
