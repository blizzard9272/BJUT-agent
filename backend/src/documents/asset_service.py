"""P3.3 attachment ingestion, durable local jobs, source decoration and controlled views."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit,unquote
from uuid import uuid4

from persistence.postgres_store import engine_for
from persistence import asset_store as store
from parsing.asset_parser import VERSION, EXTENSIONS, MAX_BYTES
from documents.asset_policy import (
    MAX_ORIGINAL_BYTES,
    MAX_MEDIA_IMAGE_BYTES,
    MAX_MEDIA_PER_NOTICE,
    MAX_MEDIA_BYTES_PER_NOTICE,
    MEDIA_EXTENSIONS,
    IMAGE_FORMAT_EXTENSIONS,
    IMAGE_MIME_EXTENSIONS,
    PARSE_LIMIT_REASONS,
    original_only_manifest,
)
from documents import media_binding
from core.paths import parser_root
from integrations.portal_client import PortalError
from parsing import asset_parser


ERRORS={
 'asset_ocr_unavailable':'云端文字识别暂不可用，原件已保留；没有切换到本地模型。',
 'asset_ocr_uncertain':'上次云端识别结果尚未确认，本次未重复发送；原件已保留。',
 'asset_ocr_config_invalid':'云端OCR配置不一致，请检查本机配置。',
 'asset_ocr_time_limit':'本次云端识别时间已到，已完成结果已缓存，可稍后重试；原件已保留。',
 'asset_source_http_rejected':'来源服务器拒绝读取，原件尚未保存。',
 'asset_parent_changed':'通知正文或版本已更新，请重新发现附件后处理。',
 'asset_version_changed':'附件版本已变化，请刷新后操作。',
 'asset_parent_unavailable':'所属通知当前不可用。',
 'asset_runtime_missing':'本机附件解析环境尚未准备好。',
 'asset_office_distribution_missing':'旧版Word的本地隔离转换环境尚未配置。',
 'asset_office_distribution_invalid':'旧版Word的本地隔离转换配置无效，请检查本机配置。',
 'asset_office_runtime_missing':'旧版Word的本地转换环境尚未准备好。',
 'asset_not_parsed':'原件已保存，解析尚未完成。',
 'asset_original_changed':'原件校验不一致，已停止使用。',
 'asset_manifest_changed':'解析快照校验不一致，已停止使用。',
 'asset_parse_timeout':'解析达到时间上限，原件保留，可显式重试。',
 'asset_pdf_page_limit':'PDF超过当前50页处理上限，原件已保存，尚未用于问答。',
 'asset_size_limit':'文件超过32MiB原件保存上限，原件尚未保存；5MiB以上附件只保存原件，不解析内容。',
 'asset_parse_failed':'未能可靠解析文件，原件保留，请核对格式或重试。',
 'asset_format_unsupported':'当前支持PDF、DOC、DOCX、XLS、XLSX、JPG、PNG及正文表格。',
 'asset_schema_missing':'附件资料结构尚未显式升级。',
 'asset_parent_requires_update':'门户正文已有变化，请先更新通知，再重新发现附件。',
 'asset_fetch_requires_permission':'附件来源尚未核验，请查看并确认具体学校地址。',
 'asset_length_unknown':'来源未提供可核验的文件长度，未下载；可在本机上传原件。',
 'asset_processing_pending':'附件仍在本机处理，请查看附件状态后继续。',
 'asset_pdf_encrypted':'PDF已加密，原件已保留，请提供可读取的版本。',
 'asset_macro_document_rejected':'文件含宏，未执行或作为问答依据；原件保留。',
 'unverified_destination_blocked':'此附件来源尚未获准，请核验并明确允许后再获取。',
 'asset_deleted':'该配图已删除，无法继续操作。',
 'media_sha256_invalid':'图片哈希格式无效。',
 'asset_download_not_image':'目标地址返回的不是受支持的图片内容。',
 'media_review_status_invalid':'配图审核状态无效。',
 'asset_preview_unavailable':'配图缩略图暂不可用。',
}
DEFAULT_ERROR='未能可靠读取附件，原件保留。请核对文件、格式和大小后重试。'


def filename(value,*,allowed_extensions=None):
    name=str(value or '')
    if name!=name.strip():raise ValueError('asset_filename_invalid')
    if not name or len(name)>180 or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]',name) or name.startswith('.') or name.endswith(('.', ' ')):
        raise ValueError('asset_filename_invalid')
    if re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])',name.split('.')[0],re.I):raise ValueError('asset_filename_invalid')
    allowed=EXTENSIONS if allowed_extensions is None else allowed_extensions
    if Path(name).suffix.lower() not in allowed:raise ValueError('asset_format_unsupported')
    return name


def _infer_image_name(raw_name,index,*,content_type=None,pillow_format=None):
    ext=IMAGE_FORMAT_EXTENSIONS.get(pillow_format or '')
    if not ext and content_type:
        mime=str(content_type).split(';')[0].strip().lower()
        ext=IMAGE_MIME_EXTENSIONS.get(mime)
    cleaned=re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]','_',str(raw_name or '')).strip('. ')
    existing_suffix=Path(cleaned).suffix.lower()
    if existing_suffix in MEDIA_EXTENSIONS:
        stem=Path(cleaned).stem
        if not ext:
            ext=existing_suffix
    else:
        stem=Path(cleaned).stem if re.fullmatch(r'\.[a-z0-9]{1,8}',existing_suffix) else cleaned
    stem=re.sub(r'\s+',' ',stem).strip('. ')[:140] or f'正文图片-{index+1}'
    if re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])',stem,re.I):
        stem=f'正文图片-{index+1}'
    return filename(stem+(ext or '.png'),allowed_extensions=MEDIA_EXTENSIONS)


def notice_content_matches(parent, stored, captured):
    """Compare actual saved content, including legacy notices, without updating it."""
    from persistence import portal_store
    if any(parent.get(key)!=stored.get('normalized_url' if key=='url' else key)
           for key in ('title','body','url')):
        return False
    expected=portal_store.content_fingerprint(stored['title'],stored['body'],stored['normalized_url'],
        stored.get('department'),stored['category'],None,None)
    actual=portal_store.content_fingerprint(captured['title'],captured['body'],captured['url'],
        captured.get('department'),captured['category'],None,None)
    return actual==expected


class AssetService:
    def __init__(self,target,home,*,client=None,index_builder=None,vector_builder=None,runtime_python=None):
        self.target=Path(target).resolve();self.home=Path(home).resolve();self.client=client
        self.runtime_python=Path(runtime_python) if runtime_python else parser_root()/'.venv/Scripts/python.exe'
        if index_builder is None:
            from retrieval.asset_index import build_index
            index_builder=build_index
        self.index_builder=index_builder;self.vector_builder=vector_builder
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='p33-assets')
        self.futures={}

    def require_ready(self):
        if not store.available(self.target):raise ValueError('asset_schema_missing')

    def listing(self,parent_id):
        self.require_ready();p=store.parent(self.target,parent_id);rows=store.list_parent(self.target,parent_id);result=[]
        for row in rows:
            if row.get('status')=='deleted' or row.get('review_status')=='deleted':
                continue
            info={key:row.get(key) for key in ['id','parent_document_id','original_name','kind','status','error_code','current_version','original_size','child_document_id','asset_role','display_order','review_status','suspected_text_image','ocr_status']}
            info['message']=ERRORS.get(info['error_code'],DEFAULT_ERROR) if info['error_code'] else None
            info['source_host']=urlsplit(row.get('source_url') or '').hostname
            info['source_mode']='portal' if row.get('source_url') else 'local'
            if row['parent_fingerprint']!=p['content_fingerprint'] or (row.get('current_version') and (row.get('version_parent_fingerprint')!=p['content_fingerprint'] or row.get('parent_status_revision')!=p['status_revision'])):
                info.update(status='stale',error_code='asset_parent_changed',message=ERRORS['asset_parent_changed'])
            info['destination']=json.loads(row.get('destination_json') or '{}')
            info['warnings']=[];info['blocks']=[]
            info['index']=json.loads(row.get('index_json') or '{}')
            if row.get('asset_role')=='article_media' and info['status']=='media_ready':
                info['content_scope']='media'
            else:
                info['content_scope']='parsed' if row.get('child_document_id') and info['status'] in {'ready','partial'} else 'unread'
            if row.get('current_version') and info['status']!='stale':
                info['download_url']=f'/api/p33/assets/{row["id"]}/original?version_id={row["current_version"]}'
                if row.get('thumb_path'):
                    info['media_url']=f'/api/p33/assets/{row["id"]}/media?version_id={row["current_version"]}'
            with engine_for(str(self.target)).connect() as c:
                latest=c.exec_driver_sql('SELECT id,status FROM p33_asset_jobs WHERE asset_id=%s ORDER BY created_at DESC LIMIT 1',(row['id'],)).mappings().first()
            if latest:
                info['job_id']=latest['id']
                if info['status'] in {'queued','running','indexing'} and latest['id'] not in self.futures:
                    info['status']='interrupted'
            if row.get('manifest_json'):
                parsed=store.manifest(row)
                info['warnings']=parsed['warnings']
                info['blocks']=[{'id':block['id'],'kind':block['kind'],'locator':block['locator'],'trusted':block.get('trusted',True)} for block in parsed['blocks']]
            result.append(info)
        return {'parent_document_id':parent_id,'parent_fingerprint':p['content_fingerprint'],'assets':result,'supported_extensions':sorted(EXTENSIONS),
                'limits':{'original_bytes':MAX_ORIGINAL_BYTES,'parse_bytes':MAX_BYTES,'pdf_parse_pages':50,'media_image_bytes':MAX_MEDIA_IMAGE_BYTES,'media_per_notice':MAX_MEDIA_PER_NOTICE}}

    def import_bytes(self,parent_id,name,raw,*,asset_id=None,request_key=None,expected_parent=None):
        self.require_ready();name=filename(name)
        if not 0<len(raw)<=MAX_ORIGINAL_BYTES:raise ValueError('asset_size_limit')
        if asset_id:
            asset=store.get(self.target,asset_id)
            if not asset or asset['parent_document_id']!=parent_id:raise ValueError('asset_not_found')
        else:
            asset=store.register(self.target,parent_id,name,Path(name).suffix.lower().lstrip('.'),
                                 slot=('upload:'+request_key) if request_key else None)
        version,job_id=store.begin_version(self.target,asset['id'],name,raw,VERSION,expected_parent)
        if job_id and job_id not in self.futures:
            self.futures[job_id]=self.pool.submit(self._parse,asset['id'],version['id'],job_id)
        return {'asset_id':asset['id'],'version_id':version['id'],'job_id':job_id,
                'reused':job_id is None,'status':'queued' if job_id else version['status']}

    def _worker_env(self,*,require_parser_root=True):
        env={key:os.environ[key] for key in ['PATH','SystemRoot','WINDIR','TEMP','TMP','USERPROFILE','LOCALAPPDATA'] if key in os.environ}
        env.update(OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='2',MKL_NUM_THREADS='2')
        if require_parser_root or os.environ.get('BJUT_PARSER_ROOT'):
            env['BJUT_PARSER_ROOT']=str(parser_root())
        if 'BJUT_DOC_WSL_DISTRIBUTION' in os.environ:
            env['BJUT_DOC_WSL_DISTRIBUTION']=os.environ['BJUT_DOC_WSL_DISTRIBUTION']
        return env

    def _process_media_thumbnail(self,raw,name):
        if not self.runtime_python.is_file():raise ValueError('asset_runtime_missing')
        suffix=Path(str(name or '')).suffix.lower()
        ext=suffix if suffix in MEDIA_EXTENSIONS else '.bin'
        with tempfile.TemporaryDirectory(prefix='p33-media-') as tmp:
            tmp_dir=Path(tmp)
            src=tmp_dir/('source'+ext)
            out=tmp_dir/'out'
            src.write_bytes(raw)
            out.mkdir()
            payload={'operation':'media_thumbnail','path':str(src),'output':str(out)}
            process=subprocess.run([str(self.runtime_python),str(asset_parser.worker_path())],
                input=json.dumps(payload).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                timeout=30,env=self._worker_env(require_parser_root=False),
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if process.returncode or len(process.stdout)>1024*1024:
                raise ValueError('asset_parse_failed')
            try:parsed=json.loads(process.stdout)
            except (ValueError,UnicodeDecodeError):raise ValueError('asset_parse_failed') from None
            if parsed.get('error'):raise ValueError(parsed['error'])
            if parsed.get('filtered'):return parsed,None
            thumb_name=parsed.get('thumb_name') or ''
            thumb_path=(out/thumb_name).resolve()
            if not thumb_name or not thumb_path.is_relative_to(out.resolve()) or not thumb_path.is_file():
                raise ValueError('asset_preview_unavailable')
            thumb_raw=thumb_path.read_bytes()
            if sha256(thumb_raw).hexdigest()!=parsed.get('thumb_sha256'):
                raise ValueError('asset_preview_changed')
            return parsed,thumb_raw

    def _parse(self,asset_id,version_id,job_id):
        try:
            asset,version,p=store.current(self.target,asset_id)
            if version['id']!=version_id:raise ValueError('asset_version_changed')
            raw=store.read_raw(self.target,asset,version)
            if len(raw)>MAX_BYTES:
                store.publish(self.target,asset_id,version_id,job_id,original_only_manifest(raw,'parse_size_limit'))
                return
            if version.get('child_document_id') and version.get('manifest_json'):
                parsed=store.manifest(version)
                store.state(self.target,asset_id,version_id,job_id,'indexing')
                self._index(asset_id,version_id,job_id,parsed['status'])
                return
            if not self.runtime_python.is_file():raise ValueError('asset_runtime_missing')
            store.state(self.target,asset_id,version_id,job_id,'running')
            source=store.path_for(self.target,asset_id,version_id,version['raw_path'])
            output=store.path_for(self.target,asset_id,version_id,'parsed')
            output.mkdir(exist_ok=True)
            payload={'path':str(source),'name':version['original_name'],'output':str(output)}
            runtime = json.loads(Path(os.environ['BJUT_RUNTIME_FILE']).read_text('utf-8')) if os.environ.get('BJUT_RUNTIME_FILE') else {}
            cloud_ocr = runtime.get('ocr', {}).get('provider') == 'bailian'
            if cloud_ocr:
                payload.update(ocr_provider='bailian', local_inference_allowed=False)
            elif runtime.get('local_inference_allowed') is False:
                payload.update(ocr_provider='disabled', local_inference_allowed=False)
            env=self._worker_env(require_parser_root=True)
            process=subprocess.run([str(self.runtime_python),str(asset_parser.worker_path())],
                input=json.dumps(payload).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                # Multi-page scans need OCR on each physical page. Keep the
                # worker bounded, with a separate PDF budget for up to 50 pages.
                timeout=600 if version['original_name'].lower().endswith('.pdf') else 180,
                env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if process.returncode or len(process.stdout)>8*1024*1024:raise ValueError('asset_parse_failed')
            try:parsed=json.loads(process.stdout)
            except (ValueError,UnicodeDecodeError):raise ValueError('asset_parse_failed') from None
            if parsed.get('error') in PARSE_LIMIT_REASONS:
                store.publish(self.target,asset_id,version_id,job_id,original_only_manifest(raw,PARSE_LIMIT_REASONS[parsed['error']]))
                return
            if parsed.get('error'):raise ValueError(parsed['error'])
            if cloud_ocr and any(block.get('ocr_pending') for block in parsed['blocks']):
                from documents.cloud_ocr import complete_manifest
                def current_source():
                    current_asset, current_version, current_parent = store.current(self.target, asset_id)
                    if current_version['id'] != version_id:
                        raise ValueError('asset_version_changed')
                    from security.cloud_scope import document_allowed
                    if not document_allowed(self.target, current_parent):
                        raise ValueError('asset_ocr_scope_denied')
                    store.read_raw(self.target, current_asset, current_version)
                parsed = complete_manifest(parsed, output, self.target, source_check=current_source)
            child=store.publish(self.target,asset_id,version_id,job_id,parsed)
            if child:
                store.state(self.target,asset_id,version_id,job_id,'indexing')
                self._index(asset_id,version_id,job_id,parsed['status'])
        except subprocess.TimeoutExpired:
            store.state(self.target,asset_id,version_id,job_id,'failed','asset_parse_timeout')
        except Exception as error:
            code=str(error) if isinstance(error,ValueError) and re.fullmatch(r'asset_[a-z_]+',str(error)) else 'asset_parse_failed'
            store.state(self.target,asset_id,version_id,job_id,'failed',code)

    def _index(self,asset_id,version_id,job_id,parsed_status):
        try:
            asset,current,p=store.current(self.target,asset_id)
            if current['id']!=version_id:raise ValueError('asset_version_changed')
            built = self.index_builder(self.target)
            status={'keyword':'ready','vector':'not_requested'}
            from retrieval.evidence_retrieval import configuration
            if configuration(self.target):
                embedding = built.get('embedding', {})
                status['vector'] = 'ready' if embedding.get('status') == 'ready' else 'degraded'
                status['reason'] = embedding.get('reason')
            elif self.vector_builder:
                from agent.rag_steps import current_step
                with engine_for(str(self.target)).connect() as c:
                    attempt=c.exec_driver_sql('SELECT count(*) FROM p33_asset_jobs WHERE version_id=%s',(version_id,)).scalar_one()
                token=current_step.set({'database':str(self.target),'request_id':job_id,'key':'asset-index',
                                        'attempt':attempt,'deadline':time.time()+150})
                try:self.vector_builder(self.target);status['vector']='ready'
                except Exception:status['vector']='degraded'
                finally:current_step.reset(token)
            with engine_for(str(self.target)).begin() as c:
                c.exec_driver_sql('UPDATE p33_asset_versions SET index_json=%s WHERE id=%s',(store.encode(status),version_id))
            # Late completion must not publish a superseded original or parent.
            active,current,p=store.current(self.target,asset_id)
            if current['id']!=version_id:raise ValueError('asset_version_changed')
            store.state(self.target,asset_id,version_id,job_id,parsed_status)
        except Exception as error:
            code=str(error) if isinstance(error,ValueError) and str(error).startswith('asset_') else 'asset_index_failed'
            store.state(self.target,asset_id,version_id,job_id,'index_failed',code)

    def retry(self,asset_id):
        self.require_ready();asset,version,p=store.current(self.target,asset_id)
        if version['status']=='original_only':
            store.read_raw(self.target,asset,version)
            return {'asset_id':asset_id,'version_id':version['id'],'status':'original_only','reused':True}
        if version.get('error_code') in PARSE_LIMIT_REASONS:
            raw=store.read_raw(self.target,asset,version);job_id=uuid4().hex
            with engine_for(str(self.target)).begin() as c:
                c.exec_driver_sql("INSERT INTO p33_asset_jobs(id,asset_id,version_id,operation,status) VALUES(%s,%s,%s,'archive','queued')",(job_id,asset_id,version['id']))
            store.publish(self.target,asset_id,version['id'],job_id,original_only_manifest(raw,PARSE_LIMIT_REASONS[version['error_code']]))
            return {'asset_id':asset_id,'version_id':version['id'],'status':'original_only','reused':True}
        if version['status'] in {'queued','running','indexing'}:
            with engine_for(str(self.target)).connect() as c:
                job=c.exec_driver_sql('SELECT id FROM p33_asset_jobs WHERE version_id=%s ORDER BY created_at DESC LIMIT 1',(version['id'],)).scalar()
            if job in self.futures and not self.futures[job].done():return {'job_id':job,'asset_id':asset_id,'reused':True}
        index=json.loads(version.get('index_json') or '{}')
        if version.get('manifest_json') and (version['status']=='index_failed' or
                (version['status'] in {'ready','partial'} and index.get('vector') in {'degraded','not_requested'})):
            job_id=uuid4().hex
            with engine_for(str(self.target)).begin() as c:
                c.exec_driver_sql("INSERT INTO p33_asset_jobs(id,asset_id,version_id,operation,status) VALUES(%s,%s,%s,'index','queued')",(job_id,asset_id,version['id']))
            self.futures[job_id]=self.pool.submit(self._index,asset_id,version['id'],job_id,store.manifest(version)['status'])
            return {'job_id':job_id,'asset_id':asset_id}
        raw=store.read_raw(self.target,asset,version)
        # Interrupted local parsing can be explicitly retried, without another network download.
        with engine_for(str(self.target)).begin() as c:
            c.exec_driver_sql("UPDATE p33_asset_versions SET status='interrupted' WHERE id=%s",(version['id'],))
        return self.import_bytes(asset['parent_document_id'],version['original_name'],raw,asset_id=asset_id,expected_parent=p['content_fingerprint'])

    def job(self,job_id):
        row=store.job(self.target,job_id)
        if not row:raise ValueError('asset_job_not_found')
        asset=store.get(self.target,row['asset_id']);store.parent(self.target,asset['parent_document_id'])
        status=row['status']
        if status in {'queued','running','indexing'} and job_id not in self.futures:status='interrupted'
        return {'job_id':row['id'],'asset_id':row['asset_id'],'version_id':row['version_id'],'status':status,
                'error_code':row['error_code'],'message':ERRORS.get(row['error_code'],DEFAULT_ERROR) if row['error_code'] else None}

    def _ingest_article_media_bytes(self,parent,item,raw,*,index,media_count,content_type=None,source_url=None,slot_key=None):
        if not 0<len(raw)<=MAX_MEDIA_IMAGE_BYTES:
            raise ValueError('asset_size_limit')
        if store.is_blacklisted(self.target,sha256(raw).hexdigest()):
            return {'status':'skipped','reason':'blacklisted'}
        parsed,thumb_raw=self._process_media_thumbnail(raw,item.get('name') or f'正文图片-{index+1}')
        if parsed.get('filtered'):
            return {'status':'skipped','reason':parsed.get('reason') or 'filtered'}
        verified_name=_infer_image_name(item.get('name'),index,content_type=content_type,pillow_format=parsed.get('format'))
        anchor=media_binding.resolve_dom_anchor(parent.get('body') or '',item.get('anchor'))
        suspected=media_binding.classify_suspected_text_image(
            parent.get('body') or '',width=parsed['width'],height=parsed['height'],media_count=media_count
        )
        display_order=int(item.get('display_order',index))
        asset=store.register(
            self.target,parent['id'],verified_name,'image',
            source_url=source_url,slot=slot_key,asset_role='article_media',
            display_order=display_order,anchor=anchor,review_status='pending',
            suspected_text_image=suspected,
        )
        if asset.get('status')=='deleted' or asset.get('review_status')=='deleted':
            return {'status':'skipped','reason':'deleted'}
        version,reused=store.save_media_version(
            self.target,asset['id'],verified_name,raw,thumb_raw,
            thumb_mime=parsed['thumb_mime'],width=parsed['width'],height=parsed['height'],
            expected_parent=parent['content_fingerprint'],suspected_text_image=suspected,
            anchor=anchor,display_order=display_order,
        )
        return {'status':'media_ready','asset_id':asset['id'],'version_id':version['id'],'reused':reused}

    @staticmethod
    def _media_display_name(raw_name,index):
        cleaned=re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]','_',str(raw_name or '')).strip('. ')[:140]
        return cleaned or f'正文图片-{index+1}'

    def register_notice(self,notice,parent_id,*,auto_fetch_media=False,media_budget=None):
        self.require_ready();p=store.parent(self.target,parent_id)
        items=(notice.get('content_assets') or [])[:100]
        media_count=sum(1 for item in items if item.get('kind') in {'image','inline_image'})
        blacklist=store.blacklist_hashes(self.target) if auto_fetch_media else []
        fetched_count=0
        fetched_bytes=0
        for index,item in enumerate(items):
            name=item.get('name') or f'附件{index+1}'
            if item.get('kind')=='inline_image':
                try:
                    raw=base64.b64decode(item.get('bytes',''),validate=True)
                    if not 0<len(raw)<=MAX_MEDIA_IMAGE_BYTES:
                        continue
                    self._ingest_article_media_bytes(
                        p,item,raw,index=index,media_count=media_count,slot_key=f'inline-image:{index}'
                    )
                except ValueError:
                    continue
                continue
            if item.get('kind')=='html_table':
                html=item.get('html','')
                if html:
                    asset=store.register(self.target,parent_id,f'正文表格-{index+1}.html','html_table',slot=f'html-table:{index}')
                    self.import_bytes(parent_id,asset['original_name'],html.encode('utf-8'),asset_id=asset['id'],expected_parent=p['content_fingerprint'])
                continue
            url=item.get('url')
            if not isinstance(url,str) or len(url)>4096:continue
            parsed=urlsplit(url)
            if parsed.scheme!='https' or parsed.username or parsed.password:continue
            if item.get('kind')=='image':
                slot='url:'+sha256(url.encode()).hexdigest()
                existing=store.get_by_slot(self.target,parent_id,slot)
                if existing and (existing.get('status')=='deleted' or existing.get('review_status')=='deleted'):
                    continue
                if existing and existing.get('parent_fingerprint')==p['content_fingerprint'] and existing.get('status') in {'media_ready','ready','partial'}:
                    continue
                anchor=media_binding.resolve_dom_anchor(p.get('body') or '',item.get('anchor'))
                display_order=int(item.get('display_order',index))
                display_name=self._media_display_name(name,index)
                within_notice=fetched_count<MAX_MEDIA_PER_NOTICE and fetched_bytes<MAX_MEDIA_BYTES_PER_NOTICE
                within_run=media_budget is None or int(media_budget.get('remaining_bytes',0))>0
                if auto_fetch_media and self.client and within_notice and within_run:
                    try:
                        dl=self.client.call('download-asset',{
                            'url':url,'maximum':MAX_MEDIA_IMAGE_BYTES,'requireImage':True,'blacklistSha256':blacklist,
                        },timeout=35)
                        if dl.get('skipped'):
                            continue
                        raw=base64.b64decode(dl.get('bytes',''),validate=True)
                        fetched_count+=1
                        fetched_bytes+=len(raw)
                        if media_budget is not None:
                            media_budget['remaining_bytes']=max(0,int(media_budget.get('remaining_bytes',0))-len(raw))
                        try:
                            self._ingest_article_media_bytes(
                                p,item,raw,index=index,media_count=media_count,
                                content_type=dl.get('content_type'),source_url=url,slot_key=slot,
                            )
                        except ValueError:
                            continue
                    except PortalError as error:
                        if error.code in {'asset_download_is_html','asset_download_not_image'}:
                            continue
                        reg=store.register(
                            self.target,parent_id,display_name,'image',source_url=url,slot=slot,
                            asset_role='article_media',display_order=display_order,anchor=anchor,review_status='pending',
                        )
                        next_status='permission_required' if error.code in {'unverified_destination_blocked','destination_unverified'} else 'discovered'
                        with engine_for(str(self.target)).begin() as c:
                            c.exec_driver_sql(
                                'UPDATE p33_assets SET status=%s,error_code=%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s AND current_version IS NULL',
                                (next_status,error.code,reg['id']),
                            )
                    continue
                store.register(
                    self.target,parent_id,display_name,'image',source_url=url,slot=slot,
                    asset_role='article_media',display_order=display_order,anchor=anchor,review_status='pending',
                )
                continue
            suffix=Path(unquote(parsed.path)).suffix.lower()
            if suffix not in EXTENSIONS:
                suffix=Path(str(name)).suffix.lower()
            if suffix not in EXTENSIONS:
                label=re.sub(r'[\x00-\x1f\x7f]','',str(name))[:180] or '未知格式附件'
                unsupported=store.register(self.target,parent_id,label,'unsupported',source_url=url,slot='url:'+sha256(url.encode()).hexdigest())
                with engine_for(str(self.target)).begin() as c:
                    c.exec_driver_sql("UPDATE p33_assets SET status='unsupported',error_code='asset_format_unsupported' WHERE id=%s AND current_version IS NULL",(unsupported['id'],))
                continue
            name=re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]','_',str(name)).strip()[:140]
            if Path(name).suffix.lower()!=suffix:name=(name or f'附件{index+1}')+suffix
            store.register(self.target,parent_id,name,suffix.lstrip('.'),source_url=url,
                           slot='url:'+sha256(url.encode()).hexdigest())

    def discover(self,parent_id):
        self.require_ready();p=store.parent(self.target,parent_id)
        if not self.client:raise ValueError('asset_portal_unavailable')
        from persistence import portal_store
        source=portal_store.get_notice(self.target,parent_id)
        if not source:raise ValueError('asset_parent_not_portal')
        day=source.get('list_published_at') or source.get('first_published_at')
        result=self.client.call('asset-discover',{'title':p['title'],'category':source['category'],
                                'date':day.isoformat() if hasattr(day,'isoformat') else day},timeout=180)
        notice=result.get('notice')
        if not notice:raise ValueError('asset_discovery_failed')
        if not notice_content_matches(p,source,notice):raise ValueError('asset_parent_requires_update')
        self.register_notice(notice,parent_id)
        return {**self.listing(parent_id),'inventory_complete':bool(result.get('complete'))}

    def verify(self,asset_id):
        asset=store.get(self.target,asset_id)
        if not asset or not asset.get('source_url'):raise ValueError('asset_source_unavailable')
        store.parent(self.target,asset['parent_document_id'])
        result=self.client.call('asset-check',{'url':asset['source_url']},timeout=20)
        destination=result.get('destination') or {}
        destination['approved']=bool(result.get('approved'))
        with engine_for(str(self.target)).begin() as c:
            c.exec_driver_sql("""UPDATE p33_assets SET destination_json=%s,
                status=CASE WHEN current_version IS NULL THEN %s ELSE status END,
                error_code=CASE WHEN current_version IS NULL THEN %s ELSE error_code END WHERE id=%s""",
                (store.encode(destination),'discovered' if result.get('approved') else 'permission_required',None if result.get('approved') else 'asset_fetch_requires_permission',asset_id))
        return {'asset_id':asset_id,**result}

    def fetch(self,asset_id):
        self.require_ready();asset=store.get(self.target,asset_id)
        if not asset or not asset.get('source_url'):raise ValueError('asset_source_unavailable')
        p=store.parent(self.target,asset['parent_document_id'])
        if p['content_fingerprint']!=asset['parent_fingerprint']:raise ValueError('asset_parent_changed')
        fetch_id=uuid4().hex
        with engine_for(str(self.target)).begin() as c:
            c.exec_driver_sql("INSERT INTO p33_asset_jobs(id,asset_id,operation,status) VALUES(%s,%s,'fetch','running')",(fetch_id,asset_id))
        try:
            result=self.client.call('download-asset',{'url':asset['source_url']},timeout=65)
            raw=base64.b64decode(result.get('bytes',''),validate=True)
            outcome=self.import_bytes(p['id'],asset['original_name'],raw,asset_id=asset_id,expected_parent=p['content_fingerprint'])
            with engine_for(str(self.target)).begin() as c:
                c.exec_driver_sql("UPDATE p33_asset_jobs SET status='complete',version_id=%s,ended_at=CURRENT_TIMESTAMP WHERE id=%s",(outcome['version_id'],fetch_id))
            return outcome
        except Exception as error:
            code=getattr(error,'code',str(error))
            if not re.fullmatch(r'[a-z_]{3,90}',code):code='asset_fetch_failed'
            with engine_for(str(self.target)).begin() as c:
                c.exec_driver_sql("UPDATE p33_asset_jobs SET status='failed',error_code=%s,ended_at=CURRENT_TIMESTAMP WHERE id=%s",(code,fetch_id))
                c.exec_driver_sql("UPDATE p33_assets SET error_code=%s,status=CASE WHEN current_version IS NULL THEN 'failed' ELSE status END WHERE id=%s",(code,asset_id))
            raise

    def blocks(self,asset_id,expected_version=None):
        asset,version,p=store.current(self.target,asset_id);store.read_raw(self.target,asset,version)
        if expected_version is not None and expected_version!=version['id']:raise ValueError('asset_version_changed')
        parsed=store.manifest(version)
        return {'asset_id':asset_id,'version_id':version['id'],'original_name':version['original_name'],
                'parent_document_id':p['id'],'parent_title':p['title'],'status':version['status'],
                'blocks':parsed['blocks'],'warnings':parsed['warnings']}

    def wait_for_source(self,parent_id,url,timeout=150):
        with engine_for(str(self.target)).connect() as c:
            asset_id=c.exec_driver_sql('SELECT id FROM p33_assets WHERE parent_document_id=%s AND source_url=%s ORDER BY created_at DESC LIMIT 1',(parent_id,url)).scalar()
            job_id=c.exec_driver_sql('SELECT id FROM p33_asset_jobs WHERE asset_id=%s ORDER BY created_at DESC LIMIT 1',(asset_id,)).scalar() if asset_id else None
        if not asset_id:raise ValueError('asset_not_found')
        future=self.futures.get(job_id)
        if future:
            from concurrent.futures import TimeoutError
            try:future.result(timeout=max(1,timeout))
            except TimeoutError:raise ValueError('asset_processing_pending') from None
        asset,version,p=store.current(self.target,asset_id)
        if version['status'] not in {'ready','partial'} or not version.get('child_document_id'):
            raise ValueError('asset_processing_pending')
        store.validate_child(self.target,version['child_document_id'])
        return {'document_id':version['child_document_id'],'asset_id':asset_id,
                'keyword':'ready','vector':json.loads(version['index_json']).get('vector','degraded')}

    def preview(self,asset_id,block_id,expected_version=None):
        asset,version,p=store.current(self.target,asset_id);store.read_raw(self.target,asset,version)
        if expected_version is not None and expected_version!=version['id']:raise ValueError('asset_version_changed')
        parsed=store.manifest(version)
        block=next((b for b in parsed['blocks'] if b['id']==block_id),None)
        if not block or not block.get('preview'):raise ValueError('asset_preview_unavailable')
        name=block['preview']
        if name not in parsed['artifacts'] or not name.endswith('.png'):raise ValueError('asset_preview_unavailable')
        path=store.path_for(self.target,asset_id,version['id'],'parsed/'+name)
        raw=path.read_bytes()
        if sha256(raw).hexdigest()!=parsed.get('artifact_sha256',{}).get(name):raise ValueError('asset_preview_changed')
        return raw

    def media_preview(self,asset_id,expected_version=None):
        self.require_ready()
        asset,version,_=store.current(self.target,asset_id)
        if asset.get('status')=='deleted' or asset.get('review_status')=='deleted':
            raise ValueError('asset_deleted')
        if expected_version is not None and expected_version!=version['id']:
            raise ValueError('asset_version_changed')
        raw,mime=store.read_thumb(self.target,asset,version)
        return raw,mime,version['thumb_sha256']

    def _format_media_row(self,row,p,segments):
        stale=(
            row['parent_fingerprint']!=p['content_fingerprint']
            or (bool(row.get('current_version')) and (
                row.get('version_parent_fingerprint')!=p['content_fingerprint']
                or row.get('parent_status_revision')!=p['status_revision']
            ))
        )
        status='stale' if stale else row['status']
        error_code='asset_parent_changed' if stale else row.get('error_code')
        anchor=json.loads(row.get('anchor_json') or '{}')
        ocr_status=row.get('ocr_status') or 'none'
        warnings=[];ocr_preview_text=''
        if row.get('manifest_json'):
            try:
                parsed=store.manifest(row)
                warnings=parsed.get('warnings') or []
                ocr_preview_text=(parsed.get('body') or '')[:400]
            except ValueError:
                pass
        with engine_for(str(self.target)).connect() as c:
            latest=c.exec_driver_sql(
                'SELECT id,status FROM p33_asset_jobs WHERE asset_id=%s ORDER BY created_at DESC LIMIT 1',
                (row['id'],),
            ).mappings().first()
        job_id=latest['id'] if latest else None
        if ocr_status in {'queued','running','indexing'} and job_id not in self.futures:
            ocr_status='interrupted'
        return {
            'id':row['id'],
            'parent_document_id':row['parent_document_id'],
            'original_name':row['original_name'],
            'source_url':row.get('source_url'),
            'source_host':urlsplit(row.get('source_url') or '').hostname,
            'source_mode':'portal' if row.get('source_url') else 'local',
            'kind':row['kind'],
            'status':status,
            'error_code':error_code,
            'message':ERRORS.get(error_code,DEFAULT_ERROR) if error_code else None,
            'current_version':row.get('current_version'),
            'original_size':row.get('original_size'),
            'child_document_id':row.get('child_document_id'),
            'display_order':int(row.get('display_order') or 0),
            'review_status':row.get('review_status') or 'pending',
            'suspected_text_image':bool(row.get('suspected_text_image')),
            'ocr_status':ocr_status,
            'manual_description':row.get('manual_description') or '',
            'anchor':anchor,
            'bound_segment_indices':media_binding.anchors_to_segment_indices(segments,anchor),
            'image_width':row.get('image_width'),
            'image_height':row.get('image_height'),
            'thumb_mime':row.get('thumb_mime'),
            'media_url':(
                f'/api/p33/assets/{row["id"]}/media?version_id={row["current_version"]}'
                if row.get('current_version') and row.get('thumb_path') and not stale else None
            ),
            'download_url':(
                f'/api/p33/assets/{row["id"]}/original?version_id={row["current_version"]}'
                if row.get('current_version') and not stale else None
            ),
            'destination':json.loads(row.get('destination_json') or '{}'),
            'ocr_preview_text':ocr_preview_text,
            'warnings':warnings,
            'job_id':job_id,
        }

    @staticmethod
    def _media_summary(items):
        return {
            'total':len(items),
            'pending_count':sum(1 for item in items if item['review_status']=='pending'),
            'approved_count':sum(1 for item in items if item['review_status']=='approved'),
            'suspected_text_count':sum(1 for item in items if item['suspected_text_image']),
            'ocr_ready_count':sum(1 for item in items if item['ocr_status'] in {'ready','partial'}),
            'undownloaded_count':sum(1 for item in items if not item.get('current_version')),
        }

    def document_media(self,parent_id):
        self.require_ready()
        p=store.parent(self.target,parent_id)
        segments=media_binding.document_segments(p.get('body') or '',title=p.get('title') or '')
        rows=store.list_article_media(self.target,parent_id,include_deleted=False)
        items=[self._format_media_row(row,p,segments) for row in rows]
        from ingestion.notice_cleaning import for_document
        return {
            'parent_document_id':parent_id,
            'parent_title':p['title'],
            'parent_fingerprint':p['content_fingerprint'],
            'metadata':for_document(p).metadata,
            'chunks':segments,
            'media':items,
            'summary':self._media_summary(items),
        }

    def update_media(self,asset_id,*,expected_parent=None,bound_segment_indices=None,manual_description=None,review_status=None):
        self.require_ready()
        asset=store.get(self.target,asset_id)
        if not asset or asset.get('asset_role')!='article_media':raise ValueError('asset_not_found')
        if asset['status']=='deleted' or asset.get('review_status')=='deleted':raise ValueError('asset_deleted')
        p=store.parent(self.target,asset['parent_document_id'])
        segments=media_binding.document_segments(p.get('body') or '',title=p.get('title') or '')
        next_anchor=None
        if bound_segment_indices is not None:
            existing_anchor=json.loads(asset.get('anchor_json') or '{}')
            next_anchor={
                **existing_anchor,
                'bound_anchors':media_binding.segments_to_anchors(segments,bound_segment_indices),
                'manual_override':True,
            }
        updated,changed=store.update_media_metadata(
            self.target,asset_id,expected_parent=expected_parent,
            anchor=next_anchor,manual_description=manual_description,review_status=review_status,
        )
        index_status=None
        if changed:
            from retrieval import media_caption_index
            index_status=media_caption_index.prepare_media_embeddings(self.target)
        return {
            'media':self._format_media_row(updated,p,segments),
            'index_updated':changed,
            'index_status':index_status,
        }

    def mark_media_reviewed(self,parent_id,*,expected_parent=None):
        self.require_ready()
        count=store.mark_document_media_reviewed(self.target,parent_id,expected_parent=expected_parent)
        listing=self.document_media(parent_id)
        return {'updated_count':count,'summary':listing['summary']}

    def delete_media(self,asset_id,*,expected_parent=None,blacklist_duplicate=False,reason='duplicate_junk'):
        self.require_ready()
        outcome=store.soft_delete_media(
            self.target,asset_id,expected_parent=expected_parent,
            blacklist_duplicate=blacklist_duplicate,reason=reason,
        )
        if outcome['had_child_document']:
            self.index_builder(self.target)
        if outcome['had_caption']:
            from retrieval import media_caption_index
            media_caption_index.prepare_media_embeddings(self.target)
        return {**outcome,'index_updated':bool(outcome['had_child_document'] or outcome['had_caption'])}

    def fetch_media(self,asset_id,*,expected_parent=None):
        self.require_ready()
        asset=store.get(self.target,asset_id)
        if not asset or asset.get('asset_role')!='article_media':raise ValueError('asset_not_found')
        if asset['status']=='deleted' or asset.get('review_status')=='deleted':raise ValueError('asset_deleted')
        if not asset.get('source_url'):raise ValueError('asset_source_unavailable')
        p=store.parent(self.target,asset['parent_document_id'])
        if expected_parent is not None and expected_parent!=p['content_fingerprint']:raise ValueError('asset_parent_changed')
        if p['content_fingerprint']!=asset['parent_fingerprint']:raise ValueError('asset_parent_changed')
        if not self.client:raise ValueError('asset_portal_unavailable')
        blacklist=store.blacklist_hashes(self.target)
        dl=self.client.call('download-asset',{
            'url':asset['source_url'],'maximum':MAX_MEDIA_IMAGE_BYTES,'requireImage':True,'blacklistSha256':blacklist,
        },timeout=35)
        if dl.get('skipped'):
            return {'asset_id':asset_id,'status':'skipped','reason':dl.get('reason') or 'media_blacklisted'}
        raw=base64.b64decode(dl.get('bytes',''),validate=True)
        if not 0<len(raw)<=MAX_MEDIA_IMAGE_BYTES:raise ValueError('asset_size_limit')
        if store.is_blacklisted(self.target,sha256(raw).hexdigest()):
            return {'asset_id':asset_id,'status':'skipped','reason':'media_blacklisted'}
        parsed,thumb_raw=self._process_media_thumbnail(raw,asset['original_name'])
        if parsed.get('filtered'):
            return {'asset_id':asset_id,'status':'skipped','reason':parsed.get('reason') or 'filtered'}
        verified_name=_infer_image_name(asset['original_name'],int(asset.get('display_order') or 0),
                                        content_type=dl.get('content_type'),pillow_format=parsed.get('format'))
        media_count=max(1,len(store.list_article_media(self.target,p['id'],include_deleted=False)))
        suspected=media_binding.classify_suspected_text_image(
            p.get('body') or '',width=parsed['width'],height=parsed['height'],media_count=media_count,
        )
        store.save_media_version(
            self.target,asset_id,verified_name,raw,thumb_raw,
            thumb_mime=parsed['thumb_mime'],width=parsed['width'],height=parsed['height'],
            expected_parent=p['content_fingerprint'],suspected_text_image=suspected,
        )
        segments=media_binding.document_segments(p.get('body') or '',title=p.get('title') or '')
        refreshed=next((row for row in store.list_article_media(self.target,p['id'],include_deleted=False) if row['id']==asset_id),None)
        return {'asset_id':asset_id,'status':'media_ready','media':self._format_media_row(refreshed,p,segments) if refreshed else None}

    def trigger_ocr(self,asset_id,*,expected_parent=None):
        self.require_ready()
        version,job_id,reused=store.begin_media_ocr(self.target,asset_id,expected_parent=expected_parent)
        if not reused and job_id not in self.futures:
            self.futures[job_id]=self.pool.submit(self._parse,asset_id,version['id'],job_id)
        return {'asset_id':asset_id,'version_id':version['id'],'job_id':job_id,'reused':reused,'status':'queued'}

    def list_media_blacklist(self):
        self.require_ready()
        return store.list_blacklist(self.target)

    def remove_media_blacklist(self,sha256_hex):
        self.require_ready()
        removed=store.remove_blacklist(self.target,sha256_hex)
        return {'sha256':sha256_hex,'removed':removed}

    def close(self):
        self.pool.shutdown(wait=True,cancel_futures=False)
