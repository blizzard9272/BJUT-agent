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
RELEASES = ROOT / 'work/releases'
REQUIRED = {
    '.gitignore', 'README.md', 'VERSION', 'CHANGELOG.md', 'backend/.env.example',
    'backend/main.py', 'backend/local_model.py', 'backend/rag_graph.py',
    'backend/rag_langchain.py', 'backend/requirements.txt', 'backend/requirements.lock.txt',
    'backend/migrations/env.py', 'frontend/package-lock.json', 'tools/p1_demo.py',
    'tools/p1_database.py', 'tools/ollama_local.py', 'work/P3_Intranet/seed_simulated.py',
    'work/P3_Intranet/Ollama/wsl_egress_probe.py',
    'work/P3_Intranet/Personal/app/server.py', 'work/P3_Intranet/Personal/app/launcher.py',
    'work/P3_Intranet/Personal/app/p33_service.py', 'work/P3_Intranet/Personal/app/portal_store.py',
    'work/P3_Intranet/Personal/portal/collector.mjs',
    'work/P3_Intranet/Personal/portal/package-lock.json',
    'work/P3_Intranet/Personal/frontend/package-lock.json',
    'work/P3_Intranet/Personal/frontend/src/components/PortalWorkspace.vue',
    'work/P3_Intranet/Personal/tools/P33.ps1',
    'work/P3_Intranet/Personal/tools/SetupAssets.ps1',
    'work/P3_Intranet/Personal/AssetRuntime/requirements.lock.txt',
    'work/P3_Intranet/Personal/AssetRuntime/office-runtime.example.json',
    'docs/SETUP.md', 'docs/ARCHITECTURE.md', 'docs/VERSION_CONTROL.md',
    'docs/releases/v0.1.0.md', 'docs/maintenance/archive_source.py',
} | {f'backend/migrations/versions/{v}.py' for v in ('p1_0001', 'p2_0002', 'p3_0003', 'p3_0004')}
PRIVATE_PROBES = (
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
    '.private', 'runtime', 'runs', 'targets', 'backups', 'uploads', 'models', 'edge-profile'}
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


def frontend_source(parts):
    return (len(parts) == 1 and parts[0] in {'.gitignore', 'index.html', 'package.json',
        'package-lock.json', 'vite.config.js', 'README.md'}) or (len(parts) > 1 and parts[0] in {'src', 'public'})


def allowed_source(relative):
    parts = PurePosixPath(relative).parts
    name = parts[-1]
    if relative in {'.gitignore', 'README.md', 'AGENTS.md', 'CHANGELOG.md', 'VERSION'}:
        return True
    if parts[0] == 'backend':
        return (len(parts) == 2 and (name.endswith('.py') or name in {'.gitignore', '.env.example',
            'pyproject.toml', 'requirements.txt', 'requirements.lock.txt', 'README.md'})) or (
            len(parts) > 2 and parts[1] in {'migrations', 'tests', 'seed'})
    if parts[0] == 'frontend':
        return frontend_source(parts[1:])
    if parts[0] == 'tools':
        return len(parts) == 2 and name.endswith(('.py', '.ps1'))
    if parts[0] == 'docs':
        return name.endswith(('.md', '.py'))
    if relative in {'work/P3_Intranet/seed_simulated.py', 'work/P3_Intranet/Ollama/wsl_egress_probe.py'}:
        return True
    if relative.startswith('work/P3_Intranet/Personal/') and len(parts) >= 5:
        folder = parts[3]
        if folder in {'app', 'tests'}:
            return len(parts) == 5 and name.endswith('.py')
        if folder == 'portal':
            return len(parts) == 5 and (name.endswith('.mjs') or name in {'package.json', 'package-lock.json'})
        if folder == 'tools':
            return len(parts) == 5 and name in {'P33.ps1', 'upgrade_conversations.py', 'upgrade_processing.py', 'upgrade_assets.py', 'asset_backup.py', 'SetupAssets.ps1'}
        if folder == 'AssetRuntime':
            return len(parts) == 5 and name in {'requirements.lock.txt', 'office-runtime.example.json'}
        if folder == 'frontend':
            return frontend_source(parts[4:])
    return False


def private_path(relative):
    parts = PurePosixPath(relative.lower()).parts
    name = parts[-1]
    return (any(part in PRIVATE_PARTS for part in parts) or relative.lower().startswith('backend/data/')
        or (name.startswith('.env') and name != '.env.example')
        or Path(name).suffix in PRIVATE_EXTENSIONS or '.sqlite' in name)


def audit(prefix):
    names = sorted(set(git(['ls-files', '--cached', '--others', '--exclude-standard', '-z'], prefix)
        .decode('utf-8').split('\0')) - {''})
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
