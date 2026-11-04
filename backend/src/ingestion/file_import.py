"""Bounded UTF-8/PDF previews; confirm saves original + text without overwriting."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from threading import RLock
import time
from uuid import uuid4

from documents.file_documents import MAX_FILE_BYTES, file_name, text_body, file_fingerprint, original_path
from documents.pdf_documents import MAX_PDF_BYTES, extract_pdf, page_body
from persistence.storage import connect
from retrieval.search import build_index, paragraphs
from ingestion.web_import import ImportProblem, ImportService, PREVIEW_SECONDS


@dataclass
class FilePreview:
    document: dict
    raw: bytes
    created: float
    expires_at: str


def write_original(document, raw, db_path):
    path = original_path(document,db_path)
    path.parent.mkdir(exist_ok=True)
    # Exclusive creation never replaces a same-name original, even on collision.
    created = False
    try:
        with path.open('xb') as stream:
            created = True
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if created:path.unlink(missing_ok=True)
        raise
    return path


class FileImportService:
    def __init__(self, db_path: Path, *, index_builder=build_index):
        self.db_path = db_path
        self.previews: dict[str,FilePreview] = {}
        self.lock = RLock()
        self.indexer = ImportService(db_path,index_builder=index_builder)

    def preview(self, name, raw, title=''):
        is_pdf = str(name).lower().endswith('.pdf')
        if len(raw) > (MAX_PDF_BYTES if is_pdf else MAX_FILE_BYTES):
            raise ImportProblem('too_large','PDF最大5 MiB，文本文件最大1 MiB；未生成预览。',413)
        try:
            name = file_name(name)
            pages = extract_pdf(raw) if is_pdf else None
            body = page_body(pages) if is_pdf else text_body(raw)
            if not any(terms for _,_,_,terms in paragraphs(body,allow_latin=True)):
                raise ValueError('正文缺少可检索词语，请选择含完整文字段落的资料。')
        except ValueError as error:
            raise ImportProblem('invalid_file',str(error)) from None
        title = title.strip() or Path(name).stem
        from security.data_domains import require_simulated
        require_simulated(self.db_path,title,body)
        if len(title) > 200 or re_control(title):
            raise ImportProblem('invalid_title','标题不得超过200字符或包含控制字符。')
        with self.lock:
            self.previews = {key:p for key,p in self.previews.items() if time.monotonic()-p.created < PREVIEW_SECONDS}
            if len(self.previews) >= 20:
                raise ImportProblem('preview_limit','待处理预览过多，请取消旧预览或等待十五分钟后再试。',429)
            document = {'source_kind':'file','url':None,'published_at':None,'title':title,'body':body,
                        'file_name':name,'file_path':uuid4().hex+Path(name).suffix.lower(),
                        'file_size':len(raw),'file_sha256':sha256(raw).hexdigest()}
            if pages is not None:document['pages_json'] = json.dumps(pages,ensure_ascii=False,separators=(',',':'))
            document['content_fingerprint'] = file_fingerprint(document)
            key = uuid4().hex
            preview = FilePreview(document,raw,time.monotonic(),(datetime.now(timezone.utc)+timedelta(seconds=PREVIEW_SECONDS)).isoformat())
            self.previews[key] = preview
            return {k:v for k,v in document.items() if k not in {'file_path','pages_json'}} | {
                'pages':pages,
                'preview_id':key,'expires_at':preview.expires_at,
                'warnings':['发布日期未提供，留空；本资料为上传文件，不代表学校官网发布。',
                            *(['PDF按物理页提取文字；请逐页核对正文、表格与阅读顺序，不含OCR。',
                               '无可提取文字页面：'+('、'.join(str(p['page_number']) for p in pages if not p['body']) or '无')+'；这些页面不参与检索，后续页码保持原编号。'] if is_pdf else
                              ['Markdown按纯文本保存；仅规范BOM、换行和首尾空白，原件字节完整保留。'])]}

    def cancel(self,key):
        with self.lock:self.previews.pop(key,None)
        return {'status':'cancelled'}

    def reindex(self,document_id):
        return self.indexer.reindex(document_id)

    def confirm(self,key):
        with self.lock:
            saved_id = None
            path = None
            try:
                with closing(connect(self.db_path)) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    receipt = c.execute('SELECT document_id,result_json FROM file_import_receipts WHERE preview_id=?',(key,)).fetchone()
                    if receipt:
                        if receipt['result_json']:
                            return json.loads(receipt['result_json'])
                        saved_id = receipt['document_id']  # Recover an interrupted post-save indexing step.
                    else:
                        preview = self.previews.get(key)
                        if preview is None or time.monotonic()-preview.created >= PREVIEW_SECONDS:
                            raise ImportProblem('preview_expired','预览已取消、过期或服务已重启，请重新上传核对；已确认资料可在资料库查看。',410)
                        d = preview.document
                        path = write_original(d,preview.raw,self.db_path)
                        fields = ['title','body','source_kind','url','published_at','file_path','file_name','file_sha256','file_size','content_fingerprint']
                        cursor = c.execute('INSERT INTO documents ('+','.join(fields)+',collected_at) VALUES ('+','.join(['?']*11)+')',
                                           [d[k] for k in fields]+[datetime.now(timezone.utc).isoformat()])
                        saved_id = cursor.lastrowid
                        if d.get('pages_json') is not None:
                            c.execute('UPDATE documents SET pages_json=? WHERE id=?',(d['pages_json'],saved_id))
                        c.execute('INSERT INTO file_import_receipts(preview_id,document_id) VALUES(?,?)',(key,saved_id))
            except (OSError,sqlite3.Error):
                if path is not None:path.unlink(missing_ok=True)
                raise ImportProblem('save_failed','原件或资料保存失败，没有完成收录；请检查数据目录空间与权限后重试同份确认。',500) from None
            result = self.reindex(saved_id)
            with closing(connect(self.db_path)) as c,c:
                c.execute('UPDATE file_import_receipts SET result_json=? WHERE preview_id=?',(json.dumps(result,ensure_ascii=False),key))
            self.previews.pop(key,None)
            return result


def re_control(value):
    return any(ord(ch)<32 or ord(ch)==127 for ch in value)
