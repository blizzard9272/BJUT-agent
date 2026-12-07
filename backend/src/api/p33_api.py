"""Local same-origin P3.3 portal and sync API; responses contain metadata only."""
from __future__ import annotations

from contextlib import closing
from datetime import date
import hmac
import os
import signal
import threading
from typing import Annotated, Literal
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from persistence import portal_store as store
from integrations.portal_client import PortalError
from security.portal_security import validate_portal_url
from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category

CATEGORIES = list(PORTAL_CATEGORIES)


def sync_failure_message(code):
    return {
        'round_time_limit': '本轮已超时，请返回通知更新，点击“重新更新”。',
        'round_request_limit': '本轮已达到请求上限，请返回通知更新，点击“重新更新”。',
        'round_segment_limit': '本轮已达到分段上限，请返回通知更新，点击“重新更新”。',
        'sync_already_running': '已有更新任务运行中。',
        'sync_resume_required': '已有未完成任务，请点击“继续更新”。',
        'initial_sync_required': '请先建立首次同步。',
        'sync_checkpoint_unavailable': '原进度已不可用，请刷新通知更新页。',
        'sync_checkpoint_changed': '任务进度已变化，请刷新后再操作。',
        'sync_run_not_resumable': '任务状态已变化，请刷新后再操作。',
    }.get(code, '当前更新无法继续，请刷新后重试。')


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    date_from: date | None = None
    date_to: date | None = None
    mode: Literal['manual', 'query'] = 'manual'


class SingleNoticeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    category: str = '校发通知'
    index: int = Field(default=0, ge=0, le=999, strict=True)

    @field_validator('category')
    @classmethod
    def canonical_category(cls, value):
        category = canonical_portal_category(value)
        if not category:
            raise ValueError('category_invalid')
        return category


class NoticeBatchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    category: str = '校发通知'
    limit: int = Field(default=5, ge=2, le=20, strict=True)

    @field_validator('category')
    @classmethod
    def canonical_category(cls, value):
        category = canonical_portal_category(value)
        if category not in PORTAL_CATEGORIES:
            raise ValueError('category_invalid')
        return category


class SettingsRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool
    interval_minutes: int = Field(ge=1, le=10080)
    categories: list[str]
    page_limit: int = Field(ge=1, le=200)
    item_limit: int = Field(ge=1, le=1000)
    request_limit: int = Field(ge=1, le=10000)
    delay_ms: int = Field(ge=250, le=10000)

    @field_validator('categories')
    @classmethod
    def canonical_categories(cls, values):
        normalized = list(dict.fromkeys(canonical_portal_category(item) for item in values))
        if not normalized or any(item not in PORTAL_CATEGORIES for item in normalized):
            raise ValueError('sync_categories_invalid')
        return normalized


class DestinationApprovalRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    destination_id: str = Field(pattern=r'^[a-f0-9]{64}$')


class BackfillRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    date_from: date
    date_to: date


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=0,strict=True)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    verify_unconfirmed: bool = Field(default=False,strict=True)


def load_material_rows(target) -> list[dict]:
    """Read metadata for the complete personal library; never select bodies."""
    from security.data_domains import policy
    from documents.file_documents import source_metadata

    with closing(store.connect(target)) as connection:
        rows = connection.execute('''SELECT d.id,d.title,d.source_kind,d.url,d.published_at,d.collected_at,
                d.content_fingerprint,d.enabled,d.file_name,d.file_size,
                n.category AS portal_category_raw,n.source_key AS portal_source_key
            FROM documents d
            LEFT JOIN p33_notices n ON n.document_id=d.id AND d.source_kind='web'
            ORDER BY d.published_at DESC NULLS LAST,d.collected_at DESC NULLS LAST,d.id DESC''').fetchall()
    scope = policy(target) or {}
    from persistence.asset_store import available as assets_available, media_review_summary_by_document
    media_summary = {}
    if assets_available(target):
        with closing(store.connect(target)) as connection:
            derived_ids = {row['child_document_id'] for row in connection.execute('SELECT child_document_id FROM p33_asset_versions WHERE child_document_id IS NOT NULL').fetchall()}
        rows = [row for row in rows if row['id'] not in derived_ids]
        media_summary = media_review_summary_by_document(target)
    result = []
    for raw in rows:
        row = dict(raw)
        portal_relation = row.pop('portal_source_key') is not None and row['source_kind'] == 'web'
        row.update(source_metadata(row))
        summary = media_summary.get(row['id'], {})
        row.update({
            'space_id': scope.get('space_id'),
            'data_domain': scope.get('data_domain', 'internal_personal'),
            '_portal_relation_exists': portal_relation,
            'media_total': int(summary.get('media_total', 0)),
            'media_pending_count': int(summary.get('media_pending_count', 0)),
            'media_suspected_text_count': int(summary.get('media_suspected_text_count', 0)),
        })
        row['enabled'] = bool(row['enabled'])
        result.append(row)
    return result


