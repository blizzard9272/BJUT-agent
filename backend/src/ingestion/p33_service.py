"""Persistent P3.3 portal capture, deduplication, indexing and local scheduler."""
from __future__ import annotations

from base64 import b64decode
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from persistence import storage
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from integrations.collector_runtime import CollectorRuntime
from integrations.portal_client import PortalClient, PortalError
from security.portal_security import matches_local_scope, query_scope, validate_portal_url
from persistence import portal_store as store
from ingestion.portal_categories import PORTAL_CATEGORIES, canonical_portal_category
from ingestion.sync_journal import SyncJournal
from ingestion.daily_update import new_job, stop_reason as daily_stop_reason, charge_uncertain_reservation, resume_limit_reason, REQUEST_RESERVE as TIME_SYNC_REQUEST_RESERVE

TZ = ZoneInfo('Asia/Shanghai')
TIME_SYNC_CATEGORIES = list(PORTAL_CATEGORIES)
# User confirmed on 2026-10-22 that these eight portal lists are newest first.
TIME_SYNC_PUBLICATION_ORDER = 'desc'
_CATEGORY_LOCAL_SYNC_FAILURES = {
    'portal_structure_unrecognized', 'category_not_found', 'entry_target_not_found',
    'notice_structure_unrecognized',
    'list_structure_unrecognized', 'pagination_control_missing', 'pagination_control_unverified',
    'pagination_transition_unverified', 'resume_cursor_invalid',
    'pagination_unverified', 'pagination_unverified_or_cycle', 'page_limit', 'item_limit',
    'publication_or_entry_unrecognized', 'unverified_notice_origin', 'notice_read_failed',
    'notice_detail_unrecognized', 'notice_detail_ambiguous', 'notice_detail_identity_unconfirmed',
    'detail_scan_limited', 'read_failed', 'page_incomplete', 'coverage_incomplete', 'batch_incomplete',
}


def _category_failure_is_local(code: str | None) -> bool:
    return str(code or '') in _CATEGORY_LOCAL_SYNC_FAILURES


def _advance_body_retry(item, result, *, failed, blocked):
    """Keep failed entries durable while the enumeration cursor moves forward."""
    queue = item.setdefault('failed_reads', [])
    if item.get('read_retry'):
        if blocked:
            return None
        if queue:
            first = queue.pop(0)
            if failed:
                queue.append(first)
        item['cursor'] = queue[0] if queue else None
        item['complete'] = not queue and bool(item.get('enumeration_complete'))
        return 'retry_wait' if failed else 'retry_next'
    for cursor in result.get('failed_cursors') or []:
        if cursor not in queue:
            queue.append(cursor)
    if blocked:
        return None
    if result.get('failed_cursors') and result.get('list_next_cursor'):
        item['cursor'] = result['list_next_cursor']
        return 'enumerate_next'
    terminal = result.get('list_complete', result.get('complete'))
    if terminal and queue:
        item['enumeration_complete'] = True
        item['read_retry'] = True
        item['cursor'] = queue[0]
        return 'retry_wait'
    return None


def _repair_legacy_unread_cursors(state: dict) -> None:
    """Replay safely where the old collector could advance past a failed body."""
    if state.get('unread_cursor_policy') == 2:
        return
    for item in state.get('categories', {}).values():
        cursor = item.get('cursor')
        if not item.get('complete') and item.get('body_failures', 0) and cursor:
            item['cursor'] = {'url': cursor['url'], 'offset': 0, 'page_number': 1}
            item['cursor_repair_count'] = int(item.get('cursor_repair_count', 0)) + 1
            item['failure_codes'] = list(dict.fromkeys([
                *item.get('failure_codes', []), 'legacy_unread_cursor_rewound']))
    state['unread_cursor_policy'] = 2


def _apply_confirmed_range_order(state: dict) -> None:
    if state.get('range_policy_revision') == 1:
        return
    state['prior_range_checkpoint'] = {
        name: {key: item.get(key) for key in ['cursor','complete','reason','failed_reads']}
        for name,item in state.get('categories', {}).items()}
    state['superseded_pending_receipt'] = state.get('pending_receipt')
    state['pending_receipt'] = state['pending_category'] = state['pending_cursor'] = None
    for item in state.get('categories', {}).values():
        item.update(cursor=None,complete=False,enumeration_complete=False,read_retry=False,failed_reads=[])
    state.update(publication_order=TIME_SYNC_PUBLICATION_ORDER,
                 publication_order_confirmation='user_2026-10-22',range_policy_revision=1,next_category_index=0)


def _next_time_category(categories: list[str], pending: list[str], exhausted: dict,
                        start_index: int) -> str | None:
    if not categories:
        return None
    pending_set = set(pending)
    for offset in range(len(categories)):
        name = categories[(max(0, start_index) + offset) % len(categories)]
        if name in pending_set and name not in exhausted:
            return name
    return None


