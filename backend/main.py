"""Local documents, independent FAQs, retrieval and evidence-grounded generation."""

from contextlib import asynccontextmanager
import asyncio
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from storage import DEFAULT_DB_PATH, get_document, init_db, list_documents
from faqs import FAQUnavailable, get_faq, list_faqs
from faq_management import FAQService, SaveFAQ, ReviewFAQ, init_faq_schema
from retrieval import IndexUnavailable, init_search_schema, search
from qa import ask
from web_import import ImportService, ImportProblem
from web_update import UpdateService, init_update_schema
from file_import import FileImportService
from file_update import FileUpdateService, init_file_update_schema
from document_status import DocumentStatusService, init_status_schema, status_catalog
from file_documents import MAX_FILE_BYTES, read_original, source_metadata
from pdf_documents import MAX_PDF_BYTES, document_pages
from io import BytesIO
from version import APP_VERSION


class DocumentSummary(BaseModel):
    space_id: str | None = None
    data_domain: str = 'public'
    id: int
    title: str
    source_kind: Literal["web", "file"]
    url: str | None
    published_at: date | None
    collected_at: datetime
    content_fingerprint: str
    enabled: bool
    file_name: str | None = None
    file_size: int | None = None
    download_url: str | None = None


class PDFPage(BaseModel):
    page_number: int = Field(ge=1,le=50)
    body: str


class DocumentDetail(DocumentSummary):
    body: str
    file_path: str | None
    pages: list[PDFPage] | None = None


class FAQSource(BaseModel):
    id: int
    title: str
    url: str | None
    published_at: date | None
    collected_at: datetime
    excerpt: str
    reviewed_fingerprint: str
    document_id: int
    source_kind: Literal['web','file'] = 'web'
    file_name: str | None = None
    download_url: str | None = None
    locator: str
    status_revision: int = 0
    content_revisions: list[int]
    page_number: int | None = Field(default=None, ge=1, le=50)
    view_url: str | None = None


class FAQDetail(BaseModel):
    id: int
    question: str
    answer: str
    review_status: Literal['reviewed']
    reviewed_at: datetime
    available: Literal[True]
    sources: list[FAQSource]
    version: str


class SearchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=5, ge=1, le=5)


class SearchHit(BaseModel):
    attachment: dict | None = None
    space_id: str | None = None
    policy_revision: int | None = None
    chunk_id: int
    document_id: int
    title: str
    url: str | None
    source_kind: Literal['web','file'] = 'web'
    file_name: str | None = None
    download_url: str | None = None
    published_at: date | None
    collected_at: datetime
    admission_year: int | None
    locator: str
    excerpt: str
    content_fingerprint: str
    status_revision: int = Field(default=0,ge=0)
    score: float
    context: str
    page_number: int | None = Field(default=None,ge=1,le=50)
    view_url: str | None = None


class SearchResult(BaseModel):
    kind: Literal['retrieval']
    status: Literal['ok','no_results']
    query: str
    message: str
    indexed_at: datetime
    hits: list[SearchHit]
    retrieval_mode: Literal['bm25','hybrid'] = 'bm25'
    embedding_status: str = 'not_used'
    embedding_usage: dict = Field(default_factory=dict)


class AskInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    query: str = Field(min_length=1,max_length=1000)


class AgentHistoryMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    role: Literal['user','assistant']
    content: str = Field(min_length=1,max_length=1200)


class AgentAskInput(AskInput):
    history: list[AgentHistoryMessage] = Field(default_factory=list,max_length=4)
    thread_id: str | None = Field(default=None,pattern=r'^[a-f0-9]{32}$')
    request_id: str | None = Field(default=None,pattern=r'^[a-f0-9]{32}$')
    explicit_retry: bool = Field(default=False,strict=True)


class AgentDocumentConsent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    allow_external_ai: bool = Field(strict=True)
    expected_fingerprint: str = Field(min_length=64,max_length=64,pattern=r'^[a-f0-9]{64}$')


class ImportURLInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    url: str = Field(min_length=1, max_length=2048)


class ImportPreview(BaseModel):
    preview_id: str
    title: str
    body: str
    url: str
    published_at: date | None
    expires_at: datetime
    content_fingerprint: str
    warnings: list[str]


class ImportResult(BaseModel):
    status: Literal['saved', 'saved_index_failed', 'already_exists']
    document_id: int
    index_status: Literal['ready', 'failed', 'unchanged']
    message: str


