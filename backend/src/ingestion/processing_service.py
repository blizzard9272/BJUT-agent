"""Issue projections and single-item recovery through the existing collector."""
from copy import deepcopy
from datetime import date
import json
import threading
import time
from uuid import uuid4
from hashlib import sha256

from persistence.processing_store import ProcessingStore, classification, identity, now
from integrations.portal_client import PortalError
from persistence import portal_store as store
from ingestion.sync_journal import restriction_confirmed


CAPTURE_FAILURE_CODES = {
    'entry_locator_stale_or_ambiguous','entry_target_not_found','retry_entry_moved','gap_identity_ambiguous',
    'resume_cursor_invalid','category_not_found','portal_structure_unrecognized','list_structure_unrecognized',
    'notice_detail_identity_unconfirmed','notice_detail_ambiguous','notice_detail_unrecognized','notice_read_failed',
    'notice_structure_unrecognized','detail_title_mismatch','detail_scan_limited','read_failed',
    'unverified_destination_blocked','external_destination_blocked','destination_scope_denied',
    'destination_address_unsafe','destination_unverified','destination_dns_changed',
    'navigation_timeout','navigation_failed','destination_connect_failed','proxy_connection_failed',
    'proxy_tunnel_failed','proxy_authentication_failed','tls_certificate_invalid','dns_resolution_failed',
    'browser_disconnected','browser_closed','login_required','portal_access_not_confirmed',
    'request_limit','cancelled',
}


def recovery_stage(code):
    if code in {'request_limit','cancelled'}:return 'request_budget'
    if code in {'entry_locator_stale_or_ambiguous','entry_target_not_found','retry_entry_moved',
                'gap_identity_ambiguous','resume_cursor_invalid','category_not_found',
                'portal_structure_unrecognized','list_structure_unrecognized'}:return 'source_relocation'
    if code in {'browser_disconnected','browser_closed','login_required','portal_access_not_confirmed',
                'destination_connect_failed','proxy_connection_failed','proxy_tunnel_failed',
                'proxy_authentication_failed','tls_certificate_invalid','dns_resolution_failed'}:return 'portal_connection'
    return 'body_read'


def capture_read_evidence(capture,category,title_hash):
    """Whitelisted metadata only; a missing body must retain its specific cause."""
    notices=capture.get('notices') or []
    categories=capture.get('categories') or []
    row=next((r for r in categories if isinstance(r,dict) and r.get('category')==category),{})
    failures=[r.get('reason') for r in capture.get('failures') or [] if isinstance(r,dict)]
    codes=list(dict.fromkeys(code for code in failures if code in CAPTURE_FAILURE_CODES))
    category_reason=row.get('reason') if row.get('reason') in CAPTURE_FAILURE_CODES else None
    code=next(iter(codes),None) or category_reason
    if not code and capture.get('cancelled'):code='cancelled'
    if not code and capture.get('request_limit_hit'):code='request_limit'
    code=code or 'processing_source_identity_unconfirmed'
    matched=isinstance(notices,list) and len(notices)==1 and isinstance(notices[0],dict) and notices[0].get('entry_title_sha256')==title_hash
    restrictions=[{key:r['restriction_evidence'].get(key) for key in ('entry_title_sha256','decision','reason','policy_sha256','destination_sha256','destination_kind','destination_label')}
        for r in capture.get('failures') or [] if isinstance(r,dict) and not matched
        and restriction_confirmed(r.get('restriction_evidence'),title_hash)]
    for restriction in restrictions:
        restriction['destination_kind']='external' if restriction.get('destination_kind')=='external' else 'other'
        restriction['destination_label']='微信公众号' if restriction.get('destination_label')=='微信公众号' else None
    titles=[r['title'] for r in capture.get('failures') or [] if isinstance(r,dict)
        and isinstance(r.get('title'),str) and sha256(r['title'].encode()).hexdigest()==title_hash]
    return {'code':code,'stage':recovery_stage(code),'identity_confirmed':matched,
        'restriction_evidence':restrictions[0] if len(restrictions)==1 else None,
        'entry_title':titles[0] if len(titles)==1 else None,
        'capture':{'returned_notices':len(notices) if isinstance(notices,list) else 0,
            'failure_codes':codes,'category_reason':category_reason,
            'request_limit_hit':bool(capture.get('request_limit_hit')),'cancelled':bool(capture.get('cancelled'))}}


