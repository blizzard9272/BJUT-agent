"""Bounded physical-page text snapshots. No OCR, dates or metadata inference."""
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys

MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_PDF_CHARS = 100000
MAX_PAGE_STREAM = 2 * 1024 * 1024


def validate_pages(pages):
    if not isinstance(pages,list) or not 1 <= len(pages) <= MAX_PDF_PAGES:
        raise ValueError('PDF页数无效（最多50页）。')
    for number,page in enumerate(pages,1):
        if (not isinstance(page,dict) or set(page) != {'page_number','body'}
                or type(page['page_number']) is not int or page['page_number'] != number
                or not isinstance(page['body'],str)):
            raise ValueError('PDF物理页码或正文无效。')
    if sum(len(p['body']) for p in pages)>MAX_PDF_CHARS or not any(p['body'].strip() for p in pages):
        raise ValueError('PDF没有可提取文字，或正文超过十万字符；扫描件暂不支持OCR。')
    return pages


def page_body(pages):
    return '\n\n'.join(p['body'] for p in pages if p['body'])


def document_pages(document):
    return validate_pages(json.loads(document['pages_json'])) if document.get('pages_json') else None


@lru_cache(maxsize=4)
def _extract(raw):
    # Separate process bounds extraction time, including malformed content streams.
    try:
        result=subprocess.run([sys.executable,str(Path(__file__).resolve()),'extract'],input=raw,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=20,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        data=json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        raise ValueError('PDF解析超过20秒限制，请简化文件后重试。') from None
    except (OSError,ValueError):
        raise ValueError('PDF读取失败，无法生成可靠预览。') from None
    if 'error' in data:raise ValueError(data['error'])
    validate_pages(data['pages'])
    return result.stdout


def extract_pdf(raw):
    if len(raw)>MAX_PDF_BYTES:raise ValueError('PDF超过5 MiB上限。')
    if not raw.startswith(b'%PDF-'):raise ValueError('PDF格式无效或文件已损坏。')
    return json.loads(_extract(raw))['pages']  # New snapshot; callers cannot mutate cached data.


def worker(raw):
    from pypdf import PdfReader
    from pypdf import overwrite_configuration
    # Applied only in this short-lived parser process; no global server mutation.
    limits={key:MAX_PAGE_STREAM for key in ['maximum_declared_stream_length','array_based_stream_maximum_output_length',
                'lzw_maximum_output_length','run_length_maximum_output_length',
                'zlib_maximum_output_length','brotli_maximum_output_length']}
    overwrite_configuration(**limits,stream_decoding_work_maximum_length=4*MAX_PAGE_STREAM,
                            page_tree_maximum_entries=1000,xform_maximum_invocations_per_extraction=100)
    reader=PdfReader(BytesIO(raw),strict=True)
    if reader.is_encrypted:raise ValueError('不接受加密PDF，请提供未加密的公开原件。')
    if not 1<=len(reader.pages)<=MAX_PDF_PAGES:raise ValueError('PDF最多50页，请拆分后上传。')
    pages=[];total=0
    for number,page in enumerate(reader.pages,1):
        content=page.get_contents()
        if content is not None and len(content.get_data())>MAX_PAGE_STREAM:
            raise ValueError('PDF单页内容流超过2 MiB解析限制，请简化文件。')
        body=(page.extract_text(extraction_mode='plain') or '').replace('\r\n','\n').replace('\r','\n').strip()
        if '\ufffd' in body or any(ord(c)<32 and c not in '\n\t' for c in body):
            raise ValueError('PDF文字编码无法可靠提取，请核对原件；暂不支持OCR。')
        total+=len(body)
        if total>MAX_PDF_CHARS:raise ValueError('PDF正文超过十万字符上限。')
        pages.append({'page_number':number,'body':body})
    return validate_pages(pages)


if __name__=='__main__':
    try:
        data={'pages':worker(sys.stdin.buffer.read(MAX_PDF_BYTES+1))}
    except Exception as error:
        data={'error':str(error) if isinstance(error,ValueError) else 'PDF已损坏或内容无法可靠提取，请检查原件。'}
    sys.stdout.buffer.write(json.dumps(data,ensure_ascii=False).encode('utf-8'))
