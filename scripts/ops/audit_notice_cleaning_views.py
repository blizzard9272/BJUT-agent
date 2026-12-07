"""Read-only audit of raw body, cleaned body, and stored retrieval chunks."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import csv
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend/src'))
NAV = re.compile(r'(?m)^[ \t]*(?:上\s*一\s*[篇条]|下\s*一\s*[篇条]|上篇|下篇)\s*[:：][^\n]*')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists(), 'choose_new_audit_output'
    config_path = ROOT/'var/config/personal.local.json'
    config_raw = config_path.read_bytes()
    config = json.loads(config_raw)
    os.environ.update(config)
    os.environ['BJUT_PROVIDER_CALLS_ALLOWED'] = 'false'
    runtime_path = Path(config['BJUT_RUNTIME_FILE'])
    runtime_raw = runtime_path.read_bytes()
    target = Path(json.loads(runtime_raw)['target'])
    from persistence.storage import connect
    from ingestion.notice_cleaning import VERSION, for_document

    def snapshot():
        with closing(connect(target)) as c:
            c.execute('BEGIN')
            c.execute('SET TRANSACTION READ ONLY')
            docs = [dict(r) for r in c.execute('SELECT * FROM documents ORDER BY id')]
            chunks = [dict(r) for r in c.execute('SELECT * FROM chunks ORDER BY id')]
            state = dict(c.execute('SELECT * FROM retrieval_state WHERE id=1').fetchone())
        return docs, chunks, state

    docs, chunks, state = snapshot()
    def fingerprint(value):
        return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    bydoc = defaultdict(list)
    for r in chunks:
        bydoc[r['document_id']].append(r)
    cases = []
    for d in docs:
        if d['source_kind'] != 'web':
            continue
        raw = list(NAV.finditer(d['body'] or ''))
        cleaning = for_document(d)
        clean = list(NAV.finditer(cleaning.clean_body))
        dirty_chunks = []
        for row in bydoc[d['id']]:
            hits = {key: [m[0] for m in NAV.finditer(row.get(key) or '')] for key in ('body', 'context')}
            if any(hits.values()):
                dirty_chunks.append({'chunk_id': row['id'], 'locator': row['locator'], 'hits': hits,
                                     'same_document_version': row['document_fingerprint'] == d['content_fingerprint']})
        if not raw and not clean and not dirty_chunks:
            continue
        cases.append({'document_id': d['id'], 'enabled': bool(d['enabled']), 'title': d['title'],
            'content_fingerprint': d['content_fingerprint'], 'raw_body_sha256': sha256(d['body'].encode()).hexdigest(),
            'detail_route': f'#materials/{d["id"]}', 'media_route': f'#materials/{d["id"]}?tab=media',
            'raw_navigation': [{'start': m.start(), 'end': m.end(), 'text': m[0]} for m in raw],
            'clean_navigation': [m[0] for m in clean], 'dirty_chunks': dirty_chunks,
            'classification': 'index_navigation_residual' if dirty_chunks else 'cleaning_navigation_residual' if clean else 'raw_view_only',
            'matches_user_example': '网络文明创建案例' in d['title'] or '京彩向尚' in d['title']})
    docs_after, chunks_after, state_after = snapshot()
    assert fingerprint(docs) == fingerprint(docs_after), 'source_changed_during_audit'
    assert fingerprint(chunks) == fingerprint(chunks_after) and state == state_after, 'index_changed_during_audit'
    assert config_path.read_bytes() == config_raw and runtime_path.read_bytes() == runtime_raw
    counts = Counter(r['classification'] for r in cases)
    summary = {'scope': 'all stored web documents including disabled; index body and context independently scanned',
        'documents_total': len(docs), 'web_documents': sum(d['source_kind'] == 'web' for d in docs),
        'enabled_web_documents': sum(d['source_kind'] == 'web' and bool(d['enabled']) for d in docs),
        'affected_documents': len(cases), 'enabled_affected_documents': sum(r['enabled'] for r in cases),
        'classification_counts': dict(counts), 'raw_navigation_lines': sum(len(r['raw_navigation']) for r in cases),
        'clean_navigation_lines': sum(len(r['clean_navigation']) for r in cases),
        'index_navigation_chunks': sum(len(r['dirty_chunks']) for r in cases),
        'cleaning_version': VERSION, 'retrieval_version': state['version'], 'retrieval_status': state['status'],
        'source_sha256': fingerprint(docs), 'chunks_sha256': fingerprint(chunks), 'index_checksum': state['checksum'],
        'originals_unchanged': True, 'index_unchanged': True, 'provider_requests': 0,
        'user_examples': [{'id': r['document_id'], 'title': r['title'], 'classification': r['classification']} for r in cases if r['matches_user_example']]}
    args.output.mkdir(parents=True)
    for name, value in [('summary.json', summary), ('affected-documents.private.json', cases)]:
        (args.output/name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    fields = ['document_id','enabled','title','classification','raw_navigation_lines','clean_navigation_lines','index_navigation_chunks','detail_route','media_route']
    with (args.output/'affected-documents.private.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in cases:
            writer.writerow({k: r[k] for k in fields if k in r} | {
                'raw_navigation_lines': len(r['raw_navigation']), 'clean_navigation_lines': len(r['clean_navigation']),
                'index_navigation_chunks': len(r['dirty_chunks'])})
    print(json.dumps(summary, ensure_ascii=True), flush=True)

if __name__ == '__main__':
    main()
