"""Same-origin attachment API. Callers supply IDs, never server paths or fetch URLs."""
from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import quote

from typing import Literal
from fastapi import APIRouter,HTTPException,Request,Header,Query
from fastapi.responses import Response
from pydantic import BaseModel,ConfigDict,Field

from persistence import asset_store as store
from documents.asset_service import ERRORS
from documents.asset_policy import MAX_ORIGINAL_BYTES
from integrations.portal_client import PortalError


class Approval(BaseModel):
    model_config=ConfigDict(extra='forbid')
    destination_id: str=Field(pattern=r'^[a-f0-9]{64}$')


class MediaUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    bound_segment_indices: list[int] | None = Field(default=None,max_length=50)
    manual_description: str | None = Field(default=None,max_length=1000)
    review_status: Literal['pending','approved'] | None = None


def install_read_guard(app,assets):
    """Generic file URLs cannot bypass the parent/version guard or edit derived text."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    pattern=re.compile(r'^/api/(?:documents|document-states|(?:file-updates|document-updates|file-imports|document-imports)/documents)/(\d+)(?:/|$)')
    class Guard:
        def __init__(self,app):self.app=app
        async def __call__(self,scope,receive,send):
            match=pattern.match(scope.get('path','')) if scope['type']=='http' else None
            if match:
                try:
                    child=await run_in_threadpool(store.child_version,assets.target,int(match[1]))
                    if child:
                        if scope['method'] not in {'GET','HEAD'}:raise ValueError('asset_derived_readonly')
                        await run_in_threadpool(store.validate_child,assets.target,int(match[1]))
                except ValueError as error:
                    code=str(error)
                    if not re.fullmatch(r'asset_[a-z_]+',code):code='asset_source_unavailable'
                    message='请在所属通知中上传附件新版本。' if code=='asset_derived_readonly' else '附件或所属通知已变化，请重新读取当前版本。'
                    return await JSONResponse({'detail':{'code':code,'message':message}},status_code=409)(scope,receive,send)
            await self.app(scope,receive,send)
    app.add_middleware(Guard)


def make_router(assets):
    router=APIRouter(prefix='/api/p33',tags=['personal-assets'])

    def problem(error):
        code=error.code if isinstance(error,PortalError) else str(error)
        if not re.fullmatch(r'[a-z_]{3,90}',code):code='asset_operation_failed'
        status=404 if code in {'asset_not_found','asset_job_not_found','asset_block_not_found','asset_preview_unavailable','asset_deleted'} else 409
        if code in {'asset_parent_unavailable','asset_parent_not_portal'}:status=404
        if code in {'media_sha256_invalid','media_review_status_invalid'}:status=422
        if code=='asset_size_limit':status=413
        if code in {'asset_runtime_missing','asset_schema_missing'}:status=503
        message=ERRORS.get(code,{
            'unverified_destination_blocked':'附件来源尚未核验，请先检查来源并明确允许。',
            'destination_unverified':'附件来源尚未核验，请先检查来源并明确允许。',
            'asset_length_unknown':'来源未提供可靠文件长度，原件未下载，可本地上传。',
            'asset_index_failed':'原件与解析正文已保存，检索暂不可用，请重试处理。',
            'asset_filename_invalid':'文件名无效，请使用不含路径的普通文件名。',
        }.get(code,'附件处理未完成，请刷新状态并核对原件或来源。'))
        return HTTPException(status,detail={'code':code,'message':message})

    def frozen_parent(parent_id,fingerprint):
        current=store.parent(assets.target,parent_id)
        if not fingerprint or fingerprint!=current['content_fingerprint']:
            raise ValueError('asset_parent_changed')
        return current

    def frozen_parent_for_asset(asset_id,fingerprint):
        asset=store.get(assets.target,asset_id)
        if not asset:raise ValueError('asset_not_found')
        return frozen_parent(asset['parent_document_id'],fingerprint)

    @router.get('/documents/{document_id}/assets')
    def listing(document_id:int):
        try:return assets.listing(document_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/documents/{document_id}/assets/discover')
    def discover(document_id:int,x_parent_fingerprint:str|None=Header(default=None)):
        try:
            frozen_parent(document_id,x_parent_fingerprint)
            return assets.discover(document_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/documents/{document_id}/assets/import',status_code=202)
    async def upload(document_id:int,request:Request,filename:str=Query(max_length=180),
                     asset_id:str|None=Query(default=None),x_parent_fingerprint:str|None=Header(default=None),
                     idempotency_key:str|None=Header(default=None)):
        try:
            frozen_parent(document_id,x_parent_fingerprint)
            if idempotency_key and not re.fullmatch(r'[a-f0-9]{32}',idempotency_key):raise ValueError('asset_request_id_invalid')
            raw=bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw)>MAX_ORIGINAL_BYTES:raise ValueError('asset_size_limit')
            parent=frozen_parent(document_id,x_parent_fingerprint)
            return assets.import_bytes(document_id,filename,bytes(raw),asset_id=asset_id,request_key=idempotency_key,expected_parent=parent['content_fingerprint'])
        except (ValueError,PortalError) as error:raise problem(error)

    @router.get('/asset-jobs/{job_id}')
    def job(job_id:str):
        try:return assets.job(job_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/retry',status_code=202)
    def retry(asset_id:str):
        try:return assets.retry(asset_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/verify')
    def verify(asset_id:str):
        try:return assets.verify(asset_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/approve')
    def approve(asset_id:str,payload:Approval):
        try:
            asset=store.get(assets.target,asset_id)
            if not asset:raise ValueError('asset_not_found')
            store.parent(assets.target,asset['parent_document_id'])
            # A stale displayed approval must not permit a changed DNS destination.
            fresh=assets.verify(asset_id)
            if (fresh.get('destination') or {}).get('destination_id')!=payload.destination_id:
                raise ValueError('asset_destination_changed')
            result=assets.client.call('approve-destination',{'destination_id':payload.destination_id},timeout=20)
            if not result.get('approved'):raise ValueError('asset_destination_changed')
            return assets.verify(asset_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/fetch',status_code=202)
    def fetch(asset_id:str):
        try:return assets.fetch(asset_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/versions')
    def versions(asset_id:str):
        try:
            asset=store.get(assets.target,asset_id)
            if not asset:raise ValueError('asset_not_found')
            store.parent(assets.target,asset['parent_document_id'])
            rows=store.versions(assets.target,asset_id)
            return {'asset_id':asset_id,'current_version':asset['current_version'],
                    'versions':[{key:row.get(key) for key in ['id','original_name','original_sha256','original_size','status','created_at']} for row in rows]}
        except (ValueError,PortalError) as error:raise problem(error)

    def original_response(asset,version):
        raw=store.read_raw(assets.target,asset,version)
        return Response(raw,media_type='application/octet-stream',headers={
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote(version['original_name']),
            'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'ETag':'"'+version['original_sha256']+'"'})

    def frozen_version(asset_id,version_id):
        asset,version,p=store.current(assets.target,asset_id)
        if version_id is not None and version['id']!=version_id:raise ValueError('asset_version_changed')
        return asset,version,p

    @router.get('/assets/{asset_id}/original')
    def original(asset_id:str,version_id:str|None=Query(default=None)):
        try:
            asset,version,p=frozen_version(asset_id,version_id)
            return original_response(asset,version)
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/versions/{version_id}/original')
    def historic_original(asset_id:str,version_id:str):
        try:
            asset=store.get(assets.target,asset_id)
            if not asset:raise ValueError('asset_not_found')
            store.parent(assets.target,asset['parent_document_id'])
            version=next((v for v in store.versions(assets.target,asset_id) if v['id']==version_id),None)
            if not version:raise ValueError('asset_not_found')
            return original_response(asset,version)
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/blocks')
    def blocks(asset_id:str,version_id:str|None=Query(default=None)):
        try:
            frozen_version(asset_id,version_id)
            return assets.blocks(asset_id,version_id)
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/blocks/{block_id}')
    def block(asset_id:str,block_id:str,version_id:str|None=Query(default=None)):
        try:
            frozen_version(asset_id,version_id)
            value=assets.blocks(asset_id,version_id)
            chosen=next((b for b in value['blocks'] if b['id']==block_id),None)
            if chosen is None:raise ValueError('asset_block_not_found')
            return {key:val for key,val in value.items() if key!='blocks'}|{'block':chosen}
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/preview/{block_id}')
    def preview(asset_id:str,block_id:str,version_id:str|None=Query(default=None)):
        try:
            frozen_version(asset_id,version_id)
            return Response(assets.preview(asset_id,block_id,version_id),media_type='image/png',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/pages/{page_number}')
    def pdf_page(asset_id:str,page_number:int,version_id:str|None=Query(default=None)):
        try:
            from pypdf import PdfReader,PdfWriter
            from io import BytesIO
            asset,version,p=frozen_version(asset_id,version_id)
            if not version['original_name'].lower().endswith('.pdf'):raise ValueError('asset_preview_unavailable')
            raw=store.read_raw(assets.target,asset,version)
            parsed=store.manifest(version)
            if not 1<=page_number<=50 or not any(b.get('page')==page_number for b in parsed['blocks']):raise ValueError('asset_preview_unavailable')
            reader=PdfReader(BytesIO(raw),strict=True)
            if reader.is_encrypted or page_number>len(reader.pages):raise ValueError('asset_preview_unavailable')
            writer=PdfWriter();writer.add_page(reader.pages[page_number-1]);output=BytesIO();writer.write(output)
            return Response(output.getvalue(),media_type='application/pdf',headers={'Cache-Control':'no-store',
                'Content-Disposition':'inline; filename="asset-page.pdf"','X-PDF-Physical-Page':str(page_number),'X-Content-Type-Options':'nosniff'})
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/assets/{asset_id}/media')
    def media_preview(asset_id:str,version_id:str|None=Query(default=None)):
        try:
            raw,mime,thumb_sha=assets.media_preview(asset_id,version_id)
            return Response(raw,media_type=mime,headers={
                'Cache-Control':'no-store',
                'X-Content-Type-Options':'nosniff',
                'ETag':f'"{thumb_sha}"',
            })
        except (ValueError,PortalError,OSError) as error:raise problem(error)

    @router.get('/documents/{document_id}/media')
    def document_media(document_id:int):
        try:return assets.document_media(document_id)
        except (ValueError,PortalError) as error:raise problem(error)

    @router.patch('/assets/{asset_id}/media')
    def update_media(asset_id:str,payload:MediaUpdate,x_parent_fingerprint:str|None=Header(default=None)):
        try:
            parent=frozen_parent_for_asset(asset_id,x_parent_fingerprint)
            return assets.update_media(
                asset_id,
                expected_parent=parent['content_fingerprint'],
                bound_segment_indices=payload.bound_segment_indices,
                manual_description=payload.manual_description,
                review_status=payload.review_status,
            )
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/documents/{document_id}/media/mark-reviewed')
    def mark_media_reviewed(document_id:int,x_parent_fingerprint:str|None=Header(default=None)):
        try:
            parent=frozen_parent(document_id,x_parent_fingerprint)
            return assets.mark_media_reviewed(document_id,expected_parent=parent['content_fingerprint'])
        except (ValueError,PortalError) as error:raise problem(error)

    @router.delete('/assets/{asset_id}/media')
    def delete_media(asset_id:str,blacklist_duplicate:bool=Query(default=False),
                     reason:str=Query(default='duplicate_junk',max_length=64),
                     x_parent_fingerprint:str|None=Header(default=None)):
        try:
            parent=frozen_parent_for_asset(asset_id,x_parent_fingerprint)
            return assets.delete_media(
                asset_id,
                expected_parent=parent['content_fingerprint'],
                blacklist_duplicate=blacklist_duplicate,
                reason=reason,
            )
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/media/fetch')
    def fetch_media(asset_id:str,x_parent_fingerprint:str|None=Header(default=None)):
        try:
            parent=frozen_parent_for_asset(asset_id,x_parent_fingerprint)
            return assets.fetch_media(asset_id,expected_parent=parent['content_fingerprint'])
        except (ValueError,PortalError) as error:raise problem(error)

    @router.post('/assets/{asset_id}/ocr',status_code=202)
    def trigger_ocr(asset_id:str,x_parent_fingerprint:str|None=Header(default=None)):
        try:
            parent=frozen_parent_for_asset(asset_id,x_parent_fingerprint)
            return assets.trigger_ocr(asset_id,expected_parent=parent['content_fingerprint'])
        except (ValueError,PortalError) as error:raise problem(error)

    @router.get('/media-blacklist')
    def media_blacklist():
        try:return {'items':assets.list_media_blacklist()}
        except (ValueError,PortalError) as error:raise problem(error)

    @router.delete('/media-blacklist/{sha256}')
    def delete_media_blacklist(sha256:str):
        try:return assets.remove_media_blacklist(sha256)
        except (ValueError,PortalError) as error:raise problem(error)

    return router