def _time_sync_capture_budget(limit: int, used: int) -> int:
    remaining = max(0, int(limit) - int(used))
    safe_budget = remaining - TIME_SYNC_REQUEST_RESERVE
    minimum_budget = min(128, max(1, int(limit) // 4))
    return safe_budget if safe_budget >= minimum_budget else 0


def _advance_time_category(state: dict, category: str) -> None:
    try:
        index = TIME_SYNC_CATEGORIES.index(category)
    except ValueError:
        return
    state['next_category_index'] = (index + 1) % len(TIME_SYNC_CATEGORIES)


def _write_private_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class PersonalService:
    def save_notice_with_assets(self, notice, run_id, *, media_budget=None, **options):
        outcome = store.upsert_notice(self.target, notice, run_id, **options)
        if notice.get('content_assets'):
            try:
                from persistence import asset_store
                if asset_store.available(self.target):
                    parent = store.notice_for_url(self.target, notice['url'])
                    if parent:
                        from documents.asset_policy import MAX_MEDIA_BYTES_PER_RUN
                        budget = media_budget if media_budget is not None else {'remaining_bytes': MAX_MEDIA_BYTES_PER_RUN}
                        self.assets.register_notice(
                            notice,
                            parent['document_id'],
                            auto_fetch_media=outcome in {'added', 'updated'},
                            media_budget=budget,
                        )
            except Exception:
                # The notice is committed; an asset problem must not be reported as lost body text.
                if self.processing:
                    parent = store.notice_for_url(self.target, notice['url'])
                    self.processing.record_event(stage='attachment', reason='attachment_asset_registration_failed',
                        source=notice['url'], title=notice['title'], document_id=parent['document_id'] if parent else None,
                        fingerprint=parent['content_fingerprint'] if parent else None, run_id=run_id,
                        payload={'namespace':'normal'}, event=run_id)
        return outcome

    def __init__(self, home: Path, target: Path):
        self.home = Path(home).resolve()
        self.target = Path(target).resolve()
        self._time_sync_path = self.home / 'private' / 'time-sync-progress.json'
        self._time_receipt_dir = self.home / 'private' / 'time-sync-receipts'
        self._time_state_lock = threading.RLock()
        self.sync_journal = SyncJournal(self.home, _write_private_json)
        self.historical_journal = SyncJournal(self.home, _write_private_json, namespace='backfill')
        self.processing = None
        self.runtime = CollectorRuntime(self.home)
        self.client: PortalClient = self.runtime.client
        from documents.asset_service import AssetService
        from retrieval.hybrid_search import prepare_index as prepare_asset_vectors
        self.assets = AssetService(self.target, self.home, client=self.client, vector_builder=prepare_asset_vectors)
        self.collector_startup_error: str | None = None
        self._guard = threading.RLock()
        self._active: dict | None = None
        self._scheduler_stop = threading.Event()
        self._scheduler: threading.Thread | None = None

    def startup(self, *, manage_collector=True, automatic_sync=True):
        from persistence.portal_store import init_schema
        init_schema(self.target)
        self.recover_runs()
        self.normal_sync_state()
        from ingestion.processing_service import ProcessingManager
        manager = ProcessingManager(self)
        try:
            manager.ready()
        except ValueError as error:
            if str(error) != 'processing_upgrade_required': raise
        else:
            self.processing = manager
            manager.repo.recover_interrupted()
        self.ensure_index()
        try:
            if manage_collector:self.runtime.start()
            else:self.client.call('status',timeout=4)
            self.collector_startup_error = None
        except PortalError as error:
            self.collector_startup_error=error.code
        except RuntimeError as error:
            # The API can still serve uploaded local documents if the collector cannot bind.
            known = {'collector_dependency_missing', 'collector_not_owned', 'collector_port_unavailable',
                     'collector_update_stop_failed', 'collector_start_failed', 'collector_start_timeout'}
            self.collector_startup_error = str(error) if str(error) in known else 'collector_start_failed'
        if automatic_sync:
            self._scheduler_stop.clear()
            self._scheduler = threading.Thread(target=self._schedule_loop, name='p33-scheduler', daemon=True)
            self._scheduler.start()

    def ensure_index(self):
        from retrieval.search import IndexUnavailable, build_index, load_snapshot
        try:
            load_snapshot(self.target)
            from retrieval.evidence_retrieval import configuration
            if configuration(self.target):
                from retrieval.index_maintenance import status, retry
                if status(self.target)['status'] != 'ready':
                    return retry(self.target)
            return {'status': 'ready', 'reused': True}
        except IndexUnavailable:
            # Rebuild only after a missing, stale, or invalid cache; routine restart
            # preserves chunk identities used to validate persisted citations.
            return build_index(self.target)

    def shutdown(self):
        self.assets.close()
        self._scheduler_stop.set()
        if self._scheduler and self._scheduler.is_alive():
            self._scheduler.join(timeout=8)
            if self._scheduler.is_alive():
                raise RuntimeError('scheduler_shutdown_failed')
        self.cancel_sync()
        deadline = time.monotonic() + 45
        while self.active_run() and time.monotonic() < deadline:
            time.sleep(.2)
        if self.active_run():
            raise RuntimeError('active_sync_shutdown_failed')
        stopped = self.runtime.stop()
        if self.runtime.owns_process:
            raise RuntimeError('collector_shutdown_failed')

    def recover_runs(self):
        with closing(store.connect(self.target)) as c:
            rows = c.execute("SELECT id FROM p33_sync_runs WHERE status IN ('queued','running')").fetchall()
            c.execute("UPDATE p33_summary_model_calls SET status='uncertain',ended_at=?,error_code=COALESCE(error_code,'process_stopped') WHERE status='started'",
                      (time.time(),))
        for row in rows:
            store.finish_run(self.target, row['id'], 'incomplete', {
                'error_code': 'process_stopped', 'complete': False,
            })

    def _schedule_loop(self):
        while not self._scheduler_stop.wait(5):
            try:
                settings = store.get_settings(self.target)
                if not settings['enabled'] or self.active_run():
                    continue
                latest = store.latest_run(self.target)
                if not latest:
                    due = True
                else:
                    ended = latest.get('ended_at') or latest.get('started_at')
                    if isinstance(ended, str):
                        ended = datetime.fromisoformat(ended.replace('Z', '+00:00'))
                    if ended.tzinfo is None:
                        ended = ended.replace(tzinfo=timezone.utc)
                    due = (datetime.now(timezone.utc) - ended).total_seconds() >= settings['interval_minutes'] * 60
                if due:
                    campaign = store.sync_campaign(self.target)
                    checkpoint = self._read_time_state()
                    normal = self.normal_sync_state()
                    if (checkpoint and not checkpoint.get('campaign_complete') and not checkpoint.get('sweep_complete')
                        and not (checkpoint.get('campaign_kind')=='initial' and normal['incremental_ready'])):
                        self.resume_time_sync(checkpoint['run_id'])
                    else:
                        self.start_time_sync('incremental' if normal['incremental_ready'] else 'initial')
            except Exception:
                # Scheduler diagnostics contain no page, document, or exception text.
                continue

    def active_run(self):
        with self._guard:
            return ({key: value for key, value in self._active.items() if key != 'cancel'}
                    if self._active else None)

    def import_one(self, category: str, index: int = 0) -> dict:
        """Import one visibly categorized notice, without claiming sync coverage."""
        category = canonical_portal_category(category) or ''
        if category not in PORTAL_CATEGORIES or not 0 <= index <= 999:
            raise ValueError('single_notice_scope_invalid')
        with self._guard:
            if self._active:
                raise RuntimeError('sync_already_running')
            run_id = uuid4().hex
            cancelled = threading.Event()
            self._active = {'id': run_id, 'mode': 'manual', 'cancel': cancelled}
        summary = {'complete': False, 'page_limit': 1, 'item_limit': 1,
                   'request_limit': 60, 'listed_count': 0, 'notices_read': 0,
                   'added': 0, 'updated': 0, 'unchanged': 0, 'request_count': 0}
        started = False
        stage='capture'
        try:
            store.start_run(self.target, run_id, 'manual', [category])
            started = True
            result = self.client.call('capture-one', {'category': category, 'index': index}, timeout=45)
            if cancelled.is_set():
                raise PortalError('cancelled')
            summary['request_count'] = int(result.get('request_count', 0))
            notices = result.get('notices') or []
            if (not result.get('complete') or len(notices) != 1 or result.get('failures')
                    or result.get('request_limit_hit') or result.get('cancelled')):
                raise PortalError('notice_structure_unrecognized')
            notice = notices[0]
            if notice.get('category') != category:
                raise PortalError('notice_structure_unrecognized')
            notice['url'] = validate_portal_url(notice['url'], self.home / 'private')
            summary.update(listed_count=1, notices_read=1)
            stage='store'
            outcome = self.save_notice_with_assets(notice, run_id)
            summary[outcome] += 1
            # Reuse valid chunks for unchanged content, including after restart.
            stage='index'
            if outcome in {'added', 'updated'}:
                from retrieval.search import build_index
                index_state = build_index(self.target)
            else:
                index_state = self.ensure_index()
            stage='verify_stored'
            row = store.notice_for_url(self.target, notice['url'])
            document = store.get_notice(self.target, row['document_id'])
            if document['body'] != notice['body'] or document['title'] != notice['title']:
                raise PortalError('notice_structure_unrecognized')
            summary['error_code'] = 'single_notice_scope'
            stage='finish'
            store.finish_run(self.target, run_id, 'incomplete', summary)
            return {'kind': 'p33_single_notice', 'run_id': run_id, 'document_id': row['document_id'],
                    'outcome': outcome, 'stored_matches_read': True,
                    'body_characters': len(notice['body']),
                    'index_status': index_state.get('status'),
                    'request_count': summary['request_count'],
                    'blocked_destination_count': int(result.get('blocked_destination_count', 0)),
                    'source_identity_valid': True, 'category_verified': True,
                    'attachments_imported': 0, 'attachment_links': len(notice.get('attachments') or []),
                    'category_coverage_complete': False}
        except Exception as error:
            # Fixed metadata only: never persist source bodies, URLs or raw
            # exception strings while diagnosing a failed single-notice import.
            diagnostic={'run_id':run_id,'stage':stage,'exception_type':type(error).__name__}
            candidate=getattr(error,'code',None)
            if isinstance(candidate,str) and candidate.replace('_','').isascii() and candidate.replace('_','').isalpha():diagnostic['code']=candidate
            try:
                path=self.home/'private'/'single-notice-failures.jsonl'
                with path.open('a',encoding='utf-8') as stream:stream.write(json.dumps(diagnostic)+'\n')
            except OSError:pass
            if started:
                summary['error_code'] = error.code if isinstance(error, PortalError) else 'single_notice_import_failed'
                if isinstance(error, sqlite3.DatabaseError):
                    summary['error_code'] = 'single_notice_storage_failed'
                store.finish_run(self.target, run_id, 'failed', summary)
            if isinstance(error, sqlite3.DatabaseError):
                raise RuntimeError('single_notice_storage_failed') from None
            raise
        finally:
            with self._guard:
                if self._active and self._active['id'] == run_id:
                    self._active = None

    def import_list(self, category: str, limit: int = 5) -> dict:
        """Read a bounded current list, preserve partial successes, index once."""
        category = canonical_portal_category(category) or ''
        if category not in PORTAL_CATEGORIES or type(limit) is not int or not 2 <= limit <= 20:
            raise ValueError('list_scope_invalid')
        with self._guard:
            if self._active:
                raise RuntimeError('sync_already_running')
            run_id, cancelled = uuid4().hex, threading.Event()
            self._active = {'id': run_id, 'mode': 'manual', 'cancel': cancelled}
        summary = {'complete': False, 'page_limit': 1, 'item_limit': limit, 'request_limit': 400,
                   'listed_count': 0, 'notices_read': 0, 'added': 0, 'updated': 0,
                   'unchanged': 0, 'request_count': 0, 'failures': 0}
        started = False
        try:
            store.start_run(self.target, run_id, 'manual', [category]); started = True
            data = self.client.call('capture-list', {'category': category, 'limit': limit}, timeout=180)
            # Keep the actual bounded read locally even if saving later fails.
            receipts = self.home / 'private' / 'capture-receipts'
            receipts.mkdir(parents=True, exist_ok=True)
            receipt = receipts / (run_id + '.json')
            receipt.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            notices = data.get('notices') or []
            selected = int(data.get('selected_count', 0))
            if not 0 < selected <= limit or len(notices) > selected:
                raise PortalError('notice_structure_unrecognized')
            failures = [{'index': row.get('index'), 'stage': 'read', 'reason': row.get('reason')}
                        for row in data.get('failures') or []]
            documents, seen, changed = [], set(), False
            from documents.asset_policy import MAX_MEDIA_BYTES_PER_RUN
            media_budget = {'remaining_bytes': MAX_MEDIA_BYTES_PER_RUN}
            summary.update(listed_count=int(data.get('listed_count', selected)), notices_read=len(notices),
                           request_count=int(data.get('request_count', 0)), pages_seen=1)
            for index, notice in enumerate(notices):
                if cancelled.is_set(): break
                try:
                    if notice.get('category') != category: raise ValueError('category_mismatch')
                    notice['url'] = validate_portal_url(notice['url'], self.home / 'private')
                    if notice['url'] in seen: raise ValueError('duplicate_notice_url')
                    seen.add(notice['url'])
                    outcome = self.save_notice_with_assets(notice, run_id, media_budget=media_budget)
                    row = store.notice_for_url(self.target, notice['url'])
                    saved = store.get_notice(self.target, row['document_id'])
                    if saved['body'] != notice['body'].strip() or saved['title'] != notice['title']:
                        raise ValueError('saved_content_mismatch')
                    summary[outcome] += 1; changed |= outcome in {'added', 'updated'}
                    documents.append({'document_id': row['document_id'], 'outcome': outcome,
                                      'body_characters': len(notice['body'])})
                except Exception:
                    failures.append({'index': index, 'stage': 'save', 'reason': 'notice_save_failed'})
            if changed:
                from retrieval.search import build_index
                index_state = build_index(self.target)
            else:
                index_state = self.ensure_index()
            batch_complete = (bool(data.get('complete')) and len(documents) == selected and not failures
                              and not cancelled.is_set() and index_state.get('status') == 'ready')
            summary['failures'] = len(failures) + max(0, selected - len(documents) - len(failures))
            summary['error_code'] = 'bounded_list_scope' if batch_complete else 'batch_incomplete'
            # Even success covers the selected batch, never every page/category.
            store.finish_run(self.target, run_id, 'cancelled' if cancelled.is_set() else 'incomplete', summary)
            return {'kind': 'p33_notice_batch', 'run_id': run_id, 'batch_complete': batch_complete,
                    'entry_method': data.get('entry_method') if data.get('entry_method') in {'reuse_list','dom_normal_click','uia_invoke'} else 'unknown',
                    'category_coverage_complete': False, 'scope': 'current_list_page',
                    'listed_count': summary['listed_count'], 'selected_count': selected,
                    'attempted_count': int(data.get('attempted_count', 0)),
                    'read_count': len(notices), 'saved_count': len(documents), 'documents': documents,
                    'failures': failures, 'unattempted_count': int(data.get('unattempted_count', 0)),
                    'added': summary['added'], 'updated': summary['updated'], 'unchanged': summary['unchanged'],
                    'index_status': index_state.get('status'), 'request_count': summary['request_count'],
                    'request_limit_hit': bool(data.get('request_limit_hit')),
                    'blocked_destination_count': int(data.get('blocked_destination_count', 0)),
                    'attachments_imported': 0}
        except Exception as error:
            if started:
                summary['error_code'] = error.code if isinstance(error, PortalError) else 'batch_import_failed'
                store.finish_run(self.target, run_id, 'failed', summary)
            if not isinstance(error, PortalError): raise RuntimeError('batch_import_failed') from None
            raise
        finally:
            with self._guard:
                if self._active and self._active['id'] == run_id: self._active = None

    def start_sync(self, *, mode='manual', date_from=None, date_to=None, keyword=None):
        with self._guard:
            if self._active:
                raise RuntimeError('sync_already_running')
            run_id = uuid4().hex
            scope = query_scope('', today=datetime.now(TZ).date())
            start = date.fromisoformat(date_from) if date_from else date.fromisoformat(scope['date_from'])
            end = date.fromisoformat(date_to) if date_to else date.fromisoformat(scope['date_to'])
            if start > end or (end - start).days > 365:
                raise ValueError('date_range_invalid')
            categories = (list(PORTAL_CATEGORIES) if mode == 'query'
                          else store.get_settings(self.target)['categories'])
            store.start_run(self.target, run_id, mode, categories, start.isoformat(), end.isoformat())
            cancel = threading.Event()
            self._active = {'id': run_id, 'mode': mode, 'cancel': cancel, 'started_at': datetime.now(timezone.utc).isoformat()}
            thread = threading.Thread(target=self._run, args=(run_id, mode, start, end, keyword, cancel),
                                      name='p33-sync-' + run_id[:8], daemon=True)
            thread.start()
            return {'run_id': run_id, 'status': 'running'}

    def _read_time_state(self, kind='normal') -> dict | None:
        try:
            path = self.home / 'private' / 'backfill-time-sync-progress.json' if kind == 'backfill' else self._time_sync_path
            state = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(state, dict) or state.get('version') != 1:
            return None
        return state

    def _write_time_state(self, state: dict) -> None:
        with self._time_state_lock:
            path = self.home / 'private' / 'backfill-time-sync-progress.json' if state.get('campaign_kind') == 'backfill' else self._time_sync_path
            _write_private_json(path, state)

    def _journal_for(self, state):
        return self.historical_journal if state.get('campaign_kind') == 'backfill' else self.sync_journal

    def start_backfill(self, start: date, end: date):
        if start > end or (end-start).days > 30 or end >= datetime.now(TZ).date():
            raise ValueError('backfill_range_invalid')
        prior = self._read_time_state('backfill')
        if (self.home/'private'/'backfill-time-sync-progress.json').exists() and prior is None:
            raise ValueError('sync_checkpoint_corrupt')
        expired = prior and not prior.get('sweep_complete') and resume_limit_reason(prior)
        if prior and not prior.get('sweep_complete') and not expired:
            raise ValueError('backfill_resume_required')
        if not self.processing: raise ValueError('processing_upgrade_required')
        return self._begin_time_sync('backfill', start, end, automatic=True, replaces=prior if expired else None)

    def start_time_sync(self, kind: str, *, automatic=False) -> dict:
        if kind not in {'initial', 'incremental'}:
            raise ValueError('sync_kind_invalid')
        today = datetime.now(TZ).date()
        normal = self.normal_sync_state()
        campaign = store.sync_campaign(self.target)
        prior = self._read_time_state()
        if self._time_sync_path.exists() and prior is None:
            raise ValueError('sync_checkpoint_corrupt')
        expired = prior and not prior.get('sweep_complete') and resume_limit_reason(prior)
        if prior and not prior.get('campaign_complete') and not prior.get('sweep_complete') and not expired and not (
                prior.get('campaign_kind') == 'initial' and normal['incremental_ready']):
            raise ValueError('sync_resume_required')
        if kind == 'initial':
            if campaign.get('initial_sync_complete') or normal['incremental_ready']:
                raise ValueError('initial_sync_already_complete')
            start, end = today - timedelta(days=6), today
        else:
            if not normal['incremental_ready']:
                raise ValueError('initial_sync_required')
            start = date.fromisoformat(normal['successful_watermark'] or str(campaign['initial_sync_to']))
            end = today
        return self._begin_time_sync(kind, start, end, automatic=automatic, replaces=prior if expired else None)

    def normal_sync_state(self) -> dict:
        """Import a traversed legacy baseline without claiming every body was read."""
        state = self._read_time_state()
        self.sync_journal.import_baseline(state or {})
        normal = self.sync_journal.public()
        if normal['baseline']:
            campaign = store.sync_campaign(self.target)
            baseline = normal['baseline']
            for field, key in [('initial_sync_from','date_from'),('initial_sync_to','date_to')]:
                if campaign.get(field) and str(campaign[field]) != baseline[key]:
                    raise ValueError('sync_baseline_conflict')
            if not campaign.get('initial_sync_from') or not campaign.get('initial_sync_to'):
                store.set_sync_campaign(self.target, initial_from=baseline['date_from'], initial_to=baseline['date_to'])
            receipt = self.sync_journal.receipt(state['run_id']) if state else None
            if receipt and not state.get('sweep_complete'):
                state['sweep_complete'] = True
                state['campaign_complete'] = bool(receipt.get('complete'))
                self._write_time_state(state)
                store.finish_run(self.target, state['run_id'], 'complete' if receipt.get('complete') else 'incomplete', receipt)
            if normal['successful_watermark'] and receipt and state.get('campaign_kind') == 'incremental':
                if str(campaign.get('last_incremental_on') or '') != normal['successful_watermark']:
                    store.set_sync_campaign(self.target, incremental_on=normal['successful_watermark'])
        return normal

    def _begin_time_sync(self, kind: str, start: date, end: date, state: dict | None = None, *, automatic=False,
                         replaces: dict | None = None) -> dict:
        with self._guard:
            if self._active:
                raise RuntimeError('sync_already_running')
            if replaces:
                current = self._read_time_state('backfill' if kind == 'backfill' else 'normal')
                if current != replaces or not resume_limit_reason(current):
                    raise ValueError('sync_checkpoint_changed')
                digest = sha256(json.dumps(current, sort_keys=True).encode('utf-8')).hexdigest()
                _write_private_json(self.home / 'private' / 'time-sync-archives' / (digest + '.json'), current)
            if state and state.get('daily_job'):
                if state.get('request_reservation'):
                    charge_uncertain_reservation(state)
                    self._write_time_state(state)
                state['daily_job']['cancel_requested'] = False
                reason = resume_limit_reason(state)
                if reason:
                    raise ValueError(reason)
            run_id = uuid4().hex
            if state is None:
                campaign = store.sync_campaign(self.target)
                state = {
                    'version': 1, 'campaign_kind': kind, 'date_from': start.isoformat(),
                    'publication_order': TIME_SYNC_PUBLICATION_ORDER,
                    'publication_order_confirmation': 'user_2026-10-22', 'range_policy_revision': 1,
                    'verification_date_from': str(campaign['initial_sync_from']) if kind == 'incremental' and campaign.get('initial_sync_from') else start.isoformat(),
                    'date_to': end.isoformat(), 'campaign_complete': False,
                    'run_id': run_id, 'sweep_id':run_id, 'run_chain':[run_id], 'next_category_index': 0,
                    'pending_receipt': None, 'pending_category': None,
                    'pending_cursor': None, 'run': {}, 'totals': self._empty_time_stats(),
                    'categories': {
                        category: {'cursor': None, 'pages': 0, 'listed_count': 0, 'read_count': 0,
                                   'body_failures': 0, 'attachments_not_read': 0,
                                   'complete': False, 'reason': None, 'stage': None, 'failure_codes': []}
                        for category in TIME_SYNC_CATEGORIES
                    },
                }
            else:
                state.setdefault('sweep_id',state['run_id'])
                state.setdefault('run_chain',[state['run_id']]).append(run_id)
                state['run_id'] = run_id
                state['pending_receipt'] = state.get('pending_receipt')
                if not isinstance(state.get('next_category_index'), int):
                    state['next_category_index'] = 1 % len(TIME_SYNC_CATEGORIES)
                state['run'] = {}
            if automatic and 'daily_job' not in state:
                state['daily_job'] = new_job()
            if state.get('daily_job'):
                state['daily_job'].update(status='running', cancel_requested=False, stop_reason=None)
            state['error_stage'] = None
            state['run'] = self._empty_time_stats()
            state['run']['category_pages'] = {category: 0 for category in TIME_SYNC_CATEGORIES}
            state['run']['category_items'] = {category: 0 for category in TIME_SYNC_CATEGORIES}
            state['run']['exhausted_categories'] = {}
            store.start_run(self.target, run_id, f"time_{kind}", TIME_SYNC_CATEGORIES,
                            state['date_from'], state['date_to'])
            self._write_time_state(state)
            cancel = threading.Event()
            self._active = {'id': run_id, 'mode': f'time_{kind}', 'cancel': cancel,
                            'started_at': datetime.now(timezone.utc).isoformat()}
            thread = threading.Thread(target=self._run_time_sync, args=(run_id, cancel),
                                      kwargs={'checkpoint_kind': 'backfill'} if kind == 'backfill' else {},
                                      name='p33-time-sync-' + run_id[:8], daemon=True)
            thread.start()
            return {'run_id': run_id, 'status': 'running', 'campaign_kind': kind,
                    'date_from': state['date_from'], 'date_to': state['date_to']}

    @staticmethod
    def _empty_time_stats() -> dict:
        return {'pages_seen': 0, 'listed_count': 0, 'notices_read': 0, 'read_failures': 0,
                'attachment_failures': 0, 'attachments_not_read': 0, 'added': 0,
                'updated': 0, 'unchanged': 0, 'request_count': 0}

    def resume_time_sync(self, run_id: str) -> dict:
        receipt = self.sync_journal.receipt(run_id)
        if not receipt:
            receipt = self.historical_journal.receipt(run_id)
        if receipt:
            return {'run_id':run_id, 'status':'complete' if receipt.get('complete') else 'incomplete',
                    'reused':True, 'sweep_complete':True, 'date_from':receipt['date_from'],
                    'date_to':receipt['date_to'], 'gap_count':receipt.get('gap_count',0)}
        state = self._read_time_state()
        if not state or state.get('run_id') != run_id:
            state = self._read_time_state('backfill')
        if not state or state.get('campaign_complete') or state.get('run_id') != run_id:
            raise ValueError('sync_checkpoint_unavailable')
        row = store.get_run(self.target, run_id)
        if not row or row.get('status') not in {'incomplete', 'failed', 'cancelled'}:
            raise ValueError('sync_run_not_resumable')
        _repair_legacy_unread_cursors(state)
        _apply_confirmed_range_order(state)
        return self._begin_time_sync(state['campaign_kind'], date.fromisoformat(state['date_from']),
                                     date.fromisoformat(state['date_to']), state)

    def _time_coverage(self, state: dict) -> list[dict]:
        rows = []
        gaps = self._journal_for(state).public()['gaps']
        for category in TIME_SYNC_CATEGORIES:
            item = state['categories'][category]
            rows.append({
                'category': category, 'pages': int(item.get('pages', 0)),
                'item_count': int(item.get('listed_count', 0)),
                'listed_count': int(item.get('listed_count', 0)),
                'read_count': int(item.get('read_count', 0)),
                'body_failures': int(item.get('body_failures', 0)),
                'attachments_not_read': int(item.get('attachments_not_read', 0)),
                'complete': bool(item.get('complete')) and not any(row['category']==category for row in gaps),
                'enumeration_complete': bool(item.get('enumeration_complete') or item.get('complete')),
                'pending_body_reads': max(len(item.get('failed_reads') or []),sum(row['category']==category for row in gaps)),
                'range_boundary': item.get('range_boundary'),
                'deferred_entries':int(item.get('deferred_entries',0)),
                'reason': item.get('reason'),
                'stage': item.get('stage'),
                'resumable': not bool(item.get('complete')) and bool(item.get('cursor') is not False),
                'failure_codes': list(item.get('failure_codes', []))[:12],
            })
        return rows

    def _time_summary(self, state: dict, run_id: str, *, complete: bool, error_code: str | None,
                      resumable: bool, active_category: str | None = None) -> dict:
        run = dict(state.get('run') or self._empty_time_stats())
        return {
            **run, 'notices_seen': run['listed_count'], 'failures': run['read_failures'] + run['attachment_failures'],
            'date_field': 'portal_publication_date', 'date_from': state['date_from'], 'date_to': state['date_to'],
            'verification_date_from': state.get('verification_date_from') or state['date_from'],
            'campaign_kind': state['campaign_kind'], 'complete': complete, 'resumable': resumable,
            'sweep_complete':bool(state.get('sweep_complete')),
            'sweep_id':state.get('sweep_id',run_id),'run_chain':state.get('run_chain',[run_id]),
            'sweep_totals':state.get('totals',run),
            **self._journal_for(state).public(),
            'categories': self._time_coverage(state), 'active_category': active_category,
            'page_limit': int(store.get_settings(self.target)['page_limit']),
            'item_limit': int(store.get_settings(self.target)['item_limit']),
            'request_limit': int(store.get_settings(self.target)['request_limit']),
            'error_code': error_code, 'last_checkpoint_at': datetime.now(timezone.utc).isoformat(),
            'error_stage': state.get('error_stage'),
        }

    def _run_time_sync(self, run_id: str, cancel: threading.Event, timeout: int = 900, checkpoint_kind='normal') -> None:
        state = self._read_time_state(checkpoint_kind)
        journal = self._journal_for(state or {})
        settings = store.get_settings(self.target)
        settings['request_limit'] = min(400, int(settings['request_limit']))
        settings['delay_ms'] = max(1000, int(settings['delay_ms'])) if state and state.get('daily_job') else settings['delay_ms']
        status, error_code, complete = 'failed', None, False
        if state and state.get('daily_job'):
            timeout = min(timeout, max(0, state['daily_job']['started_at'] + state['daily_job']['seconds_limit'] - time.time()))
        deadline = time.monotonic() + timeout
        if not state or state.get('run_id') != run_id:
            error_code = 'sync_checkpoint_unavailable'
        else:
            try:
                # A prior request cap may leave the current SPA list unready.
                # Capture performs the approved portal navigation, identity,
                # unique category/frame and list checks inside its own budget.
                # A redundant current-page status probe must not block that recovery.
                while True:
                    if cancel.is_set():
                        status, error_code = 'cancelled', 'cancelled'
                        break
                    run = state['run']
                    if state.get('daily_job'):
                        limit_reason = daily_stop_reason(state)
                        if limit_reason:
                            error_code = limit_reason
                            break
                    if time.monotonic() >= deadline:
                        error_code = 'time_limit'
                        break
                    if run['request_count'] >= int(settings['request_limit']):
                        error_code = 'request_limit'
                        break
                    pending_categories = [name for name in TIME_SYNC_CATEGORIES
                                          if not state['categories'][name]['complete']]
                    pending_receipt_category = state.get('pending_category')
                    if state.get('pending_receipt') and pending_receipt_category in pending_categories:
                        category = pending_receipt_category
                    else:
                        category = _next_time_category(TIME_SYNC_CATEGORIES, pending_categories,
                            run['exhausted_categories'], int(state.get('next_category_index', 0)))
                    if category is None:
                        if not pending_categories:
                            complete, status = True, 'complete'
                        else:
                            error_code = next(iter(run['exhausted_categories'].values()), 'run_limit_reached')
                        break
                    if run['category_pages'][category] >= int(settings['page_limit']):
                        run['exhausted_categories'][category] = 'page_limit'
                        state['categories'][category]['reason'] = 'page_limit'
                        _advance_time_category(state, category)
                        self._write_time_state(state)
                        continue
                    if run['category_items'][category] >= int(settings['item_limit']):
                        run['exhausted_categories'][category] = 'item_limit'
                        state['categories'][category]['reason'] = 'item_limit'
                        _advance_time_category(state, category)
                        self._write_time_state(state)
                        continue
                    category_state = state['categories'][category]
                    active_category = category
                    if state.get('pending_receipt'):
                        receipt_name = Path(str(state['pending_receipt'])).name
                        receipt_path = self._time_receipt_dir / receipt_name
                        try:
                            result = json.loads(receipt_path.read_text('utf-8'))
                        except (OSError, ValueError, TypeError):
                            error_code = 'page_receipt_unavailable'
                            break
                        pending_category = state.get('pending_category')
                        cursor_before = state.get('pending_cursor')
                        from_receipt = True
                    else:
                        capture_request_budget = _time_sync_capture_budget(
                            int(settings['request_limit']), run['request_count'])
                        if state.get('daily_job'):
                            capture_request_budget = min(capture_request_budget, max(0,
                                state['daily_job']['request_limit'] - state['totals']['request_count'] - TIME_SYNC_REQUEST_RESERVE))
                        if capture_request_budget < 1:
                            error_code = 'request_limit'
                            break
                        remaining_items = int(settings['item_limit']) - run['category_items'][category]
                        scope = {
                            'categories': [category], 'dateFrom': state['date_from'], 'dateTo': state['date_to'],
                            'pageLimit': 1, 'itemLimit': max(1, min(1000, remaining_items)),
                            'requestLimit': capture_request_budget,
                            'delayMs': int(settings['delay_ms']),
                            'resumeCursor': category_state.get('cursor'),
                            'retryOnly': bool(category_state.get('read_retry')),
                            'publicationOrder': state.get('publication_order'),
                            'listDateFrom': state.get('verification_date_from') or state['date_from'],
                            'skipTitleHashes':journal.skipped(category),
                            'deadlineAt':int((time.time() + max(0, deadline-time.monotonic()))*1000),
                        }
                        if category_state.get('read_retry'):
                            scope['itemLimit'] = 1
                        try:
                            remaining_seconds = int(deadline - time.monotonic())
                            if remaining_seconds < 1:
                                error_code = 'time_limit'
                                break
                            if state.get('daily_job'):
                                state['request_reservation'] = {'run_id':run_id, 'limit':capture_request_budget}
                                self._write_time_state(state)
                            result = self.client.call('capture', scope,
                                timeout=max(1, min(180, remaining_seconds)))
                        except PortalError as error:
                            charge_uncertain_reservation(state)
                            error_code = error.code
                            error_stage = error.stage or ('category_candidates'
                                if error.code in {'portal_structure_unrecognized', 'category_not_found',
                                                  'entry_target_not_found'} else 'list_parse')
                            state['error_stage'] = error_stage
                            category_state['reason'] = error.code
                            category_state['stage'] = error_stage
                            category_state['failure_codes'] = list(dict.fromkeys(
                                [*category_state.get('failure_codes', []), error.code]))[:12]
                            self._write_time_state(state)
                            if _category_failure_is_local(error.code):
                                run['exhausted_categories'][category] = error.code
                                _advance_time_category(state, category)
                                error_code = None
                                self._write_time_state(state)
                                self._write_time_progress(run_id, state, None, category)
                                continue
                            break
                        pending_category = category
                        cursor_before = category_state.get('cursor')
                        self._time_receipt_dir.mkdir(parents=True, exist_ok=True)
                        receipt_name = uuid4().hex + '.json'
                        receipt_path = self._time_receipt_dir / receipt_name
                        _write_private_json(receipt_path, result)
                        state['pending_receipt'] = receipt_name
                        state['pending_category'] = pending_category
                        state['pending_cursor'] = cursor_before
                        state.pop('request_reservation', None)
                        request_count = int(result.get('request_count', 0))
                        state['run']['request_count'] += request_count
                        state['totals']['request_count'] += request_count
                        metrics = state.setdefault('request_metrics', {})
                        for key, value in (result.get('request_metrics') or {}).items():
                            if isinstance(value, dict):
                                bucket = metrics.setdefault(key, {})
                                for name, count in value.items():
                                    bucket[name] = bucket.get(name, 0) + int(count)
                            elif isinstance(value, (int, float)):
                                metrics[key] = metrics.get(key, 0) + value
                        self._write_time_state(state)
                        from_receipt = False
                    category_rows = result.get('categories') or []
                    category_result = next((row for row in category_rows
                                            if canonical_portal_category(row.get('category')) == pending_category), None)
                    if not category_result:
                        error_code = result.get('error') or 'category_not_returned'
                        failed_category = state['categories'][pending_category]
                        failed_category['reason'] = error_code
                        failed_category['stage'] = result.get('stage') or 'category_candidates'
                        state['error_stage'] = failed_category['stage']
                        failed_category['failure_codes'] = list(dict.fromkeys(
                            [*failed_category.get('failure_codes', []), error_code]))
                        state['pending_receipt'] = None
                        state['pending_category'] = None
                        state['pending_cursor'] = None
                        try: receipt_path.unlink(missing_ok=True)
                        except (OSError, UnboundLocalError): pass
                        self._write_time_state(state)
                        if _category_failure_is_local(error_code):
                            state['run']['exhausted_categories'][pending_category] = error_code
                            _advance_time_category(state, pending_category)
                            error_code = None
                            self._write_time_state(state)
                            self._write_time_progress(run_id, state, None, active_category)
                            continue
                        break
                    notices = result.get('notices') or []
                    failures = result.get('failures') or []
                    attachment_failures = [item for item in failures
                                           if str(item.get('reason') or '').startswith('attachment')]
                    deferred_failures = [item for item in failures if item.get('reason') in {'request_limit','cancelled'}]
                    body_failures = [item for item in failures if item not in attachment_failures and item not in deferred_failures]
                    detached_failures = 0
                    if journal.public()['incremental_ready'] or state.get('campaign_kind') == 'backfill':
                        for cursor in category_result.get('failed_cursors') or []:
                            reason = cursor.get('reason') or (body_failures[0].get('reason') if body_failures else 'read_failed')
                            detached_failures += int(journal.record_gap(pending_category,{**cursor,'run_id':run_id,
                                'date_from':state['date_from'],'date_to':state['date_to']},reason,event_id=receipt_name))
                        if detached_failures:
                            budget_pending=bool(result.get('request_limit_hit') or result.get('cancelled'))
                            category_result = {**category_result,
                                'complete':bool(category_result.get('list_complete')) and not budget_pending,
                                'next_cursor':category_result.get('next_cursor') if budget_pending else category_result.get('list_next_cursor'),
                                'reason':category_result.get('reason') if budget_pending else category_result.get('enumeration_reason'),
                                'failed_cursors':[]}
                    read_failures = len(body_failures)
                    page_listed = int(category_result.get('item_count', 0))
                    body_read = len(notices)
                    attachments_not_read = sum(max(0, int(item.get('attachment_links_count', 0))
                                                      - int(item.get('attachment_read_count', 0)))
                                               for item in notices)
                    changed = False
                    save_errors = []
                    from documents.asset_policy import MAX_MEDIA_BYTES_PER_RUN
                    media_budget = {'remaining_bytes': MAX_MEDIA_BYTES_PER_RUN}
                    for notice in notices:
                        if cancel.is_set():
                            save_errors.append('cancelled')
                            break
                        if not notice.get('in_scope', True):
                            if state.get('campaign_kind') == 'backfill':
                                continue
                            known_pending=journal.is_pending(pending_category,notice.get('entry_title_sha256'))
                            if not notice.get('overlap_verification') or not (
                                    known_pending or store.notice_for_url(self.target, notice['url'])):
                                continue
                        try:
                            notice['category'] = canonical_portal_category(notice.get('category')) or pending_category
                            if notice['category'] != pending_category:
                                raise ValueError('category_mismatch')
                            notice['url'] = validate_portal_url(notice['url'], self.home / 'private')
                            outcome = self.processing.save_notice(notice, run_id, state['campaign_kind'], media_budget=media_budget) if self.processing else self.save_notice_with_assets(notice, run_id, media_budget=media_budget)
                            journal.resolve(pending_category,notice.get('entry_title_sha256'))
                            state['run'][outcome] += 1
                            state['totals'][outcome] += 1
                            changed |= outcome in {'added', 'updated'}
                            row = store.notice_for_url(self.target, notice['url'])
                            if row:
                                if self.processing:
                                    self.processing.record_attachments(notice,row,run_id,state['campaign_kind'])
                                for index, attachment in enumerate(notice.get('attachments') or []):
                                    try:
                                        changed |= self._save_attachment(row['source_key'], int(attachment.get('source_index',index)), attachment)
                                    except Exception:
                                        if self.processing:
                                            self.processing.record_attachments({**notice,'attachment_failure_links':[
                                                {'url':attachment['url'],'index':int(attachment.get('source_index',index)),
                                                 'reason':'attachment_save_failed','snapshot':self.processing.repo.snapshot(attachment)}]},
                                                row,run_id,state['campaign_kind'])
                                        state['run']['attachment_failures'] += 1
                                        state['totals']['attachment_failures'] += 1
                        except Exception:
                            if not self.processing:
                                read_failures += 1
                                save_errors.append('notice_save_failed')
                            else:
                                state['totals']['store_failures'] = state['totals'].get('store_failures',0)+1
                    if self.processing:
                        self.processing.index(run_id, changed=changed, namespace='backfill' if state['campaign_kind']=='backfill' else 'normal',
                            deadline=time.time()+max(0,deadline-time.monotonic()))
                    elif changed:
                        from retrieval.search import build_index
                        build_index(self.target)
                    else:
                        self.ensure_index()
                    request_reason = 'request_limit' if result.get('request_limit_hit') else None
                    list_reason = category_result.get('reason')
                    page_retry = bool(max(0,read_failures-detached_failures) or category_result.get('unknown_dates')
                                      or category_result.get('unverified_links')
                                      or result.get('cancelled') or save_errors or request_reason
                                      or (not category_result.get('complete')
                                          and (not category_result.get('next_cursor')
                                               or list_reason not in {None,'page_limit','item_limit'})))
                    category_state = state['categories'][pending_category]
                    if category_result.get('diagnostics'):
                        category_state['last_diagnostics'] = category_result['diagnostics']
                    if category_result.get('range_boundary'):
                        category_state['range_boundary'] = category_result['range_boundary']
                    run_stats = state['run']
                    totals = state['totals']
                    run_stats['deferred_read_events'] = run_stats.get('deferred_read_events',0)+len(deferred_failures)
                    totals['deferred_read_events'] = totals.get('deferred_read_events',0)+len(deferred_failures)
                    run_stats['pages_seen'] += int(category_result.get('pages', 0))
                    totals['pages_seen'] += int(category_result.get('pages', 0))
                    run_stats['category_pages'][pending_category] += int(category_result.get('pages', 0))
                    run_stats['listed_count'] += page_listed
                    totals['listed_count'] += page_listed
                    run_stats['category_items'][pending_category] += page_listed
                    run_stats['notices_read'] += body_read
                    totals['notices_read'] += body_read
                    run_stats['read_failures'] += read_failures
                    totals['read_failures'] += read_failures
                    run_stats['attachment_failures'] += len(attachment_failures)
                    totals['attachment_failures'] += len(attachment_failures)
                    run_stats['attachments_not_read'] += attachments_not_read
                    totals['attachments_not_read'] += attachments_not_read
                    category_state['listed_count'] += page_listed
                    category_state['read_count'] += body_read
                    category_state['pages'] += int(category_result.get('pages', 0))
                    category_state['attachments_not_read'] += attachments_not_read
                    category_state['body_failures'] += read_failures
                    category_state['deferred_entries']=int(category_state.get('deferred_entries',0))+int(category_result.get('deferred_entries',0))
                    retry_action = _advance_body_retry(category_state, category_result,
                        failed=bool(read_failures or not category_result.get('pages')
                                    or category_result.get('reason') == 'retry_entry_moved'),
                        blocked=bool(request_reason or save_errors or cancel.is_set()
                                     or (category_state.get('read_retry')
                                         and not category_result.get('pages'))))
                    if retry_action:
                        retry_reason = (body_failures[0].get('reason') if body_failures else None) or 'notice_read_failed'
                        category_state['reason'] = retry_reason if category_state.get('failed_reads') else None
                        category_state['stage'] = ('detail_parse' if retry_reason in {'notice_read_failed',
                            'notice_detail_unrecognized','notice_structure_unrecognized'} else 'detail_read') if category_state['reason'] else None
                        if category_state['reason']:
                            category_state['failure_codes'] = list(dict.fromkeys([
                                *category_state.get('failure_codes', []), retry_reason]))
                        if retry_action == 'retry_wait':
                            run_stats['exhausted_categories'][pending_category] = retry_reason
                            _advance_time_category(state, pending_category)
                        elif category_state.get('complete'):
                            _advance_time_category(state, pending_category)
                        state['pending_receipt'] = state['pending_category'] = state['pending_cursor'] = None
                        receipt_path.unlink(missing_ok=True)
                        self._write_time_state(state)
                        self._write_time_progress(run_id, state, None, active_category)
                        continue
                    if page_retry:
                        if category_result.get('next_cursor'):
                            category_state['cursor'] = category_result['next_cursor']
                        failure_codes = [request_reason] if request_reason else []
                        failure_codes.extend(str(item.get('reason') or 'read_failed') for item in body_failures)
                        failure_codes.extend(save_errors)
                        failure_codes.extend([str(category_result.get('reason'))] if list_reason else [])
                        category_state['reason'] = failure_codes[0] if failure_codes else 'page_incomplete'
                        category_state['stage'] = category_result.get('stage') or 'list_parse'
                        state['error_stage'] = category_state['stage']
                        category_state['failure_codes'] = list(dict.fromkeys(
                            [*category_state.get('failure_codes', []), *failure_codes]))[:12]
                        error_code = category_state['reason']
                        state['pending_receipt'] = None
                        state['pending_category'] = None
                        state['pending_cursor'] = None
                        try: receipt_path.unlink(missing_ok=True)
                        except (OSError, UnboundLocalError): pass
                        self._write_time_state(state)
                        if (not cancel.is_set() and not request_reason
                                and _category_failure_is_local(category_state['reason'])):
                            run_stats['exhausted_categories'][pending_category] = category_state['reason']
                            _advance_time_category(state, pending_category)
                            error_code = None
                            self._write_time_state(state)
                            self._write_time_progress(run_id, state, None, active_category)
                            continue
                        if request_reason and not state.get('daily_job'):
                            _advance_time_category(state, pending_category)
                            self._write_time_state(state)
                        break
                    category_state['reason'] = None
                    category_state['stage'] = None
                    next_cursor = category_result.get('next_cursor')
                    if next_cursor:
                        category_state['cursor'] = next_cursor
                    elif category_result.get('complete'):
                        category_state['cursor'] = None
                        category_state['complete'] = True
                        category_state['reason'] = None
                        _advance_time_category(state, pending_category)
                    else:
                        category_state['reason'] = list_reason or 'coverage_incomplete'
                        error_code = category_state['reason']
                    state['pending_receipt'] = None
                    state['pending_category'] = None
                    state['pending_cursor'] = None
                    try: receipt_path.unlink(missing_ok=True)
                    except (OSError, UnboundLocalError): pass
                    self._write_time_state(state)
                    self._write_time_progress(run_id, state, error_code, active_category)
                    if error_code:
                        break
                    if result.get('request_limit_hit'):
                        error_code = 'request_limit'
                        break
                if not complete and not error_code and status != 'cancelled':
                    error_code = 'coverage_incomplete'
                if complete:
                    state['sweep_complete'] = True
                    journal.import_baseline(state)
                    body_complete = not journal.public()['gaps'] if state['campaign_kind']=='backfill' else journal.public()['body_coverage_complete']
                    state['campaign_complete'] = body_complete
                    error_code = None if body_complete else 'persistent_gaps'
                    journal.finish(state,self._time_summary(state,run_id,
                        complete=body_complete,error_code=error_code,resumable=False))
                    if state['campaign_kind'] == 'initial':
                        store.set_sync_campaign(self.target, initial_from=state['date_from'],
                                                initial_to=state['date_to'], initial_complete=body_complete)
                    elif state['campaign_kind'] == 'incremental':
                        store.set_sync_campaign(self.target, incremental_on=state['date_to'])
                    complete = body_complete
                self._write_time_state(state)
                status = 'complete' if complete else status if status == 'cancelled' else 'incomplete'
            except PortalError as error:
                error_code = error.code
                if state:
                    state['error_stage'] = error.stage
                    self._write_time_state(state)
                status = 'cancelled' if cancel.is_set() else 'failed'
            except Exception:
                error_code = 'sync_failed'
                status = 'cancelled' if cancel.is_set() else 'failed'
        if state and state.get('request_reservation'):
            charge_uncertain_reservation(state)
            self._write_time_state(state)
        if self.processing and error_code and error_code not in {'persistent_gaps','cancelled','request_limit',
                'page_limit','item_limit','run_limit_reached','round_request_limit','round_time_limit','round_segment_limit'}:
            self.processing.record_event(stage='enumeration',reason=error_code,source=state.get('sweep_id',run_id) if state else run_id,
                title='通知更新范围未完成',run_id=run_id,payload={'namespace':checkpoint_kind},event=run_id)
        summary = self._time_summary(state or {}, run_id, complete=complete, error_code=error_code,
                                     resumable=bool(state and not state.get('sweep_complete') and not complete),
                                     active_category=state.get('pending_category') if state else None) if state else {
            'complete': False, 'date_field': 'portal_publication_date', 'error_code': error_code,
            'campaign_kind': 'unknown', 'resumable': False}
        try:
            if state:
                self._write_time_progress(run_id, state, error_code,
                                          state.get('pending_category'))
                status_rows = [{'name': row['category'],
                                'status': 'complete' if row['complete'] else
                                          'failed' if row.get('reason') else 'incomplete',
                                'page_count': row['pages'], 'item_count': row['listed_count'],
                                'error_code': row.get('reason')} for row in self._time_coverage(state)]
                store.update_category_status(self.target, status_rows)
            store.finish_run(self.target, run_id, status, summary)
        except Exception:
            pass
        finally:
            with self._guard:
                if self._active and self._active['id'] == run_id:
                    job = state.get('daily_job') if state else None
                    if job:
                        reason = daily_stop_reason(state)
                        if not reason and state['totals']['request_count'] + TIME_SYNC_REQUEST_RESERVE >= job['request_limit']:
                            reason = 'round_request_limit'
                        if not reason and error_code in {'request_limit','page_limit','item_limit'} and not state['run']['request_count']:
                            reason = 'no_progress'
                        if cancel.is_set():
                            reason = 'cancelled'
                            job['cancel_requested'] = True
                        if state.get('sweep_complete'):
                            job.update(status='finished', stop_reason='persistent_gaps' if not complete else None,
                                       finished_at=time.time())
                        elif reason or error_code not in {'request_limit', 'page_limit', 'item_limit', 'run_limit_reached'}:
                            job.update(status='paused', stop_reason=reason or error_code or 'review_required')
                        else:
                            job.update(status='running', stop_reason=None)
                        self._write_time_state(state)
                    self._active = None
                    if job and job['status'] == 'running' and not self._scheduler_stop.is_set():
                        try:
                            self._begin_time_sync(state['campaign_kind'], date.fromisoformat(state['date_from']),
                                                  date.fromisoformat(state['date_to']), state)
                        except Exception:
                            job.update(status='paused', stop_reason='continuation_failed')
                            self._write_time_state(state)

    def daily_update_state(self, kind='normal'):
        with self._guard:
            state = self._read_time_state(kind) or {}
            job = dict(state.get('daily_job') or {})
            if job:
                unfinished = not state.get('sweep_complete') and not state.get('campaign_complete')
                limit_reason = resume_limit_reason(state) if unfinished else None
                if job['status'] == 'running' and not self._active:
                    job.update(status='paused', stop_reason='process_stopped')
                if limit_reason and not self._active:
                    job.update(status='stopped', stop_reason=limit_reason)
                job.update(sweep_id=state.get('sweep_id'), run_id=state.get('run_id'),
                           campaign_kind=state.get('campaign_kind'),date_from=state.get('date_from'),date_to=state.get('date_to'),
                           segments=len(state.get('run_chain', [])), totals=state.get('totals', {}),
                           elapsed_seconds=round(max(0, (job.get('finished_at') or time.time())-job['started_at']), 1),
                           categories=self._time_coverage(state), metrics=state.get('request_metrics', {}),
                           reserved_requests=(state.get('request_reservation') or {}).get('limit',0),
                           request_count_is_upper_bound=bool(state.get('request_count_is_upper_bound')),
                           uncertain_request_allowance=state.get('uncertain_request_allowance',0),
                           sweep_complete=bool(state.get('sweep_complete')),
                           resumable=unfinished and not limit_reason and not self._active,
                           restart_required=bool(unfinished and limit_reason))
            pending_path = self.home / 'private' / 'source-verification-pending.json'
            pending = json.loads(pending_path.read_text('utf-8')) if pending_path.exists() else {}
            items = pending.get('items') or []
            if isinstance(items, dict): items = list(items.values())
            return {'job': job or None, 'source_pending': [
                {key: row.get(key) for key in ('document_id', 'category', 'reason')} for row in items],
                'last_success_at': self.sync_journal.read().get('last_success_at')}

    def _write_time_progress(self, run_id: str, state: dict, error_code: str | None,
                             active_category: str | None) -> None:
        summary = self._time_summary(state, run_id, complete=False, error_code=error_code,
                                     resumable=True, active_category=active_category)
        store.update_run_progress(self.target, run_id, summary)

    def cancel_sync(self):
        with self._guard:
            active = self._active
            if not active:
                return {'cancelling': False}
            if active.get('mode') in {'time_initial', 'time_incremental', 'time_backfill'}:
                state = self._read_time_state('backfill' if active['mode'] == 'time_backfill' else 'normal')
                if state and state.get('run_id') == active['id'] and state.get('daily_job') and not state.get('sweep_complete'):
                    state['daily_job'].update(cancel_requested=True, status='paused', stop_reason='cancelled')
                    self._write_time_state(state)
            active['cancel'].set()
        try:
            self.client.call('cancel', timeout=3)
        except PortalError:
            pass
        return {'cancelling': True, 'run_id': active['id']}

    def _run(self, run_id, mode, start, end, keyword, cancel, timeout=900, limits=None, trigger=None):
        settings = store.get_settings(self.target)
        if limits:
            settings.update(limits)
        summary = {'date_field': 'portal_publication_date', 'date_from': start.isoformat(), 'date_to': end.isoformat(),
                   'page_limit': int(settings['page_limit']), 'item_limit': int(settings['item_limit']),
                   'request_limit': int(settings['request_limit']), 'complete': False, 'categories': [],
                   'listed_count': 0, 'notices_read': 0, 'read_failures': 0, 'attachment_failures': 0,
                   'pages_seen': 0, 'added': 0, 'updated': 0, 'unchanged': 0, 'request_count': 0}
        if trigger in {'explicit_freshness_policy', 'native_model_tool_call', 'explicit_summary_policy'}:
            summary['portal_sync_trigger'] = trigger
            summary['native_model_tool_call_count'] = int(trigger == 'native_model_tool_call')
            summary['policy_forced_call_count'] = int(trigger in {'explicit_freshness_policy', 'explicit_summary_policy'})
        status = 'failed'
        try:
            portal = self.client.call('status', timeout=30)
            if not portal.get('connected'):
                raise PortalError(portal.get('reason') or 'login_required')
            selected_categories = (list(PORTAL_CATEGORIES)
                                   if mode in {'query', 'summary'} else settings['categories'])
            scope = {'dateFrom': start.isoformat(), 'dateTo': end.isoformat(),
                     'publicationOrder': TIME_SYNC_PUBLICATION_ORDER,
                     'categories': selected_categories, 'pageLimit': settings['page_limit'],
                     'itemLimit': settings['item_limit'], 'requestLimit': settings['request_limit'],
                     'delayMs': settings['delay_ms']}
            result = self.client.call('capture', scope, timeout=timeout)
            summary['categories'] = result.get('categories', [])
            summary['pages_seen'] = sum(int(x.get('pages', 0)) for x in summary['categories'])
            summary['listed_count'] = int(result.get('listed_count', 0))
            summary['notices_read'] = len(result.get('notices', []))
            summary['read_failures'] = len(result.get('failures', []))
            summary['request_count'] = int(result.get('request_count', 0))
            summary['request_limit'] = int(result.get('request_limit', settings['request_limit']))
            changed = False
            keywords = keyword if isinstance(keyword, list) else ([keyword] if isinstance(keyword, str) and keyword else [])
            matched_notices = [notice for notice in result.get('notices', [])
                               if notice.get('in_scope', True) and matches_local_scope(notice, keywords)]
            summary['matched_count'] = len(matched_notices)
            from documents.asset_policy import MAX_MEDIA_BYTES_PER_RUN
            media_budget = {'remaining_bytes': MAX_MEDIA_BYTES_PER_RUN}
            for notice in matched_notices:
                if cancel.is_set():
                    break
                notice['url'] = validate_portal_url(notice['url'], self.home / 'private')
                if not notice.get('category'):
                    summary['read_failures'] += 1
                    continue
                try:
                    outcome = self.save_notice_with_assets(notice, run_id, media_budget=media_budget)
                    summary[outcome] += 1
                    changed |= outcome in {'added', 'updated'}
                    document_id = self._document_id(notice['url'])
                    document = store.get_notice(self.target, document_id) if document_id > 0 else None
                    if document:
                        source_key = document['source_key']
                        for index, attachment in enumerate(notice.get('attachments', [])):
                            try:
                                updated = self._save_attachment(source_key, index, attachment)
                                changed |= updated
                            except Exception:
                                summary['attachment_failures'] += 1
                except Exception:
                    summary['read_failures'] += 1
            if changed:
                from retrieval.search import build_index
                build_index(self.target)
            summary['complete'] = bool(result.get('complete')) and summary['read_failures'] == 0 and summary['attachment_failures'] == 0 and not cancel.is_set()
            status = 'cancelled' if cancel.is_set() else 'complete' if summary['complete'] else 'incomplete'
            if result.get('request_limit_hit'):
                summary['error_code'] = 'request_limit'
            elif not summary['complete']:
                summary['error_code'] = 'coverage_incomplete'
        except PortalError as error:
            if error.code == 'collector_unavailable':
                try: self.client.call('cancel', timeout=3)
                except PortalError: pass
            summary['error_code'] = error.code
            status = 'cancelled' if cancel.is_set() else 'failed'
        except Exception:
            try: self.client.call('cancel', timeout=3)
            except PortalError: pass
            summary['error_code'] = 'sync_failed'
            status = 'cancelled' if cancel.is_set() else 'failed'
        finally:
            try:
                status_rows = [
                    {'name': row.get('category', ''), 'status': 'complete' if row.get('complete') else 'incomplete',
                     'page_count': row.get('pages', 0), 'item_count': row.get('item_count', 0),
                     'error_code': row.get('reason')}
                    for row in summary['categories'] if row.get('category')
                ]
                if not status_rows:
                    status_rows = [{'name': category, 'status': 'failed',
                                    'error_code': summary.get('error_code') or 'sync_failed'}
                                   for category in settings['categories']]
                store.update_category_status(self.target, status_rows)
                store.finish_run(self.target, run_id, status, summary)
            except Exception:
                pass
            with self._guard:
                if self._active and self._active['id'] == run_id:
                    self._active = None

    def sync_for_query(self, query: str, *, trigger='native_model_tool_call') -> dict:
        """Bounded synchronous portal lookup used by the LangGraph tool path."""
        from security.portal_security import query_scope
        scope = query_scope(query)
        settings = store.get_settings(self.target)
        with self._guard:
            if self._active:
                return {'status': 'busy', 'reason': 'sync_already_running', 'complete': False,
                        'date_field': scope['date_field'], 'date_from': scope['date_from'], 'date_to': scope['date_to']}
            run_id = uuid4().hex
            categories = list(PORTAL_CATEGORIES)
            store.start_run(self.target, run_id, 'query', categories, scope['date_from'], scope['date_to'])
            cancel = threading.Event()
            self._active = {'id': run_id, 'mode': 'query', 'cancel': cancel,
                            'started_at': datetime.now(timezone.utc).isoformat()}
        # Keep a single turn bounded; limits are visible in the saved run if reached.
        try:
            self._run(run_id, 'query', date.fromisoformat(scope['date_from']),
                      date.fromisoformat(scope['date_to']), scope['keywords'], cancel, timeout=75,
                      limits={'request_limit': min(settings['request_limit'], 120),
                              'item_limit': min(settings['item_limit'], 50),
                              'page_limit': min(settings['page_limit'], 10)}, trigger=trigger)
        except Exception:
            pass
        finally:
            row = store.get_run(self.target, run_id) or {}
        coverage = row.get('coverage') or {}
        return {'status': row.get('status', 'failed'), 'complete': bool(coverage.get('complete')),
                'run_id': run_id, 'date_field': coverage.get('date_field', scope['date_field']),
                'date_from': coverage.get('date_from', scope['date_from']), 'date_to': coverage.get('date_to', scope['date_to']),
                'categories': coverage.get('categories', []), 'listed_count': coverage.get('listed_count', row.get('notices_seen', 0)),
                'read_count': row.get('notices_read', 0), 'added': row.get('added', 0),
                'updated': row.get('updated', 0), 'unchanged': row.get('unchanged', 0),
                'matched_count': coverage.get('matched_count', row.get('notices_read', 0)),
                'read_failures': row.get('failures', 0), 'request_count': row.get('request_count', 0),
                'request_limit': row.get('request_limit', settings['request_limit']),
                'portal_sync_trigger': coverage.get('portal_sync_trigger'),
                'native_model_tool_call_count': coverage.get('native_model_tool_call_count', 0),
                'policy_forced_call_count': coverage.get('policy_forced_call_count', 0),
                'error_code': row.get('error_code')}

    def sync_for_summary(self, start: date, end: date, *, trigger='explicit_summary_policy') -> dict:
        """Enumerate and read the full configured page/item scope before any top-K retrieval."""
        settings = store.get_settings(self.target)
        categories = list(PORTAL_CATEGORIES)
        with self._guard:
            if self._active:
                return {'status': 'busy', 'complete': False, 'error_code': 'sync_already_running',
                        'date_from': start.isoformat(), 'date_to': end.isoformat(), 'categories': []}
            run_id = uuid4().hex
            store.start_run(self.target, run_id, 'summary', categories, start.isoformat(), end.isoformat())
            cancel = threading.Event()
            self._active = {'id': run_id, 'mode': 'summary', 'cancel': cancel,
                            'started_at': datetime.now(timezone.utc).isoformat()}
        try:
            self._run(run_id, 'summary', start, end, None, cancel, timeout=480, trigger=trigger)
        except Exception:
            pass
        row = store.get_run(self.target, run_id) or {}
        coverage = row.get('coverage') or {}
        return {'status': row.get('status', 'failed'), 'complete': bool(coverage.get('complete')),
                'run_id': run_id, 'date_field': coverage.get('date_field', 'portal_publication_date'),
                'date_from': coverage.get('date_from', start.isoformat()), 'date_to': coverage.get('date_to', end.isoformat()),
                'categories': coverage.get('categories', []), 'listed_count': coverage.get('listed_count', row.get('notices_seen', 0)),
                'read_count': row.get('notices_read', 0), 'added': row.get('added', 0),
                'updated': row.get('updated', 0), 'unchanged': row.get('unchanged', 0),
                'read_failures': row.get('failures', 0), 'request_count': row.get('request_count', 0),
                'request_limit': row.get('request_limit', settings['request_limit']),
                'portal_sync_trigger': coverage.get('portal_sync_trigger'),
                'native_model_tool_call_count': coverage.get('native_model_tool_call_count', 0),
                'policy_forced_call_count': coverage.get('policy_forced_call_count', 0),
                'error_code': row.get('error_code')}

    def _document_id(self, url):
        safe = validate_portal_url(url, self.home / 'private')
        row = store.notice_for_url(self.target, safe)
        return int(row['document_id']) if row else -1

    def _save_attachment(self, source_key: str, index: int, attachment: dict) -> bool:
        from persistence import asset_store
        if asset_store.available(self.target):
            with closing(store.connect(self.target)) as connection:
                parent = connection.execute('SELECT document_id FROM p33_notices WHERE source_key=?', (source_key,)).fetchone()
            if not parent: raise ValueError('asset_parent_unavailable')
            url = validate_portal_url(attachment.get('source_url') or attachment['url'], self.home / 'private')
            name = str(attachment.get('filename') or '通知附件.pdf')[:180]
            asset = asset_store.register(self.target, parent['document_id'], name, 'pdf', source_url=url,
                                        slot='url:' + sha256(url.encode()).hexdigest())
            result = self.assets.import_bytes(parent['document_id'], name, b64decode(attachment.get('bytes') or '', validate=True), asset_id=asset['id'])
            return not result['reused']
        from ingestion.file_import import FileImportService
        from ingestion.file_update import FileUpdateService
        from documents.pdf_documents import document_pages

        url = validate_portal_url(attachment['url'], self.home / 'private')
        name = str(attachment.get('filename') or 'portal.pdf')[:180]
        raw = b64decode(attachment.get('bytes') or '', validate=True)
        if not raw.startswith(b'%PDF') or len(raw) > 5 * 1024 * 1024:
            raise ValueError('attachment_invalid')
        digest = sha256(raw).hexdigest()
        old = store.find_attachment(self.target, source_key, url)
        if old and old['file_sha256'] == digest:
            return False
        if old:
            updater = FileUpdateService(self.target)
            preview = updater.preview(int(old['document_id']), name, raw)
            if preview.get('status') == 'unchanged':
                document_id = int(old['document_id'])
            else:
                document_id = int(updater.confirm(preview['preview']['preview_id'])['document_id'])
        else:
            importer = FileImportService(self.target)
            preview = importer.preview(name, raw)
            document_id = int(importer.confirm(preview['preview_id'])['document_id'])
        document = storage.get_document(self.target, document_id)
        pages = document_pages(document)
        page_count = len(pages or [])
        if not 1 <= page_count <= 50:
            raise ValueError('attachment_page_count')
        store.add_attachment(self.target, source_key, index, document_id, url, name, digest, page_count)
        return True

