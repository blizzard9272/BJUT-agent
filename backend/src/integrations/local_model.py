"""Native Ollama adapter: fixed server route, no cloud key, no fallback/retry."""
from dataclasses import dataclass
from hashlib import sha256
import json, time, threading
from uuid import uuid4
import httpx
from integrations.llm_client import ModelError
from persistence.postgres_store import is_postgres, engine_for
from agent.rag_steps import current_step, timeout_seconds, read_limited
from core.paths import runtime_root

ENDPOINT='http://127.0.0.1:11435'
MODEL='qwen3:4b-instruct-2507-q4_K_M'
_single=threading.Lock()

def route(target):
    from security.cloud_scope import configuration
    cloud = configuration(target)
    if cloud:
        return dict(cloud, generation_mode='cloud')
    from security.data_domains import local_only
    if not local_only(target):return None
    with engine_for(str(target)).connect() as c:
        if not c.exec_driver_sql("SELECT to_regclass('public.p32_model_route')").scalar():return None
        row=c.exec_driver_sql('SELECT * FROM p32_model_route WHERE singleton=1').mappings().first()
    if row is None:return None
    value=dict(row)
    if (value['endpoint']!=ENDPOINT or value['model']!=MODEL or not value['verified_tools']
            or value['context_tokens']!=8192 or value['max_output_tokens']!=900):
        raise ModelError('local_model_config_invalid')
    return value

def require_model(target):
    if route(target):return
    from security.data_domains import require_egress
    require_egress('model',target)

def evidence_allowed(target,document):
    from security.cloud_scope import configuration, document_allowed
    if configuration(target):
        return document_allowed(target, document)
    # Local evidence permission is distinct from permission to send to a cloud.
    from security.data_domains import local_only, require_simulated
    if local_only(target) and route(target):
        require_simulated(target,document['title'],document['body'])
        return bool(document.get('enabled'))
    from security.rag_consent import document_allowed
    return document_allowed(target,document)

@dataclass(frozen=True)
class LocalSettings:
    model: str=MODEL

def settings_for(target):
    from security.cloud_scope import configuration, settings
    if configuration(target):return settings(target)
    if route(target):return LocalSettings()
    from integrations.llm_client import Settings
    return Settings.load()

def verify_model(config):
    # Numeric loopback only, no proxy, DNS, redirects, credentials or cloud name.
    with httpx.Client(trust_env=False,follow_redirects=False,timeout=5) as c:
        tags=c.get(ENDPOINT+'/api/tags')
        if tags.status_code!=200:raise ModelError('local_model_unavailable')
        found=next((m for m in tags.json().get('models',[]) if m['name']==MODEL),None)
        if not found or found.get('digest')!=config['digest']:raise ModelError('local_model_changed')
        show=c.post(ENDPOINT+'/api/show',json={'model':MODEL})
        if show.status_code!=200:raise ModelError('local_model_unavailable')
        metadata=show.json()
        if 'tools' not in metadata.get('capabilities',[]):raise ModelError('local_model_tools_unsupported')
        if metadata.get('remote_model') or metadata.get('remote_host'):raise ModelError('local_model_config_invalid')

def _exists(target):
    if not is_postgres(target):return False
    with engine_for(str(target)).connect() as c:
        return bool(c.exec_driver_sql("SELECT to_regclass('public.p32_local_calls')").scalar())

def local_counts(target,request_id):
    if not _exists(target):return []
    with engine_for(str(target)).connect() as c:
        rows=c.exec_driver_sql('SELECT step_key,count(*) AS n FROM p32_local_calls WHERE request_id=%s GROUP BY step_key',(request_id,)).mappings().all()
    return [dict(row,provider='model') for row in rows]

def local_attempt_sent(target,request_id,key,attempt):
    if not _exists(target):return 0
    with engine_for(str(target)).connect() as c:
        return c.exec_driver_sql('SELECT count(*) FROM p32_local_calls WHERE request_id=%s AND step_key=%s AND attempt=%s',(request_id,key,attempt)).scalar_one()

def snapshot(target):
    if not _exists(target):return {'requests':0}
    with engine_for(str(target)).connect() as c:
        rows=[dict(r) for r in c.exec_driver_sql('SELECT * FROM p32_local_calls ORDER BY started_at').mappings()]
    return {'requests':len(rows),'settled':sum(r['status']=='settled' for r in rows),
            'uncertain':sum(r['status']!='settled' for r in rows),'calls':rows}