class FilePreviewResult(BaseModel):
    preview_id: str
    title: str
    body: str
    source_kind: Literal['file']
    url: None
    published_at: None
    file_name: str
    file_size: int
    file_sha256: str
    content_fingerprint: str
    expires_at: datetime
    warnings: list[str]
    pages: list[PDFPage] | None = None


class UpdateVersion(BaseModel):
    title: str
    body: str
    url: str
    published_at: date | None
    content_fingerprint: str


class AffectedFAQ(BaseModel):
    id: int
    question: str
    review_status: Literal['pending', 'reviewed']


class UpdatePreview(BaseModel):
    preview_id: str
    document_id: int
    before: UpdateVersion
    after: UpdateVersion
    expires_at: datetime
    warnings: list[str]
    affected_faqs: list[AffectedFAQ]


class UpdateCheck(BaseModel):
    status: Literal['unchanged', 'changed']
    document_id: int
    checked_at: datetime
    message: str
    preview: UpdatePreview | None


class UpdateResult(BaseModel):
    status: Literal['updated', 'updated_semantic_degraded', 'updated_index_failed', 'updated_index_pending']
    document_id: int
    bm25_status: Literal['ready', 'failed', 'pending']
    semantic_status: Literal['ready', 'degraded', 'disabled', 'pending']
    affected_faq_ids: list[int]
    message: str


class UpdateInfo(BaseModel):
    document_id: int
    checked_at: datetime | None
    last_check_status: str | None
    check_message: str | None
    updated_at: datetime | None
    revision: int
    pending_preview: UpdatePreview | None
    last_result: UpdateResult | None
    affected_faqs: list[AffectedFAQ]


class FileUpdateVersion(BaseModel):
    title: str
    body: str
    source_kind: Literal['file']
    url: None
    published_at: None
    file_name: str
    file_size: int
    file_sha256: str
    content_fingerprint: str
    pages: list[PDFPage] | None = None


class FileUpdatePreview(UpdatePreview):
    before: FileUpdateVersion
    after: FileUpdateVersion


class FileUpdateCheck(BaseModel):
    status: Literal['unchanged','changed']
    document_id: int
    message: str
    preview: FileUpdatePreview | None


class FileUpdateInfo(BaseModel):
    document_id: int
    updated_at: datetime | None
    revision: int
    pending_preview: FileUpdatePreview | None
    last_result: UpdateResult | None
    affected_faqs: list[AffectedFAQ]


class AnswerParagraph(BaseModel):
    text: str
    source_ids: list[int]
    scope_contexts: list[str]


class AnswerSource(SearchHit):
    citation_id: int


class AskResult(BaseModel):
    kind: Literal['qa']
    status: Literal['ok','no_results','insufficient','error']
    query: str
    message: str
    paragraphs: list[AnswerParagraph]
    unknowns: list[str]
    sources: list[AnswerSource]
    retrieval: SearchResult
    model_called: bool
    model: str | None
    usage: dict[str,int]
    error_code: str | None


class StatusInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool = Field(strict=True)


class StatusDocument(BaseModel):
    title: str
    source_kind: Literal['web','file']
    file_name: str | None
    url: str | None
    content_fingerprint: str
    enabled: bool


class StatusPreview(BaseModel):
    preview_id: str
    document_id: int
    expires_at: datetime
    target_enabled: bool
    document: StatusDocument
    affected_faqs: list[AffectedFAQ]


class StatusResult(BaseModel):
    status: Literal['disabled','restored']
    document_id: int
    enabled: bool
    bm25_status: Literal['ready','pending','failed']
    semantic_status: Literal['ready','pending','disabled','degraded']
    affected_faq_ids: list[int]
    message: str


class StatusInfo(BaseModel):
    document_id: int
    enabled: bool
    revision: int
    pending_preview: StatusPreview | None
    last_result: StatusResult | None
    affected_faqs: list[AffectedFAQ]