class ProcessingManager:
    def __init__(self, service):
        self.service=service;self.repo=ProcessingStore(service.target,service.home)

    def ready(self):
        self.repo.ready()

    def record_event(self,**value):
        """Keep a local failure envelope even when PostgreSQL is unavailable."""
        key=value.get('issue_id') or identity(value['stage'],value['source'],value.get('fingerprint'))
        try:return self.repo.record(**value)
        except Exception:
            from ingestion.p33_service import _write_private_json
            _write_private_json(self.service.home/'private'/'processing-pending'/(key+'.json'),value)
            return key

    def journals(self):
        return [('normal',self.service.sync_journal),('backfill',self.service.historical_journal)]

    def all_rows(self):
        self.ready()
        native={r['id']:r for r in self.repo.rows()}
        folder=self.service.home/'private'/'processing-pending'
        for path in folder.glob('*.json') if folder.exists() else []:
            value=json.loads(path.read_text('utf-8'));key=path.stem
            if key in native:continue
            native[key]={'id':key,'group_name':'ingestion' if value['stage'] in {'store','keyword','vector'} else 'collection',
                'stage':value['stage'],'reason':value['reason'],'state':'pending','revision':0,
                'title':value.get('title') or '本机持久失败记录','category':value.get('category'),
                'document_id':value.get('document_id'),'document_fingerprint':value.get('fingerprint'),
                'run_id':value.get('run_id'),'first_seen_at':None,'last_seen_at':None,'payload':value.get('payload',{})}
        for namespace,journal in self.journals():
            raw=journal.read()
            checkpoint=self.service._read_time_state(namespace) or {}
            for gap in raw.get('gaps',{}).values():
                key=identity('gap',namespace,gap['gap_id'])
                existing=native.get(key)
                # The journal owns gap resolution, not a copied database flag.
                state='resolved' if gap['state']=='resolved' else 'running' if existing and existing['state']=='running' else 'pending'
                if state=='pending' and gap.get('restriction_confirmed'):
                    state='manual'
                native[key]={**(existing or {}),'id':key,'group_name':'collection','stage':'read',
                    'reason':gap['reason'],'state':state,'revision':existing['revision'] if existing else 0,
                    'title':(gap.get('cursor') or {}).get('entry_title') or (existing or {}).get('title') or '未读取条目 · '+gap['entry_title_sha256'][:8],'category':gap['category'],
                    'run_id':(existing or {}).get('run_id') or (gap.get('cursor') or {}).get('run_id'),
                    'document_id':None,'document_fingerprint':None,
                    'first_seen_at':(existing or {}).get('first_seen_at') or gap.get('updated_at'),
                    'last_seen_at':gap.get('updated_at'),
                    'payload':{'namespace':namespace,'gap_id':gap['gap_id'],'cursor':gap.get('cursor'),
                        'restriction_confirmed':gap.get('restriction_confirmed',False),
                        'date_from':(gap.get('cursor') or {}).get('date_from') or (raw.get('baseline') or {}).get('date_from') or checkpoint.get('date_from'),
                        'date_to':(gap.get('cursor') or {}).get('date_to') or (raw.get('baseline') or {}).get('date_to') or checkpoint.get('date_to')}}
        path=self.service.home/'private'/'source-verification-pending.json'
        if path.exists():
            pending=json.loads(path.read_text('utf-8')).get('items') or []
            for row in pending.values() if isinstance(pending,dict) else pending:
                key=identity('source-pending',row.get('document_id'))
                native[key]={'id':key,'group_name':'collection','stage':'source','reason':'source_not_observed',
                    'state':'pending','revision':0,'title':f"资料 ID{row.get('document_id')} · 来源待核对",
                    'category':row.get('category'),'document_id':row.get('document_id'),'document_fingerprint':None,
                    'run_id':None,'first_seen_at':None,'last_seen_at':None,'payload':{}}
        return sorted(native.values(),key=lambda r:(r['last_seen_at'] or '',r['id']),reverse=True)

    @staticmethod
    def public(row):
        result={k:row.get(k) for k in ['id','group_name','stage','reason','state','revision','title','category',
            'document_id','run_id','first_seen_at','last_seen_at','resolved_at']}
        result.update(classification(row['reason'],row['stage'],confirmed=row.get('payload',{}).get('restriction_confirmed',False)))
        if row['stage']=='enumeration' and row['reason'] in {'login_required','browser_disconnected','browser_closed','collector_unavailable'}:
            result.update(type='连接中断',status='更新中断',action=None,update_required=True,
                explanation='上次更新因连接中断而停止。返回通知更新连接门户，再继续或重新更新；已收录内容保留。')
        if (row['reason']=='unverified_destination_blocked' and not row.get('payload',{}).get('restriction_confirmed')
                and len(str((row.get('payload',{}).get('cursor') or {}).get('entry_title_sha256','')))==64):
            result.update(action='核验并读取一次',verification_required=True,
                explanation='尚未确认拦截目的地。只有明确确认后，才在原许可内重新定位并读取一次；不增加许可，再次受阻即停止。')
        if row['stage']=='attachment' and row.get('payload',{}).get('attachment_url'):
            result.update(action='恢复这个附件',explanation='核验当前正文版本与附件来源，仅重试这个PDF附件。')
        if row['state']=='resolved':result.update(status='已恢复',tone='success',action=None)
        elif row['state']=='running':result.update(status='恢复中',action=None)
        elif row['state']=='manual':result.update(status='需人工查看',tone='neutral',action=None,manual_required=True,
            destination_label=(row.get('payload',{}).get('cursor') or {}).get('restriction_evidence',{}).get('destination_label'))
        result['scope']=row.get('payload',{}).get('namespace','normal')
        cursor=row.get('payload',{}).get('cursor') or {}
        if cursor:
            result['source_identity']=str(cursor.get('entry_title_sha256',''))[:12]
            result['locator']=f"原列表第{cursor.get('page_number',1)}页 · 第{int(cursor.get('offset',0))+1}项；执行前重新核验身份"
        result['impact']=({'store':'尚未保存；已有旧版如有则保留','keyword':'已保存，关键词索引需核对／恢复',
            'vector':'关键词可用，语义召回降级','attachment':'正文与附件覆盖分别核对',
            'source':'已存资料保留，来源未确认','read':'正文尚未读取'}).get(row['stage'],'更新范围尚未完整')
        return result

    def listing(self,group=None,state='pending',q='',run_id=None,scope=None):
        rows=self.all_rows()
        rows=[r for r in rows if (not group or r['group_name']==group)
              and (not run_id or r.get('run_id')==run_id)
              and (not scope or r.get('payload',{}).get('namespace','normal')==scope)
              and (not q or q.casefold() in (r['title']+' '+str(r.get('category') or '')).casefold())]
        summary={'pending':0,'recoverable':0,'review':0,'manual':0,'attachments':0,'store':0,'keyword':0,'vector':0}
        for row in rows:
            if row['state']=='resolved':continue
            if row['state']=='manual':
                summary['manual']+=1
                continue
            summary['pending']+=1
            action=self.public(row)['action']
            summary['recoverable' if action else 'review']+=1
            key='attachments' if row['stage']=='attachment' else row['stage']
            if key in {'attachments','store','keyword','vector'}:summary[key]+=1
        selected=[self.public(r) for r in rows if (state=='all' or r['state']==state or (state=='pending' and r['state']=='running'))
                  ]
        return {'items':selected,'total':len(selected),'summary':summary}

    def detail(self,key):
        row=next((r for r in self.all_rows() if r['id']==key),None)
        if not row:raise ValueError('processing_issue_unavailable')
        return {**self.public(row),'attempts':self.repo.attempts(key)}

    def save_notice(self,notice,run_id,namespace='normal',*,media_budget=None):
        namespace='backfill' if namespace=='backfill' else 'normal'
        try:
            return self.service.save_notice_with_assets(notice,run_id,media_budget=media_budget)
        except Exception:
            digest=self.repo.snapshot(notice)
            try:prior=store.notice_for_url(self.service.target,notice['url'])
            except Exception:prior=None
            fingerprint=None
            if prior:
                from persistence.storage import get_document
                try:fingerprint=get_document(self.service.target,prior['document_id'])['content_fingerprint']
                except Exception:fingerprint=None
            self.record_event(stage='store',reason='notice_save_failed',source=notice['url'],title=notice['title'],
                category=notice['category'],document_id=prior['document_id'] if prior else None,
                fingerprint=fingerprint,run_id=run_id,payload={'snapshot':digest,'namespace':namespace},event=run_id)
            raise

    def index(self,run_id,*,changed,namespace='normal',deadline=None):
        from retrieval.search import build_index, load_snapshot
        try:
            result=build_index(self.service.target) if changed else self.service.ensure_index()
            state,documents,rows,_=load_snapshot(self.service.target)
            self.repo.resolve_catalogue_stage('keyword',state['checksum'])
        except Exception:
            self.record_event(stage='keyword',reason='keyword_index_failed',source='personal-catalogue',
                title='个人资料域关键词索引',run_id=run_id,payload={'namespace':namespace},event=run_id)
            return {'keyword':'failed','vector':'not_attempted'}
        from retrieval.evidence_retrieval import configuration
        if configuration(self.service.target):
            from retrieval.index_maintenance import status
            dense = status(self.service.target)
            if dense['status'] == 'ready':
                self.repo.resolve_catalogue_stage('vector', state['checksum'])
                return {'keyword': 'ready', 'vector': 'ready'}
            reason = dense.get('reason') or 'dense_index_not_ready'
            self.record_event(stage='vector', reason=reason, source='personal-catalogue',
                fingerprint=state['checksum'], title='个人资料域本地语义索引', run_id=run_id,
                payload={'namespace': namespace}, event=run_id)
            return {'keyword': 'ready', 'vector': 'degraded', 'reason': reason}
        from agent.rag_steps import current_step
        outer=current_step.get()
        token=current_step.set({'deadline':min(time.time()+120,deadline or float('inf'),(outer or {}).get('deadline',float('inf'))),
            'request_id':run_id,'attempt':1})
        try:
            from retrieval.hybrid_search import prepare_index
            from integrations.local_retrieval import namespace as vector_namespace
            from contextlib import closing
            with closing(store.connect(self.service.target)) as c:
                row=c.execute('SELECT status,source_checksum FROM embedding_index_state WHERE namespace=?',(vector_namespace(),)).fetchone()
            if not row or row['status']!='ready' or row['source_checksum']!=state['checksum']:
                prepare_index(self.service.target)
            self.repo.resolve_catalogue_stage('vector',state['checksum'])
            return {'keyword':'ready','vector':'ready'}
        except Exception:
            self.record_event(stage='vector',reason='local_embedding_unavailable',source='personal-catalogue',
                fingerprint=state['checksum'],title='个人资料域本地语义索引',run_id=run_id,
                payload={'namespace':namespace},event=run_id)
            return {'keyword':'ready','vector':'degraded'}
        finally:
            current_step.reset(token)

    def record_attachments(self,notice,parent,run_id,namespace):
        from persistence.storage import get_document
        document=get_document(self.service.target,parent['document_id'])
        failures=notice.get('attachment_failure_links') or []
        for failure in failures:
            self.record_event(stage='attachment',reason=failure['reason'],source=(parent['source_key'],failure['url']),
                title=notice['title']+' · PDF附件',category=notice['category'],document_id=parent['document_id'],
                fingerprint=document['content_fingerprint'],run_id=run_id,
                payload={'attachment_url':failure['url'],'attachment_index':failure['index'],
                    'source_key':parent['source_key'],'snapshot':failure.get('snapshot'),'namespace':'backfill' if namespace=='backfill' else 'normal'},event=run_id)
        uncovered=max(0,int(notice.get('attachment_links_count',0))-int(notice.get('attachment_read_count',0))-len(failures))
        if uncovered:
            self.record_event(stage='attachment',reason='attachment_format_not_covered',source=(parent['source_key'],'unsupported'),
                title=notice['title']+' · 未覆盖的图片或附件',category=notice['category'],document_id=parent['document_id'],
                fingerprint=document['content_fingerprint'],run_id=run_id,
                payload={'namespace':'backfill' if namespace=='backfill' else 'normal','uncovered_count':uncovered},event=run_id)

    def start_recovery(self,key,revision,request_id,verify_unconfirmed=False):
        s=self.service
        with s._guard:
            old=self.repo.request(request_id)
            if old:
                if old['issue_id']!=key or old['action']!='recover':raise ValueError('recovery_request_conflict')
                return {**old,'reused':True}
            if s._active:raise ValueError('sync_already_running')
            row=next((r for r in self.all_rows() if r['id']==key),None)
            if not row or row['revision']!=revision:raise ValueError('processing_issue_changed')
            if self.public(row).get('verification_required') and not verify_unconfirmed:
                raise ValueError('processing_verification_required')
            if not self.public(row)['action']:raise ValueError('processing_recovery_not_allowed')
            if row['stage'] in {'store','vector','attachment'} and row.get('document_id'):
                self.check_version(row)
            if not self.repo.get(key):
                self.repo.record(stage=row['stage'],reason=row['reason'],source=key,title=row['title'],
                    category=row.get('category'),payload=row['payload'],issue_id=key,event='projection',
                    document_id=row.get('document_id'),fingerprint=row.get('document_fingerprint'),run_id=row.get('run_id'))
                revision=self.repo.get(key)['revision']
            self.repo.claim(key,revision,request_id)
            cancel=threading.Event()
            s._active={'id':request_id,'mode':'recovery','cancel':cancel,'started_at':now()}
            thread=threading.Thread(target=self._recover,args=(deepcopy(row),request_id,cancel),daemon=True)
            thread.start()
            return {'request_id':request_id,'issue_id':key,'status':'running','reused':False}

    def check_version(self,row):
        from persistence.storage import get_document
        if row.get('document_id'):
            doc=get_document(self.service.target,row['document_id'])
            if not doc or not doc['enabled'] or doc['content_fingerprint']!=row.get('document_fingerprint'):
                raise ValueError('processing_source_changed')

    def verify_keyword(self,document_id=None):
        from retrieval.search import load_snapshot, tokens
        from rank_bm25 import BM25Plus
        state,documents,rows,_=load_snapshot(self.service.target)
        selected=[r for r in rows if document_id is None or r['document_id']==document_id]
        if not selected:raise ValueError('processing_index_probe_failed')
        query=tokens(documents[selected[0]['document_id']]['title'])
        if not query:query=json.loads(selected[0]['tokens_json'])[:6]
        scores=BM25Plus([json.loads(r['tokens_json']) for r in rows]).get_scores(query)
        if not any(scores[i]>0 and (document_id is None or r['document_id']==document_id) for i,r in enumerate(rows)):
            raise ValueError('processing_index_probe_failed')
        return {'keyword_probe':'current_version_matched','document_id':document_id}

    def _recover(self,row,request_id,cancel):
        s=self.service;success=False;result={};doc_id=row.get('document_id')
        from agent.rag_steps import current_step
        deadline_token=current_step.set({'deadline':time.time()+180,'request_id':request_id,'attempt':1})
        try:
            if cancel.is_set():raise ValueError('cancelled')
            payload=row.get('payload',{})
            if row['stage']=='read':
                cursor=payload.get('cursor') or {}
                if not cursor.get('entry_title_sha256'):raise ValueError('processing_source_identity_missing')
                try:
                    start=date.fromisoformat(payload['date_from']);end=date.fromisoformat(payload['date_to'])
                    if start>end:raise ValueError()
                except (KeyError,TypeError,ValueError):raise ValueError('processing_source_identity_missing') from None
                deadline=time.time()+120
                capture=s.client.call('capture',{'categories':[row['category']],
                    'dateFrom':payload['date_from'],'dateTo':payload['date_to'],
                    'listDateFrom':payload['date_from'],'pageLimit':1,'itemLimit':1,'requestLimit':200,'delayMs':1000,
                    'resumeCursor':cursor,'retryOnly':True,'publicationOrder':'desc','deadlineAt':int(deadline*1000)},timeout=125)
                result['request_count']=int(capture.get('request_count',200))
                evidence=capture_read_evidence(capture,row['category'],cursor['entry_title_sha256'])
                result.update(stage=evidence['stage'],capture=evidence['capture'])
                if evidence['restriction_evidence']:
                    restriction=evidence['restriction_evidence']
                    journal=s.historical_journal if payload.get('namespace')=='backfill' else s.sync_journal
                    journal.record_gap(row['category'],{**cursor,'restriction_evidence':restriction,
                        'date_from':payload['date_from'],'date_to':payload['date_to'],
                        **({'entry_title':evidence['entry_title']} if evidence['entry_title'] else {})},restriction['reason'],legacy=True,event_id=request_id)
                    result['restriction_confirmed']=True
                    result['destination_label']=restriction.get('destination_label')
                notices=capture.get('notices') or []
                if not evidence['identity_confirmed']:
                    raise ValueError(evidence['code'])
                notice=notices[0]
                if notice['category']!=row['category']:raise ValueError('category_mismatch')
                if not notice.get('in_scope',True):raise ValueError('processing_notice_outside_requested_dates')
                from security.portal_security import validate_portal_url
                notice['url']=validate_portal_url(notice['url'],s.home/'private')
                if cancel.is_set():raise ValueError('cancelled')
                outcome=self.save_notice(notice,request_id,payload.get('namespace','normal'))
                stored=store.notice_for_url(s.target,notice['url']);doc_id=stored['document_id']
                saved=store.get_notice(s.target,doc_id)
                if saved['body']!=notice['body'].strip() or saved['title']!=notice['title'].strip():
                    raise ValueError('processing_source_identity_unconfirmed')
                self.record_attachments(notice,stored,request_id,payload.get('namespace','normal'))
                for index,attachment in enumerate(notice.get('attachments') or []):
                    try:s._save_attachment(stored['source_key'],int(attachment.get('source_index',index)),attachment)
                    except Exception:
                        self.record_attachments({**notice,'attachment_failure_links':[{'url':attachment['url'],
                            'index':int(attachment.get('source_index',index)),'reason':'attachment_save_failed',
                            'snapshot':self.repo.snapshot(attachment)}]},stored,request_id,payload.get('namespace','normal'))
                journal=s.historical_journal if payload.get('namespace')=='backfill' else s.sync_journal
                journal.resolve(row['category'],cursor['entry_title_sha256'])
                result['saved']=True
                indexing=self.index(request_id,changed=outcome in {'added','updated'},namespace=payload.get('namespace','normal'))
                result.update(indexing)
            elif row['stage']=='store':
                self.check_version(row)
                notice=self.repo.load_snapshot(payload.get('snapshot'))
                from security.portal_security import validate_portal_url
                notice['url']=validate_portal_url(notice['url'],s.home/'private')
                prior=store.notice_for_url(s.target,notice['url'])
                if not doc_id and prior:raise ValueError('processing_source_changed')
                outcome=s.save_notice_with_assets(notice,request_id,
                    expected_fingerprint=row.get('document_fingerprint'),expected_absent=not bool(doc_id))
                doc_id=store.notice_for_url(s.target,notice['url'])['document_id']
                result.update(saved=True,**self.index(request_id,changed=outcome in {'added','updated'},namespace=payload.get('namespace','normal')))
            elif row['stage']=='attachment':
                self.check_version(row)
                from security.portal_security import validate_portal_url
                url=validate_portal_url(payload['attachment_url'],s.home/'private')
                attachment=self.repo.load_snapshot(payload['snapshot']) if payload.get('snapshot') else s.client.call(
                    'downloadPdf',{'url':url,'requestLimit':80},timeout=90)
                attachment={**attachment,'source_url':url}
                if cancel.is_set():raise ValueError('cancelled')
                changed=s._save_attachment(payload['source_key'],int(payload['attachment_index']),attachment)
                self.check_version(row)
                from persistence import asset_store
                if asset_store.available(s.target):
                    remaining=max(1,(current_step.get() or {})['deadline']-time.time()-1)
                    saved=s.assets.wait_for_source(doc_id,url,timeout=min(150,remaining))
                    doc_id=saved['document_id'];result.update(keyword=saved['keyword'],vector=saved['vector'],asset_id=saved['asset_id'])
                else:
                    saved=store.find_attachment(s.target,payload['source_key'],url)
                    if not saved:raise ValueError('processing_index_probe_failed')
                    doc_id=saved['document_id']
                    result.update(self.index(request_id,changed=changed,namespace=payload.get('namespace','normal')))
                result['attachment_saved']=True
            elif row['stage']=='keyword':
                result.update(self.index(request_id,changed=True,namespace=payload.get('namespace','normal')))
                if result['keyword']!='ready':raise ValueError('keyword_index_failed')
            elif row['stage']=='vector':
                self.check_version(row)
                from retrieval.hybrid_search import prepare_index
                prepared=prepare_index(s.target)
                result.update(keyword='ready',vector='ready',units=prepared['units'])
            else:raise ValueError('processing_recovery_not_allowed')
            if result.get('keyword')!='failed':
                result.update(self.verify_keyword(doc_id))
            elif row['stage'] in {'store','read','attachment'}:
                # Restore the requested failed stage; retain its downstream index issue.
                result.update(saved_stage_verified=True,index_pending=True)
            else:
                raise ValueError('keyword_index_failed')
            result.update(verified=True,permission_changed=False)
            success=True
        except Exception as error:
            code=error.code if isinstance(error,PortalError) else str(error) if isinstance(error,ValueError) else 'processing_recovery_failed'
            allowed={'cancelled','processing_source_identity_missing','processing_source_identity_unconfirmed',
                'category_mismatch','processing_notice_outside_requested_dates','processing_source_changed','processing_snapshot_invalid','processing_snapshot_changed',
                  'processing_index_probe_failed','keyword_index_failed','processing_recovery_not_allowed','asset_processing_pending'}
            result['code']=code if isinstance(error,PortalError) or code in allowed or code in CAPTURE_FAILURE_CODES else 'processing_recovery_failed'
            result.setdefault('stage',recovery_stage(result['code']))
        finally:
            try:self.repo.finish(row['id'],request_id,success=success,result=result)
            except Exception:
                from ingestion.p33_service import _write_private_json
                _write_private_json(s.home/'private'/'processing-results'/(request_id+'.json'),
                    {'issue_id':row['id'],'success':success,'result':result,'receipt_state':'uncertain'})
            finally:
                with s._guard:
                    if s._active and s._active['id']==request_id:s._active=None
                current_step.reset(deadline_token)