def call(target,messages,choice,json_mode,schemas):
    from security.cloud_scope import configuration, approved_send, settings
    if configuration(target):
        from agent.rag_agent import _model_call
        from persistence.rag_budget import RagBudget
        with approved_send(target, messages):
            return _model_call(settings(target), RagBudget(target), messages, choice,
                               json_mode=json_mode, tools_enabled=bool(schemas), tool_definitions=schemas)
    config=route(target)
    if not config:raise ModelError('internal_model_unconfigured')
    step=current_step.get()
    if not step or step['database']!=str(target.resolve()):raise ModelError('local_model_context_invalid')
    if not _single.acquire(blocking=False):raise ModelError('local_model_busy')
    ident=None;started=time.monotonic()
    try:
        verify_model(config)
        from security.data_domains import check_request
        check_request(target,step['request_id'])
        counts=local_counts(target,step['request_id'])
        from security.data_domains import policy
        personal = (policy(target) or {}).get('data_domain') == 'internal_personal'
        subject_format = bool(__import__('re').fullmatch(r'format:subject:[1-4]', step['key']))
        complete_list_retry = step['key'] == 'format:complete-list-retry'
        reading_step = bool(__import__('re').fullmatch(r'format:read:[0-9]', step['key']))
        grounded_step = bool(__import__('re').fullmatch(r'format:(?:document|review|repair):[0-3]', step['key']))
        if subject_format or complete_list_retry or reading_step or grounded_step:
            if not personal:
                raise ModelError('rag_turn_limit')
        stage_key = step['key'] if subject_format or complete_list_retry or reading_step or grounded_step else 'format'
        stage=[r for r in counts if (r['step_key'].startswith('plan:') if step['key'].startswith('plan:')
                                    else r['step_key']==stage_key)]
        if sum(r['n'] for r in counts)>=(15 if personal else 7) or sum(r['n'] for r in stage)>=(6 if step['key'].startswith('plan:') else 1):
            raise ModelError('rag_turn_limit')
        rows=[];names={}
        for m in messages:
            row={'role':m['role'],'content':m.get('content') or ''}
            if m.get('tool_calls'):
                row['tool_calls']=[]
                for tc in m['tool_calls']:
                    names[tc['id']]=tc['function']['name']
                    row['tool_calls'].append({'function':{'name':tc['function']['name'],'arguments':json.loads(tc['function']['arguments'])}})
            if m['role']=='tool':row['tool_name']=names[m['tool_call_id']]
            rows.append(row)
        body={'model':MODEL,'messages':rows,'stream':False,'think':False,'keep_alive':'5m',
              'options':{'num_ctx':8192,'num_batch':128,'num_predict':1800 if personal else 900,'temperature':0.1,'seed':32}}
        if personal:
            body.update(truncate=False, shift=False)
        if schemas and choice!='none':
            body['tools']=schemas if not isinstance(choice,dict) else [s for s in schemas if s['function']['name']==choice['function']['name']]
        if isinstance(choice,dict):
            rows[-1]['content'] += ('\n\n本轮操作要求：先实际调用local_search，再回答。历史对话中的答案不能替代本轮检索。'
                '若问题承接上文，先从历史对话还原主题，把明确的主题名称放入query。现在只调用工具，不直接输出答案。')
        if json_mode:
            body['format']='json'
            if personal:
                allowed = set()
                def collect_keys(value):
                    if isinstance(value, dict):
                        if isinstance(value.get('key'), str): allowed.add(value['key'])
                        for child in value.values(): collect_keys(child)
                    elif isinstance(value, list):
                        for child in value: collect_keys(child)
                try: collect_keys(json.loads(rows[-1]['content']))
                except (ValueError, TypeError): pass
                citation_item = {'type':'string', **({'enum':sorted(allowed)} if allowed else {})}
                # Constrain the wire shape as well as the prompt. In particular,
                # reading notes cannot grow into an unbounded draft answer.
                body['format']={'type':'object','properties':{
                    'paragraphs':{'type':'array','maxItems':2 if reading_step else 8,'items':{
                        'type':'object','properties':{
                            'text':{'type':'string','maxLength':300 if reading_step else 1000},
                            'citations':{'type':'array','minItems':1,'maxItems':12,'items':citation_item}},
                        'required':['text','citations'],'additionalProperties':False}},
                    'unknowns':{'type':'array','maxItems':2,'items':{'type':'string','maxLength':150}}},
                    'required':['paragraphs','unknowns'],'additionalProperties':False}
                if grounded_step:
                    try: task=json.loads(rows[-1]['content']).get('task',{})
                    except (ValueError,TypeError):task={}
                    if task.get('objective') in {'recommend','list'} and not task.get('complete_requested'):
                        body['format']['properties']['paragraphs']['maxItems']=1
                if grounded_step and step['key'].startswith(('format:review:', 'format:repair:')):
                    body['format']['properties']['assessment'] = {
                        'type':'object', 'properties':{
                            'relevant':{'type':'boolean'}, 'evidence_sufficient':{'type':'boolean'},
                            'supported':{'type':'boolean'}, 'essential_coverage':{'type':'boolean'},
                            'scope':{'type':'string','enum':['complete','partial','none']},
                            'issues':{'type':'array','maxItems':5,'items':{'type':'string','maxLength':120}}},
                        'required':['relevant','evidence_sufficient','supported','essential_coverage','issues','scope'],
                        'additionalProperties':False}
                    body['format']['required'].append('assessment')
        if personal and step['key'] == 'plan:context':
            # Discussion interpretation has a different wire contract from answers.
            # Constrain identifiers to the server-provided current context only.
            try:
                context = json.loads(rows[-1]['content'])['discussion_state']['state']
                keys = [item['key'] for item in context['items'] if item.get('available', True)]
            except (ValueError, TypeError, KeyError):
                raise ModelError('local_model_context_invalid') from None
            body['format'] = {'type':'object','properties':{
                'relation':{'type':'string','enum':['new','followup','clarify']},
                'focus_keys':{'type':'array','maxItems':min(8,len(keys)),
                              'items':{'type':'string', **({'enum':keys} if keys else {})}},
                'query':{'type':'string','maxLength':900},
                'clarification':{'type':'string','maxLength':240},
                'intent':{'type':'string','enum':['current','broaden','new_topic','clarify']},
                'topic':{'type':'string','maxLength':120},
                'missing':{'type':'array','maxItems':2,'items':{'type':'string','enum':['subject','comparison_target']}}},
                'required':['relation','focus_keys','query','clarification','intent','topic','missing'], 'additionalProperties':False}
        payload=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()
        # Conservative Chinese/ASCII character bound as well as hard runtime context.
        if len(payload)>38000 or sum(len(m['content']) for m in rows)>10500:raise ModelError('rag_context_limit')
        ident=uuid4().hex
        with engine_for(str(target)).begin() as c:
            c.exec_driver_sql('''INSERT INTO p32_local_calls(id,request_id,step_key,attempt,model,digest,endpoint,status,payload_sha256,payload_bytes,started_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,'started',%s,%s,%s)''',
                (ident,step['request_id'],step['key'],step['attempt'],MODEL,config['digest'],ENDPOINT,sha256(payload).hexdigest(),len(payload),time.time()))
        with httpx.Client(trust_env=False,follow_redirects=False,timeout=httpx.Timeout(timeout_seconds(120 if personal else 45),connect=3)) as c:
            check_request(target,step['request_id'])
            if route(target)!=config:raise ModelError('space_state_stale')
            with c.stream('POST',ENDPOINT+'/api/chat',json=body) as response:
                if response.status_code!=200:raise ModelError('local_model_unavailable')
                data=json.loads(read_limited(response,160000,'local_model_invalid_response'))
        if not data.get('done') or data.get('done_reason')=='length':
            if personal:
                from pathlib import Path
                failure=runtime_root()/'private/answer-failures'
                failure.mkdir(parents=True,exist_ok=True)
                (failure/(ident+'.json')).write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            raise ModelError('local_model_output_limit')
        raw=data['message'];calls=[]
        for i,tc in enumerate(raw.get('tool_calls') or []):
            fn=tc['function']
            if not isinstance(fn['arguments'],dict):raise ModelError('rag_tool_arguments')
            calls.append({'id':ident+'_'+str(i),'type':'function','function':{'name':fn['name'],'arguments':json.dumps(fn['arguments'],ensure_ascii=False)}})
        msg={'role':'assistant','content':raw.get('content') or ''}
        if calls:msg['tool_calls']=calls
        usage={'prompt_tokens':data.get('prompt_eval_count',0),'completion_tokens':data.get('eval_count',0)}
        usage['total_tokens']=sum(usage.values())
        with engine_for(str(target)).begin() as c:
            c.exec_driver_sql('''UPDATE p32_local_calls SET status='settled',ended_at=%s,input_tokens=%s,output_tokens=%s,elapsed_ms=%s,load_duration_ns=%s,eval_duration_ns=%s WHERE id=%s''',
                (time.time(),usage['prompt_tokens'],usage['completion_tokens'],int((time.monotonic()-started)*1000),data.get('load_duration'),data.get('eval_duration'),ident))
        return msg,'tool_calls' if calls else 'stop',usage
    except (ModelError,httpx.HTTPError,ValueError,KeyError,TypeError) as error:
        code=error.code if isinstance(error,ModelError) else 'local_model_timeout' if isinstance(error,httpx.TimeoutException) else 'local_model_unavailable'
        if ident:
            with engine_for(str(target)).begin() as c:
                c.exec_driver_sql("UPDATE p32_local_calls SET status='uncertain',ended_at=%s,elapsed_ms=%s,error_code=%s WHERE id=%s",(time.time(),int((time.monotonic()-started)*1000),code,ident))
        raise ModelError(code) from None
    finally:_single.release()