def make_router(service, target):
    router = APIRouter(prefix='/api/p33', tags=['personal-portal'])

    def classify_material_row(row: dict) -> dict:
        value = dict(row)
        relation = value.pop('_portal_relation_exists', value.pop('is_portal_document', False))
        is_portal = value['source_kind'] == 'web' and bool(relation)
        raw_category = value.get('portal_category_raw') if is_portal else None
        value.update({
            'portal_category_raw': raw_category,
            'portal_category': canonical_portal_category(raw_category) if is_portal else None,
            'is_portal_document': is_portal,
            'media_total': int(value.get('media_total') or 0),
            'media_pending_count': int(value.get('media_pending_count') or 0),
            'media_suspected_text_count': int(value.get('media_suspected_text_count') or 0),
        })
        return value

    @router.get('/materials')
    def materials(
        q: Annotated[str | None, Query(max_length=200)] = None,
        source_kind: Annotated[Literal['web', 'file'] | None, Query()] = None,
        enabled: Annotated[bool | None, Query()] = None,
        portal_category: Annotated[str, Query(max_length=40)] = 'all',
        published_from: Annotated[date | None, Query()] = None,
        published_to: Annotated[date | None, Query()] = None,
        media_review: Annotated[Literal['all', 'pending', 'suspected_text', 'has_media'], Query()] = 'all',
    ) -> dict:
        valid_categories = {'all', 'non_portal', *PORTAL_CATEGORIES}
        if portal_category not in valid_categories:
            raise HTTPException(status_code=422, detail={'code': 'portal_category_invalid',
                                                          'message': '门户栏目筛选值无效。'})
        if published_from and published_to and published_from > published_to:
            raise HTTPException(status_code=422, detail={'code': 'published_date_range_invalid',
                                                          'message': '开始日期不能晚于结束日期。'})

        rows = [classify_material_row(row) for row in load_material_rows(target)]
        needle = (q or '').strip().casefold()
        base = [row for row in rows
                if (not needle or needle in row['title'].casefold())
                and (source_kind is None or row['source_kind'] == source_kind)
                and (enabled is None or row['enabled'] is enabled)]
        if published_from or published_to:
            # documents.published_at stores calendar dates as ISO text.
            lower = published_from.isoformat() if published_from else None
            upper = published_to.isoformat() if published_to else None
            base = [row for row in base if row['published_at']
                    and (lower is None or row['published_at'] >= lower)
                    and (upper is None or row['published_at'] <= upper)]
        category_counts = {category: 0 for category in PORTAL_CATEGORIES}
        for row in base:
            if row['portal_category'] in category_counts:
                category_counts[row['portal_category']] += 1
        non_portal_count = sum(not row['is_portal_document'] for row in base)
        options = [
            {'value': 'all', 'label': '全部', 'count': len(base)},
            {'value': 'non_portal', 'label': '非门户资料', 'count': non_portal_count},
            *[{'value': category, 'label': category, 'count': category_counts[category]}
              for category in PORTAL_CATEGORIES],
        ]
        if portal_category == 'non_portal':
            selected = [row for row in base if not row['is_portal_document']]
        elif portal_category == 'all':
            selected = base
        else:
            selected = [row for row in base if row['portal_category'] == portal_category]
        media_review_counts = {
            'all': len(selected),
            'pending': sum(1 for row in selected if int(row.get('media_pending_count') or 0) > 0),
            'suspected_text': sum(1 for row in selected if int(row.get('media_suspected_text_count') or 0) > 0),
            'has_media': sum(1 for row in selected if int(row.get('media_total') or 0) > 0),
        }
        if media_review == 'pending':
            selected = [row for row in selected if int(row.get('media_pending_count') or 0) > 0]
        elif media_review == 'suspected_text':
            selected = [row for row in selected if int(row.get('media_suspected_text_count') or 0) > 0]
        elif media_review == 'has_media':
            selected = [row for row in selected if int(row.get('media_total') or 0) > 0]
        return {'items': selected, 'total': len(selected), 'total_documents': len(rows),
                'portal_categories': options, 'media_review_counts': media_review_counts}

    def client_error(error: PortalError):
        code = service.collector_startup_error if error.code == 'collector_unavailable' and service.collector_startup_error else error.code
        status = 409 if code in {'portal_disabled', 'login_required', 'portal_access_not_confirmed', 'destination_unverified',
                                      'destination_dns_changed', 'destination_scope_denied', 'destination_address_unsafe'} else 503
        raise HTTPException(status_code=status, detail={'code': code, 'stage': error.stage, 'message': {
            'portal_disabled': '当前采集配置已关闭门户，请先调整本机采集配置。',
            'login_required': '请在独立校园门户窗口登录后重试。',
            'portal_access_not_confirmed': '门户访问尚未确认，请完成登录后重试。',
            'destination_unverified': '门户目的地址尚未核验，请确认显示的校园地址与 IP 后再允许。',
            'destination_dns_changed': '校园地址解析已变化，请重新核验当前显示的完整 IP 集合。',
            'destination_scope_denied': '该门户地址超出允许范围，已阻止连接。',
            'destination_address_unsafe': '校园地址解析到不可接受的网络地址，已阻止连接。',
            'dns_resolution_failed': '校园域名解析失败，请检查本机网络。',
            'proxy_authentication_failed': '本机代理认证失败，已阻止门户连接。',
            'proxy_connection_failed': '本机代理无法连接目标服务。',
            'proxy_tunnel_failed': '校园门户安全隧道未能建立。',
            'tls_certificate_invalid': '目标站点 TLS 证书验证失败。',
            'destination_connect_failed': '当前校园地址无法连接。',
            'navigation_timeout': '门户页面加载超时。',
            'navigation_failed': '门户页面加载失败。',
            'external_destination_blocked': '门户页面请求了未允许的外部地址，已阻止。',
            'unverified_destination_blocked': '门户跳转包含未核验站点，已阻止读取。',
            'browser_executable_missing': '本机 Edge 不可用，门户窗口未启动。',
            'browser_permission_denied': 'Windows 拒绝启动独立 Edge，请检查本机应用权限。',
            'browser_closed': '独立 Edge 已关闭，请重新打开门户连接。',
            'browser_disconnected': '独立 Edge 尚未连接。',
            'browser_process_closed': '独立 Edge 进程意外退出。',
            'browser_profile_in_use': '专用 Edge 配置正在使用，请关闭另一个 P3.3 窗口后重试。',
            'browser_process_start_failed': '独立 Edge 进程未能启动。',
            'browser_launch_error_unclassified': '独立 Edge 启动失败，详细信息未写入日志。',
            'portal_structure_unrecognized': '门户页面已打开，但栏目结构未识别。',
            'portal_http_rejected': '门户服务拒绝了本次页面请求，请检查登录状态或校园网络。',
            'browser_launch_failed': '独立 Edge 未能启动，请检查浏览器及本地进程状态。',
            'collector_dependency_missing': 'P3.3 本机采集依赖缺失。',
            'collector_not_owned': '本机采集端口被其他进程占用，未接管该进程。',
            'collector_port_unavailable': '本机采集端口不可用，未接管占用进程。',
            'collector_update_stop_failed': '旧 P3.3 采集进程未能安全停止。',
            'collector_start_failed': 'P3.3 采集进程未能启动。',
            'collector_start_timeout': 'P3.3 采集进程启动超时。',
        }.get(code, '门户采集器暂不可用，请检查本机服务状态。')}) from None

    @router.get('/status')
    def status():
        try:
            portal = service.client.call('status', timeout=4)
        except PortalError as error:
            code = service.collector_startup_error if error.code == 'collector_unavailable' and service.collector_startup_error else error.code
            portal = {'connected': False, 'login_required': code == 'login_required',
                      'reason': code, 'browser_open': False, 'pending_destinations': [], 'proxy_metrics': {}}
        with closing(store.connect(target)) as c:
            documents = int(c.execute('SELECT count(*) FROM documents WHERE enabled=1').fetchone()[0])
            notices = int(c.execute('SELECT count(*) FROM p33_notices WHERE active=true').fetchone()[0])
        return {'kind': 'p33_status', 'data_domain': 'internal_personal', 'external_allowed': False,
                'portal': {key: portal.get(key) for key in ('connected', 'login_required', 'reason', 'browser_open',
                          'blocked_destination_count', 'pending_destinations', 'proxy_metrics')},
                'documents': documents, 'portal_notices': notices, 'active_sync': service.active_run(),
                'settings': store.get_settings(target), 'latest_run': store.latest_run(target),
                'categories': store.category_status(target)}

    @router.get('/sync-state')
    def sync_state() -> dict:
        campaign = store.sync_campaign(target)
        return {
            'initial_sync_from': campaign.get('initial_sync_from'),
            'initial_sync_to': campaign.get('initial_sync_to'),
            'initial_sync_complete': bool(campaign.get('initial_sync_complete')),
            'last_incremental_on': campaign.get('last_incremental_on'),
            'active_sync': service.active_run(),
            **service.normal_sync_state(),
            **service.daily_update_state(),
            'historical_job': service.daily_update_state('backfill')['job'],
        }

    def processing_manager():
        if not service.processing:
            raise HTTPException(status_code=503,detail={'code':'processing_upgrade_required','message':'异常管理尚未完成显式升级。'})
        return service.processing

    @router.get('/processing-issues')
    def processing_issues(group: Annotated[Literal['collection','ingestion'] | None,Query()] = None,
                         state: Annotated[Literal['pending','resolved','manual','all'],Query()] = 'pending',
                         q: Annotated[str,Query(max_length=200)] = '',
                         run_id: Annotated[str | None,Query(pattern=r'^[a-f0-9]{32}$')] = None,
                         batch: Annotated[Literal['normal','backfill'] | None,Query()] = None) -> dict:
        return processing_manager().listing(group,state,q,run_id,batch)

    @router.get('/processing-issues/{issue_id}')
    def processing_issue(issue_id: str) -> dict:
        try: return processing_manager().detail(issue_id)
        except ValueError:
            raise HTTPException(status_code=404,detail={'code':'processing_issue_unavailable','message':'异常记录不存在。'}) from None

    @router.post('/processing-issues/{issue_id}/recover')
    def recover_processing_issue(issue_id: str,request: RecoveryRequest) -> dict:
        try:
            return processing_manager().start_recovery(issue_id,request.expected_revision,request.request_id,request.verify_unconfirmed)
        except ValueError as error:
            code=str(error)
            messages={'sync_already_running':'已有采集或恢复任务正在执行，请等待结束。',
                'processing_issue_changed':'异常状态已变化，请刷新后重新确认。',
                'processing_source_changed':'资料版本已变化，本次旧恢复操作已拒绝。',
                'processing_recovery_not_allowed':'该异常需先人工核验，不能自动重试。',
                'recovery_request_conflict':'恢复请求身份冲突。'}
            messages['processing_verification_required']='该拦截尚未核实，须明确确认一次定向核验；不会增加目的地许可。'
            raise HTTPException(status_code=409,detail={'code':code,'message':messages.get(code,'当前异常不能执行该恢复操作，请刷新后核对。')}) from None

    @router.get('/processing-recoveries/{request_id}')
    def processing_recovery(request_id: str) -> dict:
        value=processing_manager().repo.request(request_id)
        if not value:
            raise HTTPException(status_code=404,detail={'code':'recovery_unavailable','message':'恢复回执不存在。'})
        return value

    @router.post('/sync/backfill')
    def backfill(request: BackfillRequest) -> dict:
        try:return service.start_backfill(request.date_from,request.date_to)
        except (ValueError,RuntimeError) as error:
            raise HTTPException(status_code=409,detail={'code':str(error),
                'message':'请核对历史日期范围（不含今天，最多31天），或恢复已有未完成任务。'}) from None

    @router.post('/sync-gaps/{gap_id}/retry')
    def retry_sync_gap(gap_id: str) -> dict:
        if service.active_run():
            raise HTTPException(status_code=409,detail={'code':'sync_already_running','message':'请等待当前同步结束。'})
        try:
            return service.sync_journal.request_retry(gap_id)
        except ValueError as error:
            raise HTTPException(status_code=409,detail={'code':str(error),'message':'该缺口不可自动重试；目的地许可保持不变。'}) from None

    @router.post('/control/shutdown')
    def shutdown_control(token: str | None = Header(default=None, alias='X-P33-Control-Token')):
        expected = service.runtime.token_file.read_text('ascii').strip()
        if not token or not hmac.compare_digest(token, expected):
            raise HTTPException(status_code=403, detail={'code': 'control_denied', 'message': '本机服务控制请求无效。'})
        try:
            service.shutdown()
        except Exception:
            raise HTTPException(status_code=503, detail={'code': 'owned_child_shutdown_failed',
                                                         'message': 'P3.3 自有采集进程未能确认停止，API 保持运行。'}) from None
        pid = os.getpid()
        threading.Timer(0.25, lambda: os.kill(pid, signal.SIGTERM)).start()
        return {'stopping': True}

    @router.post('/portal/connect')
    def connect_portal():
        try:
            return service.client.call('connect', timeout=35)
        except PortalError as error:
            client_error(error)

    @router.post('/portal/verify')
    def verify_portal():
        try:
            return service.client.call('verify', timeout=35)
        except PortalError as error:
            client_error(error)

    @router.post('/portal/discover')
    def discover_portal():
        try:
            result = service.client.call('discover', timeout=30)
            return {'connected': result.get('connected', False), 'categories': result.get('categories', []),
                    'search_form_available': bool(result.get('search_form_available')),
                    'search_used': bool(result.get('search_used')), 'blocked_destinations': bool(result.get('blocked_destinations')),
                    'pending_destinations': result.get('pending_destinations', [])}
        except PortalError as error:
            client_error(error)

    @router.post('/portal/disconnect')
    def disconnect_portal():
        try:
            return service.client.call('disconnect', timeout=5)
        except PortalError as error:
            client_error(error)

    @router.post('/portal/approve-destination')
    def approve_portal_destination(request: DestinationApprovalRequest):
        try:
            result = service.client.call('approve-destination', {'destination_id': request.destination_id}, timeout=8)
            if not result.get('approved'):
                raise HTTPException(status_code=409, detail={'code': result.get('reason') or 'destination_not_pending',
                                                             'message': '该精确地址已过期或未待核验，请重新连接门户后确认。'})
            destination = result['destination']
            return {'approved': True, 'destination': {key: destination[key] for key in
                    ('destination_id', 'host', 'protocol', 'port', 'addresses', 'address_classes')}}
        except PortalError as error:
            client_error(error)

    @router.post('/portal/open/{document_id}')
    def open_portal_source(document_id: int):
        row = store.get_notice(target, document_id)
        if not row:
            raise HTTPException(status_code=404, detail={'code': 'notice_not_found', 'message': '门户通知不存在。'})
        from persistence.storage import get_document
        document = get_document(target, document_id)
        if not document or not document.get('enabled'):
            raise HTTPException(status_code=409, detail={'code': 'source_disabled', 'message': '门户资料已停用，不能打开历史来源。'})
        try:
            url = validate_portal_url(row['normalized_url'], service.home / 'private')
            result = service.client.call('open', {'url': url}, timeout=20)
            if not result.get('opened'):
                raise PortalError(result.get('reason') or 'portal_unavailable')
            return {'opened': True, 'document_id': document_id}
        except PortalError as error:
            client_error(error)
        except ValueError:
            raise HTTPException(status_code=409, detail={'code': 'portal_url_unverified_host', 'message': '门户来源地址未核验。'}) from None

    @router.put('/sync-settings')
    def update_settings(request: SettingsRequest):
        values = request.model_dump()
        if len(set(values['categories'])) != len(values['categories']) or not values['categories'] or any(x not in CATEGORIES for x in values['categories']):
            raise HTTPException(status_code=422, detail={'code': 'sync_categories_invalid', 'message': '请选择有效门户栏目。'})
        return store.save_settings(target, values)

    @router.post('/sync')
    def start_sync(request: SyncRequest):
        if request.date_from and request.date_to and request.date_from > request.date_to:
            raise HTTPException(status_code=422, detail={'code': 'date_range_invalid', 'message': '结束日期须不早于开始日期。'})
        try:
            return service.start_sync(mode=request.mode,
                                      date_from=request.date_from.isoformat() if request.date_from else None,
                                      date_to=request.date_to.isoformat() if request.date_to else None)
        except RuntimeError as error:
            if str(error) == 'sync_already_running':
                raise HTTPException(status_code=409, detail={'code': 'sync_already_running', 'message': '已有同步任务运行中。'}) from None
            raise
        except ValueError:
            raise HTTPException(status_code=422, detail={'code': 'date_range_invalid', 'message': '同步日期范围无效。'}) from None

    @router.post('/sync/initial')
    def start_initial_sync():
        try:
            return service.start_time_sync('initial')
        except RuntimeError as error:
            code = str(error)
            raise HTTPException(status_code=409, detail={'code': code,
                'message': '已有同步任务运行中。' if code == 'sync_already_running' else '首次同步已建立，请恢复未完成任务。'}) from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail={'code': str(error), 'message': '当前同步状态不允许启动首次同步。'}) from None

    @router.post('/sync/incremental')
    def start_incremental_sync():
        try:
            return service.start_time_sync('incremental', automatic=True)
        except RuntimeError as error:
            code = str(error)
            raise HTTPException(status_code=409, detail={'code': code,
                'message': '已有同步任务运行中。' if code == 'sync_already_running' else '请先完成首次同步。'}) from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail={'code': str(error), 'message': sync_failure_message(str(error))}) from None

    @router.post('/runs/{run_id}/resume')
    def resume_sync(run_id: str):
        try:
            return service.resume_time_sync(run_id)
        except RuntimeError as error:
            code = str(error)
            raise HTTPException(status_code=409, detail={'code': code,
                'message': sync_failure_message(code)}) from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail={'code': str(error), 'message': sync_failure_message(str(error))}) from None

    @router.post('/notices/import-one')
    def import_one_notice(request: SingleNoticeRequest) -> dict:
        try:
            return service.import_one(request.category, request.index)
        except PortalError as error:
            client_error(error)
        except RuntimeError as error:
            if str(error) == 'sync_already_running':
                raise HTTPException(status_code=409, detail={'code': 'sync_already_running',
                                                             'message': '已有采集任务运行中。'}) from None
            raise HTTPException(status_code=503, detail={'code': 'single_notice_import_failed',
                                                         'message': '单篇通知保存或索引未完成，请核对本机记录。'}) from None
        except ValueError:
            raise HTTPException(status_code=503, detail={'code': 'single_notice_import_failed',
                                                         'message': '单篇通知保存或索引未完成，请核对本机记录。'}) from None

    @router.post('/notices/import-list')
    def import_notice_list(request: NoticeBatchRequest) -> dict:
        try:
            return service.import_list(request.category, request.limit)
        except PortalError as error:
            client_error(error)
        except RuntimeError as error:
            busy = str(error) == 'sync_already_running'
            raise HTTPException(status_code=409 if busy else 503, detail={
                'code': 'sync_already_running' if busy else 'batch_import_failed',
                'message': '已有采集任务运行中。' if busy else '本轮列表读取或保存未完成，失败记录已保留。'}) from None

    @router.post('/sync/cancel')
    def cancel_sync():
        return service.cancel_sync()

    @router.get('/runs')
    def runs(limit: int = Query(20, ge=1, le=100)):
        return store.list_runs(target, limit)

    @router.get('/runs/{run_id}')
    def run(run_id: str):
        value = store.get_run(target, run_id)
        if not value:
            raise HTTPException(status_code=404, detail={'code': 'run_not_found', 'message': '同步记录不存在。'})
        return value

    @router.get('/notices')
    def notices(date_from: date | None = None, date_to: date | None = None,
                category: str | None = None, limit: int = Query(100, ge=1, le=1000)):
        if date_from and date_to and date_from > date_to:
            raise HTTPException(status_code=422, detail={'code': 'date_range_invalid', 'message': '结束日期须不早于开始日期。'})
        requested_category = category
        category = canonical_portal_category(category) if category else None
        if requested_category and category not in CATEGORIES:
            raise HTTPException(status_code=422, detail={'code': 'category_invalid', 'message': '栏目无效。'})
        return store.notice_rows(target, date_from=date_from.isoformat() if date_from else None,
                                 date_to=date_to.isoformat() if date_to else None,
                                 category=category, limit=limit)

    return router
