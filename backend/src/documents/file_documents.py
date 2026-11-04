"""Uploaded file identity and original checks. No caller-supplied disk paths."""
from hashlib import sha256
import json
from pathlib import Path
import re
from documents.pdf_documents import MAX_PDF_BYTES, document_pages, extract_pdf, page_body

MAX_FILE_BYTES = 1024 * 1024
MAX_BODY_CHARS = 100000


def file_name(value: str) -> str:
    if (not value or len(value) > 180 or value != value.strip()
            or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', value)
            or Path(value).suffix.lower() not in {'.txt','.md','.pdf'}
            or value.startswith('.') or value.endswith(('.', ' '))
            or re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])',value.split('.')[0],re.I)):
        raise ValueError('仅接受 .txt／.md／.pdf 文件名，不允许路径、特殊设备名或特殊字符。')
    return value


def text_body(raw: bytes) -> str:
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('文件超过 1 MiB 上限。')
    try:
        text = raw.decode('utf-8-sig', errors='strict')
    except UnicodeDecodeError:
        raise ValueError('编码不支持；请另存为 UTF-8 或 UTF-8 BOM 后上传。') from None
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', text):
        raise ValueError('内容含二进制或不可接受的控制字符，不能作为文字资料。')
    body = text.replace('\r\n','\n').replace('\r','\n').strip()
    if not body:
        raise ValueError('文件没有可收录正文；空文件、BOM或纯空白不能保存。')
    if len(body) > MAX_BODY_CHARS:
        raise ValueError('正文超过十万字符上限。')
    return body


def file_fingerprint(document: dict) -> str:
    file_name(document['file_name'])
    is_pdf = document['file_name'].lower().endswith('.pdf')
    if (document['url'] is not None or document['published_at'] is not None
            or not re.fullmatch(r'[a-f0-9]{32}\.(txt|md|pdf)', document['file_path'] or '')
            or Path(document['file_path']).suffix != Path(document['file_name']).suffix.lower()
            or not re.fullmatch(r'[a-f0-9]{64}', document['file_sha256'] or '')
            or not 0 < document['file_size'] <= (MAX_PDF_BYTES if is_pdf else MAX_FILE_BYTES)
            or not document['title'].strip() or not document['body'].strip()):
        raise ValueError('上传资料元数据无效。')
    fields = ['title','body','source_kind','url','published_at','file_name','file_path','file_sha256','file_size']
    values = {k:document[k] for k in fields}
    if is_pdf:
        pages = document_pages(document)
        if pages is None or page_body(pages)!=document['body']:raise ValueError('PDF正文与逐页预览不一致。')
        values['pages'] = pages
    elif document.get('pages_json') is not None:
        raise ValueError('文本资料不能绑定PDF页码。')
    payload = json.dumps(values,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return sha256(payload.encode('utf-8')).hexdigest()


def original_path(document: dict, db_path: Path) -> Path:
    from security.data_domains import assert_target
    assert_target(db_path)
    file_fingerprint(document)  # Validate the generated basename before any path operation.
    parent = db_path.resolve().parent
    directory = parent/'uploads'
    path = directory/document['file_path']
    if (directory.is_symlink() or directory.resolve().parent != parent
            or path.is_symlink() or path.resolve().parent != directory.resolve()):
        raise ValueError('原件存储位置不符合受控目录要求。')
    return path


def read_original(document: dict, db_path: Path) -> bytes:
    try:
        path = original_path(document, db_path)
        with path.open('rb') as stream:
            raw = stream.read(MAX_PDF_BYTES+1)
        pages = document_pages(document)
        matching_body = (extract_pdf(raw)==pages) if pages is not None else (text_body(raw)==document['body'])
        if (len(raw) != document['file_size'] or sha256(raw).hexdigest() != document['file_sha256']
                or not matching_body or file_fingerprint(document) != document['content_fingerprint']):
            raise ValueError('原件或已收录正文已变化。')
        return raw
    except (OSError,KeyError,TypeError) as error:
        raise ValueError('原件缺失或存储元数据无效。') from error


def source_metadata(document: dict) -> dict:
    is_file = document['source_kind'] == 'file'
    return {'source_kind':document['source_kind'], 'file_name':document.get('file_name') if is_file else None,
            'download_url':f'/api/documents/{document["id"]}/original' if is_file else None}