def create_app(db_path: Path = DEFAULT_DB_PATH, *, model_client=None, import_service=None, file_service=None, update_service=None, file_update_service=None, status_service=None, frontend_dist: Path | None = None, runtime_info: dict | None = None) -> FastAPI:
    db_path = db_path.resolve()
    importer = import_service or ImportService(db_path)
    files = file_service or FileImportService(db_path)
    updates = update_service or UpdateService(db_path, fetcher=importer.fetcher, lock=importer.lock)
    replacements = file_update_service or FileUpdateService(db_path, lock=importer.lock)
    statuses = status_service or DocumentStatusService(db_path, lock=importer.lock)
    faq_manager = FAQService(db_path)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        await run_in_threadpool(init_search_schema, db_path)
        await run_in_threadpool(init_update_schema, db_path)
        await run_in_threadpool(init_file_update_schema, db_path)
        await run_in_threadpool(init_status_schema, db_path)
        await run_in_threadpool(init_faq_schema, db_path)
        from rag_consent import init_schema as init_rag_consent_schema
        await run_in_threadpool(init_rag_consent_schema,db_path)
        yield

    application = FastAPI(title="BJUT Agent API", version=APP_VERSION, lifespan=lifespan)
    from data_domains import SpaceMiddleware,policy,stamp,DomainDenied,MESSAGE
    application.add_middleware(SpaceMiddleware,target=db_path)

    @application.exception_handler(DomainDenied)
    async def domain_denied(request: Request,error: DomainDenied):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=403,content={'detail':{'code':error.code,
            'message':MESSAGE if error.code=='internal_model_unconfigured' else '资料域或外发策略拒绝此操作。'}})

    def domain_metadata():
        value=policy(db_path)
        return {'space_id':value['space_id'],'data_domain':value['data_domain']} if value else {}

    @application.get('/api/runtime', tags=['health'])
    def runtime() -> dict:
        from postgres_store import is_postgres, runtime_database
        actual = {'storage': runtime_database(db_path)} if is_postgres(db_path) else {}
        from importlib.metadata import version
        orchestration={'engine':'langgraph-stategraph','state_version':1,'external_tracing':False,
            'versions':{name:version(name) for name in ['langgraph','langchain-core','langgraph-checkpoint-postgres']}}
        return {'version': APP_VERSION, 'mode': 'application', **(runtime_info or {}), **actual,
            'data_space':policy(db_path),
            **({'orchestration':orchestration} if is_postgres(db_path) else {})}

    def import_call(function, *args):
        try:
            return function(*args)
        except ImportProblem as error:
            raise HTTPException(status_code=error.status, detail={'code': error.code, 'message': str(error), 'document_id': error.document_id}) from None

    @application.get('/api/document-status', tags=['documents'])
    def source_status() -> dict:
        return status_catalog(db_path)

    @application.get('/api/faq-management', tags=['faq-maintenance'])
    def managed_faqs() -> list[dict]:
        return faq_manager.list()

    @application.get('/api/faq-management/sources/{document_id}', tags=['faq-maintenance'])
    def faq_candidate(document_id: int) -> dict:
        return import_call(faq_manager.candidate, document_id)

    @application.get('/api/faq-management/{faq_id}', tags=['faq-maintenance'])
    def managed_faq(faq_id: int) -> dict:
        return import_call(faq_manager.get, faq_id)

    @application.post('/api/faq-management', tags=['faq-maintenance'])
    def create_faq(request: SaveFAQ) -> dict:
        return import_call(faq_manager.save, None, request)

    @application.put('/api/faq-management/{faq_id}', tags=['faq-maintenance'])
    def edit_faq(faq_id: int, request: SaveFAQ) -> dict:
        return import_call(faq_manager.save, faq_id, request)

    @application.post('/api/faq-management/{faq_id}/review-preview', tags=['faq-maintenance'])
    def preview_faq_review(faq_id: int, request: ReviewFAQ) -> dict:
        return import_call(faq_manager.preview, faq_id, request.expected_version)

    @application.post('/api/faq-management/previews/{preview_id}/confirm', tags=['faq-maintenance'])
    def confirm_faq_review(preview_id: str) -> dict:
        return import_call(faq_manager.confirm, preview_id)

    @application.delete('/api/faq-management/previews/{preview_id}', tags=['faq-maintenance'])
    def cancel_faq_review(preview_id: str) -> dict:
        return import_call(faq_manager.cancel, preview_id)

    @application.get('/api/document-states/{document_id}', tags=['documents'])
    def status_info(document_id: int) -> StatusInfo:
        return StatusInfo.model_validate(import_call(statuses.info, document_id))

    @application.post('/api/document-states/{document_id}/preview', tags=['documents'])
    def status_preview(document_id: int, request: StatusInput) -> StatusPreview:
        return StatusPreview.model_validate(import_call(statuses.preview, document_id, request.enabled))

    @application.post('/api/document-states/previews/{preview_id}/confirm', tags=['documents'])
    def status_confirm(preview_id: str) -> StatusResult:
        return StatusResult.model_validate(import_call(statuses.confirm, preview_id))

    @application.delete('/api/document-states/previews/{preview_id}', tags=['documents'])
    def status_cancel(preview_id: str) -> dict:
        return import_call(statuses.cancel, preview_id)

    @application.post('/api/document-states/{document_id}/reindex', tags=['documents'])
    def status_reindex(document_id: int) -> StatusResult:
        return StatusResult.model_validate(import_call(statuses.reindex, document_id))

    @application.get('/api/document-updates/documents/{document_id}', tags=['documents'])
    def update_info(document_id: int) -> UpdateInfo:
        return UpdateInfo.model_validate(import_call(updates.info, document_id))

    @application.post('/api/document-updates/documents/{document_id}/check', tags=['documents'])
    def check_update(document_id: int) -> UpdateCheck:
        return UpdateCheck.model_validate(import_call(updates.check, document_id))

    @application.post('/api/document-updates/previews/{preview_id}/confirm', tags=['documents'])
    def confirm_update(preview_id: str) -> UpdateResult:
        return UpdateResult.model_validate(import_call(updates.confirm, preview_id))

    @application.delete('/api/document-updates/previews/{preview_id}', tags=['documents'])
    def cancel_update(preview_id: str) -> dict[str, str]:
        return import_call(updates.cancel, preview_id)

    @application.post('/api/document-updates/documents/{document_id}/retry-index', tags=['documents'])
    def retry_update_index(document_id: int) -> UpdateResult:
        return UpdateResult.model_validate(import_call(updates.reindex, document_id))

    async def upload_bytes(request: Request, filename: str) -> bytes:
        if (any(key not in {'filename','title'} or len(request.query_params.getlist(key))!=1 for key in request.query_params)
                or request.headers.get('content-type','application/octet-stream').split(';')[0].strip().lower()
                not in {'application/octet-stream','text/plain','text/markdown','application/pdf'}):
            raise HTTPException(400,detail={'code':'invalid_upload','message':'仅接受单个文字文件及文件名／标题，不接受磁盘路径或其他参数。'})
        length = request.headers.get('content-length')
        maximum = MAX_PDF_BYTES if filename.lower().endswith('.pdf') else MAX_FILE_BYTES
        if length and (not length.isdigit() or int(length)>maximum):
            raise HTTPException(413,detail={'code':'too_large','message':'PDF最大5 MiB，文本文件最大1 MiB。'})
        raw = bytearray()
        try:
            async with asyncio.timeout(15):
                async for chunk in request.stream():
                    if len(raw)+len(chunk)>maximum:
                        raise HTTPException(413,detail={'code':'too_large','message':'PDF最大5 MiB，文本文件最大1 MiB。'})
                    raw.extend(chunk)
        except TimeoutError:
            raise HTTPException(408,detail={'code':'upload_timeout','message':'读取上传文件超时，请重新上传。'}) from None
        return bytes(raw)

    @application.post('/api/file-imports/preview', tags=['documents'])
    async def preview_file(request: Request, filename: Annotated[str, Query(max_length=180)],
                           title: Annotated[str, Query(max_length=200)] = '') -> FilePreviewResult:
        raw = await upload_bytes(request, filename)
        data = await run_in_threadpool(import_call,files.preview,filename,raw,title)
        return FilePreviewResult.model_validate(data)

    @application.get('/api/file-updates/documents/{document_id}', tags=['documents'])
    def file_update_info(document_id: int) -> FileUpdateInfo:
        return FileUpdateInfo.model_validate(import_call(replacements.info, document_id))

    @application.post('/api/file-updates/documents/{document_id}/preview', tags=['documents'])
    async def preview_file_update(document_id: int, request: Request,
                                  filename: Annotated[str, Query(max_length=180)],
                                  title: Annotated[str, Query(max_length=200)] = '') -> FileUpdateCheck:
        raw = await upload_bytes(request, filename)
        data = await run_in_threadpool(import_call,replacements.preview,document_id,filename,raw,title)
        return FileUpdateCheck.model_validate(data)

    @application.post('/api/file-updates/previews/{preview_id}/confirm', tags=['documents'])
    def confirm_file_update(preview_id: str) -> UpdateResult:
        return UpdateResult.model_validate(import_call(replacements.confirm, preview_id))

    @application.delete('/api/file-updates/previews/{preview_id}', tags=['documents'])
    def cancel_file_update(preview_id: str) -> dict[str,str]:
        return import_call(replacements.cancel, preview_id)

    @application.post('/api/file-updates/documents/{document_id}/retry-index', tags=['documents'])
    def retry_file_update_index(document_id: int) -> UpdateResult:
        return UpdateResult.model_validate(import_call(replacements.reindex, document_id))

    @application.post('/api/file-imports/previews/{preview_id}/confirm', tags=['documents'])
    def confirm_file(preview_id: str) -> ImportResult:
        return ImportResult.model_validate(import_call(files.confirm,preview_id))

    @application.delete('/api/file-imports/previews/{preview_id}', tags=['documents'])
    def cancel_file(preview_id: str) -> dict[str,str]:
        return files.cancel(preview_id)

    @application.post('/api/file-imports/documents/{document_id}/retry-index', tags=['documents'])
    def retry_file_index(document_id: int) -> ImportResult:
        return ImportResult.model_validate(import_call(files.reindex,document_id))

    @application.get('/api/documents/{document_id}/original', tags=['documents'])
    def original_file(document_id: int, request: Request) -> Response:
        if request.query_params:
            raise HTTPException(400,detail='下载仅使用资料ID，不接受磁盘路径或其他参数。')
        row = get_document(db_path,document_id)
        if row is None or row['source_kind']!='file':
            raise HTTPException(404,detail='上传原件不存在。')
        try:
            if not row['enabled']:raise ValueError('disabled')
            raw = read_original(row,db_path)
        except ValueError:
            raise HTTPException(409,detail='原件已失效或不可读取，请核对原件及资料后重建索引。') from None
        return Response(raw,media_type='application/octet-stream',headers={
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote(row['file_name'],safe=''),
            'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})

    @application.post('/api/document-imports/preview', tags=['documents'])
    def preview_document(request: ImportURLInput) -> ImportPreview:
        return ImportPreview.model_validate(import_call(importer.preview, request.url))

    @application.post('/api/document-imports/previews/{preview_id}/confirm', tags=['documents'])
    def confirm_document(preview_id: str) -> ImportResult:
        return ImportResult.model_validate(import_call(importer.confirm, preview_id))

    @application.delete('/api/document-imports/previews/{preview_id}', tags=['documents'])
    def cancel_document(preview_id: str) -> dict[str, str]:
        return importer.cancel(preview_id)

    @application.post('/api/document-imports/documents/{document_id}/retry-index', tags=['documents'])
    def retry_import_index(document_id: int) -> ImportResult:
        return ImportResult.model_validate(import_call(importer.reindex, document_id))

    @application.get("/api/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get('/api/documents/{document_id}/pages/{page_number}', tags=['documents'])
    def pdf_page(document_id: int, page_number: int, request: Request) -> Response:
        if request.query_params:
            raise HTTPException(400,detail='页面查看仅接受资料ID和物理页码，不接受磁盘路径。')
        row=get_document(db_path,document_id)
        if not row or row['source_kind']!='file' or not (row['file_name'] or '').lower().endswith('.pdf'):
            raise HTTPException(404,detail='PDF资料不存在。')
        try:
            if not row['enabled']:raise ValueError('disabled')
            raw=read_original(row,db_path)
            pages=document_pages(row)
        except ValueError:
            raise HTTPException(409,detail='PDF原件、正文或页码已失效，请核对后重建索引。') from None
        if not 1<=page_number<=len(pages):raise HTTPException(404,detail='物理页码不存在。')
        # Serve this physical page alone; native viewers cannot silently fall back to page 1.
        from pypdf import PdfReader, PdfWriter
        try:
            reader=PdfReader(BytesIO(raw),strict=True); writer=PdfWriter()
            writer.add_page(reader.pages[page_number-1]); writer.add_metadata({'/Title':f'{row["file_name"]} · 原件第{page_number}页'})
            stream=BytesIO();writer.write(stream)
        except Exception:
            raise HTTPException(409,detail='对应页无法打开，请核对原件或下载全文。') from None
        return Response(stream.getvalue(),media_type='application/pdf',headers={
            'Content-Disposition':"inline; filename*=UTF-8''"+quote(f'{Path(row["file_name"]).stem}-第{page_number}页.pdf',safe=''),
            'X-PDF-Physical-Page':str(page_number),'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})

    @application.get("/api/documents", tags=["documents"])
    def documents() -> list[DocumentSummary]:
        return [DocumentSummary.model_validate(row | source_metadata(row) | domain_metadata()) for row in list_documents(db_path)]

    @application.get("/api/documents/{document_id}", tags=["documents"])
    def document(document_id: int) -> DocumentDetail:
        row = get_document(db_path, document_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        try:pages=document_pages(row)
        except ValueError:raise HTTPException(409,detail='PDF页码或正文已失效。') from None
        return DocumentDetail.model_validate(row | source_metadata(row) | domain_metadata() | {'file_path':None,'pages':pages})

    @application.get('/api/faqs', tags=['faqs'])
    def faqs() -> list[FAQDetail]:
        return [FAQDetail.model_validate(row) for row in list_faqs(db_path)]

    @application.get('/api/faqs/{faq_id}', tags=['faqs'], responses={404: {'description': 'Not found'}, 409: {'description': 'Requires review or invalid source'}})
    def faq(faq_id: int) -> FAQDetail:
        try:
            result = get_faq(db_path, faq_id)
        except FAQUnavailable as error:
            raise HTTPException(status_code=409, detail={'code': 'faq_unavailable', 'message': str(error)}) from error
        if result is None:
            raise HTTPException(status_code=404, detail='FAQ not found')
        return FAQDetail.model_validate(result)

    @application.post('/api/search', tags=['search'], responses={503:{'description':'Index unavailable; rebuild required'}})
    def search_documents(request: SearchInput) -> SearchResult:
        try:
            return SearchResult.model_validate(search(request.query,db_path,request.limit))
        except IndexUnavailable as error:
            raise HTTPException(status_code=503,detail={'code':'index_unavailable','message':str(error)}) from error

    @application.post('/api/ask', tags=['qa'], responses={503:{'description':'Index unavailable; model not called'}})
    def answer_question(request: AskInput) -> AskResult:
        from data_domains import require_egress
        require_egress('model',db_path)
        try:
            return AskResult.model_validate(ask(request.query,db_path,model_client))
        except IndexUnavailable as error:
            raise HTTPException(status_code=503,detail={'code':'index_unavailable','message':str(error)}) from error

    @application.post('/api/agent/ask', tags=['qa'])
    def agent_answer(request: AgentAskInput) -> dict:
        from rag_agent import ask as agent_ask
        if handler := getattr(application.state, 'agent_run_request', None):
            return handler(request)
        if bool(request.request_id)!=bool(request.thread_id):
            raise HTTPException(status_code=422,detail={'code':'rag_request_unknown','message':'请求与会话标识须同时提供。'})
        return agent_ask(request.query,db_path,[item.model_dump() for item in request.history],
            thread_id=request.thread_id,request_id=request.request_id,explicit_retry=request.explicit_retry)

    @application.post('/api/agent/requests', tags=['qa'])
    def prepare_agent_request(request: AgentAskInput) -> dict:
        if handler := getattr(application.state, 'agent_prepare_request', None):
            return handler(request)
        from rag_state import Store,assert_ready
        from postgres_store import is_postgres
        from llm_client import ModelError
        if not is_postgres(db_path):
            raise HTTPException(status_code=409,detail={'code':'rag_state_unavailable','message':'持久请求需要PostgreSQL。'})
        assert_ready(db_path)
        try: return Store(db_path).create(request.query,thread_id=request.thread_id)
        except ModelError as error:
            raise HTTPException(status_code=409,detail={'code':error.code,'message':'无法创建持久请求，请检查会话状态。'}) from None

    @application.put('/api/agent/documents/{document_id}/consent', tags=['qa'])
    def agent_document_consent(document_id: int, request: AgentDocumentConsent) -> dict:
        from rag_consent import set_consent
        from retrieval import prepare_embeddings
        from embedding_client import EmbeddingClient
        try:
            consent=import_call(set_consent,db_path,document_id,request.expected_fingerprint,request.allow_external_ai)
        except ValueError as error:
            raise HTTPException(status_code=409,detail={'code':'consent_stale','message':str(error)}) from None
        if request.allow_external_ai:
            result=import_call(prepare_embeddings,db_path,EmbeddingClient())
            consent['semantic_index']=result
        else:
            consent['semantic_index']={'status':'revoked'}
        return consent

    if frontend_dist is not None:
        # Hash routing needs only index.html at /. Never turn missing APIs or
        # missing JS/CSS into a successful HTML response.
        application.frontend('/', directory=frontend_dist.resolve(), fallback=None)

    return application


app = create_app()
