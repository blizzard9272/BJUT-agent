"""Add attachment chunks without renumbering unrelated, still-current citations."""
from contextlib import closing
from datetime import datetime,timezone
import json
from persistence.storage import connect
from retrieval.search import init_search_schema, source_fingerprint, paragraphs, chunk_checksum, IndexUnavailable, VERSION
from documents.pdf_documents import document_pages

def build_index(target):
    from retrieval.evidence_retrieval import configuration
    if configuration(target):
        from retrieval.search import build_index as rebuild
        return rebuild(target)
    init_search_schema(target)
    with closing(connect(target)) as c:
        try:
            with c:
                c.execute("INSERT INTO retrieval_state(id,status) VALUES(1,'building') ON CONFLICT(id) DO UPDATE SET status='building',error=NULL")
            with c:
                c.execute('BEGIN IMMEDIATE')
                previous=c.execute('SELECT manifest,version FROM retrieval_state WHERE id=1').fetchone()
                old=json.loads(previous['manifest'] or '{}') if previous else {}
                documents=[dict(row) for row in c.execute('SELECT * FROM documents WHERE enabled=1 ORDER BY id')]
                existing={row['document_id'] for row in c.execute('SELECT DISTINCT document_id FROM chunks')}
                manifest={};added=0
                for document in documents:
                    fingerprint=source_fingerprint(document,target);manifest[str(document['id'])]=fingerprint
                    if (previous and previous['version']==VERSION and old.get(str(document['id']))==fingerprint
                            and document['id'] in existing):continue
                    c.execute('DELETE FROM chunks WHERE document_id=?',(document['id'],))
                    pages=document_pages(document)
                    from ingestion.notice_cleaning import for_document, save_projection
                    cleaning=for_document(document) if document['source_kind']=='web' else None
                    if cleaning is not None:save_projection(target,document,cleaning)
                    for page in pages if pages is not None else [{'body':document['body'],'page_number':None}]:
                        for body,locator,context,terms in paragraphs(page['body'],allow_latin=document['source_kind']=='file',cleaning=cleaning):
                            if not terms:continue
                            number=page['page_number']
                            if number is not None:locator=f'第{number}页；'+locator
                            c.execute('''INSERT INTO chunks(document_id,body,locator,context,document_fingerprint,tokens_json,page_number)
                                VALUES(?,?,?,?,?,?,?)''',(document['id'],body,locator,context,fingerprint,json.dumps(terms,ensure_ascii=False),number));added+=1
                rows=c.execute('SELECT * FROM chunks ORDER BY id').fetchall()
                built=datetime.now(timezone.utc).isoformat()
                c.execute("UPDATE retrieval_state SET status='ready',version=?,manifest=?,checksum=?,built_at=?,error=NULL WHERE id=1",(VERSION,json.dumps(manifest,sort_keys=True),chunk_checksum(rows),built))
            return {'status':'ready','added_chunks':added,'documents':len(documents),'built_at':built,'embedding':{'status':'local_separate'}}
        except Exception as error:
            c.rollback()
            with c:c.execute("UPDATE retrieval_state SET status='failed',error=? WHERE id=1",(type(error).__name__,))
            raise IndexUnavailable('附件索引未完成，原件与解析快照保留，可重试。') from error
