"""The single Agent orchestrator: explicit LangGraph nodes, bounded side effects."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime,timezone
import json,os,re,time
from pathlib import Path
from typing_extensions import TypedDict
from pydantic import ValidationError
from langgraph.graph import StateGraph,START,END
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langchain_core.messages import ToolMessage
from langsmith import tracing_context
from agent import rag_agent as a
from integrations.rag_langchain import GatewayChatModel, from_wire, wire, tools_for
from agent.rag_state import Store, StepUncertain, connect, assert_ready, STATE_VERSION
from integrations.llm_client import ModelError
from persistence.rag_budget import BudgetError
from persistence.postgres_store import is_postgres

class GraphState(TypedDict):
    data: dict

def validate_sources(sources,target,*,external_fresh=False):
    locals_=[s for s in sources if s.get('origin','local')=='local']
    if locals_:
        try: a.validate_evidence({'hits':locals_},target)
        except a.IndexUnavailable: raise ModelError('sources_changed') from None
        for source in locals_:
            document=a.get_document(target,source['document_id'])
            from integrations.local_model import evidence_allowed
            if not document or not evidence_allowed(target,document): raise ModelError('sources_changed')
    for source in sources:
        if source.get('origin')=='external':
            if not a._official_url(source['url']): raise ModelError('sources_changed')
            if external_fresh:
                collected=datetime.fromisoformat(source['collected_at']).timestamp()
                if time.time()-collected>110: raise ModelError('sources_changed')

def current_sources(state):
    return [dict(hit,origin='local') for _,hit in state['local'].values()]

def new_state(query,history,request_id,thread_id,deadline,web=False):
    provided={m.rstrip('.,;，。；:!?！？)]}】》') for m in re.findall(r'https?://[^\s<>"\']+',query)}
    urls=sorted(u for u in provided if a._official_url(u))
    years={int(y) for y in re.findall(r'20\d{2}',query)}
    messages=[{'role':'system','content':a.SYSTEM}]
    for row in (history or [])[-4:]:
        if row.get('role') in {'user','assistant'} and isinstance(row.get('content'),str):
            messages.append({'role':row['role'],'content':row['content'][:1200]})
    messages.append({'role':'user','content':query})
    return dict(state_version=STATE_VERSION,query=query,request_id=request_id,thread_id=thread_id,deadline=deadline,
        messages=messages,provided_urls=sorted(provided),query_urls=urls,requested_year=next(iter(years)) if len(years)==1 else None,
        explicit_web=a._explicit_web_request(query) or bool(provided),web_enabled=bool(web),local={},external={},url_map={},read_cache={},searched_local_queries=[],
        latest_local_year=None,force_finalize=False,web_notice=None,searches=0,reads=0,rounds=0,plan_calls=0,format_calls=0,
        model_calls=0,usage_total={},tool_names=[],answer=None,fail=None,route='plan',trace=[])

class Workflow:
    def __init__(self,target,budget,settings,store=None,request_id=None):
        self.target=target;self.budget=budget;self.settings=settings;self.store=store;self.request_id=request_id
    def step(self,state,key,payload,function):
        if self.store: return self.store.step(self.request_id,key,payload,state['deadline'],function)
        return function() # Explicit ephemeral mode for isolated SQLite compatibility/tests.
    def counts(self,state):
        return self.store.counts(self.request_id) if self.store else {'model':state['model_calls'],'planning':state['plan_calls'],'formatting':state['format_calls']}
    def build(self,saver):
        builder=StateGraph(GraphState)
        for name in ['scope','plan','tools','evidence','format','validate','success','failure']:
            builder.add_node(name,self.node(name)) # No RetryPolicy; side effects use receipts.
        builder.add_edge(START,'scope')
        builder.add_conditional_edges('scope',lambda s:'failure' if s['data']['fail'] else 'plan')
        builder.add_conditional_edges('plan',lambda s:s['data']['route'])
        builder.add_conditional_edges('tools',lambda s:'failure' if s['data']['fail'] else 'plan')
        builder.add_conditional_edges('evidence',lambda s:'failure' if s['data']['fail'] else 'format')
        builder.add_conditional_edges('format',lambda s:'failure' if s['data']['fail'] else 'validate')
        builder.add_conditional_edges('validate',lambda s:'failure' if s['data']['fail'] else 'success')
        builder.add_edge('success',END);builder.add_edge('failure',END)
        return builder.compile(checkpointer=saver)
    def node(self,name):
        def execute(state):
            data=deepcopy(state['data']);start=time.monotonic();status='ok'
            try:
                from security.data_domains import check_stamp, stamp
                if stamp(self.target):check_stamp(self.target,data)
                if data.get('state_version')!=STATE_VERSION: raise ModelError('rag_state_version')
                if name not in {'failure','success'} and time.time()>data['deadline']: raise ModelError('rag_time_limit')
                if name not in {'failure','scope'}: validate_sources(current_sources(data),self.target)
                getattr(self,name)(data)
            except StepUncertain:
                status='uncertain';raise
            except (ModelError,a.IndexUnavailable,ValidationError,ValueError,TypeError,KeyError) as error:
                status='error';data['fail']=getattr(error,'code','local_index_unavailable' if isinstance(error,a.IndexUnavailable) else 'invalid_citations');data['route']='failure'
            finally:
                data['trace']=(data['trace']+[{'node':name,'status':status,'elapsed_ms':int((time.monotonic()-start)*1000)}])[-40:]
                if self.store:self.store.event(self.request_id,name,status,int((time.monotonic()-start)*1000),self.counts(data))
            return {'data':data}
        return execute
    def scope(self,s):
        from integrations.local_model import require_model
        require_model(self.target)
        from integrations.local_model import route
        if route(self.target):
            if s['explicit_web']:
                from security.data_domains import require_egress
                require_egress('firecrawl_search',self.target)
            s['messages'][0]['content']=('你是合成通知本地助手。所有资料均为模拟通知、非学校实际政策。只允许local_search工具，禁止联网、云端和外发。'
                '必须先用local_search检索，再依据工具实际返回的摘录回答；承接上文须把主题带进检索词，新事实仍须本轮检索。'
                '保留否定条件、对象、地点、编号及PDF物理页。跨资料问题分别检索每个主题，不把两份资料混用。'
                '无依据不猜测。最终只输出JSON：{"paragraphs":[{"text":"中文Markdown回答","citations":["L1"]}],"unknowns":[]}。'
                '引用键只能来自本轮工具；无依据时paragraphs为空。')
        if not isinstance(s['query'],str) or not s['query'].strip() or len(s['query'])>1000: raise ModelError('rag_input_invalid')
        if s['provided_urls'] and not s['query_urls']: raise ModelError('official_url_required')
    def model(self,s,key,messages,choice='auto',json_mode=False,tools_enabled=True):
        def gateway(rows,tool_choice,json_mode,schemas):
            from integrations.local_model import route, call
            local=route(self.target)
            return self.step(s,key,{'messages':rows,'choice':tool_choice,'json':json_mode,'tools':bool(schemas)},
                lambda:call(self.target,rows,tool_choice,json_mode,schemas) if local else a._model_call(self.settings,self.budget,rows,tool_choice,json_mode=json_mode,tools_enabled=bool(schemas),tool_definitions=schemas))
        model=GatewayChatModel(self.settings.model,gateway)
        from integrations.local_model import route
        schemas=a.TOOLS[:1] if route(self.target) else a.TOOLS
        bound=model.bind_tools(schemas,tool_choice=choice,json_mode=json_mode) if tools_enabled else model.bind(tool_choice=choice,json_mode=json_mode)
        before=self.budget.snapshot()['model_requests']
        response=bound.invoke(from_wire(messages),config={'callbacks':[]})
        s['model_calls']+=self.budget.snapshot()['model_requests']-before
        if self.store:s['model_calls']=self.store.counts(self.request_id)['model']
        if response.usage_metadata:
            for key,value in {'prompt_tokens':response.usage_metadata['input_tokens'],'completion_tokens':response.usage_metadata['output_tokens'],'total_tokens':response.usage_metadata['total_tokens']}.items():
                s['usage_total'][key]=s['usage_total'].get(key,0)+value
        return response
    def plan(self,s):
        # Counts from receipts include uncertain and explicitly retried attempts.
        count=self.counts(s)['planning']
        if count>=a.MAX_TOOL_CALLS and not (self.store and self.store.done_step(self.request_id,'plan:'+str(s['plan_calls']))): raise ModelError('rag_turn_limit')
        final=s['force_finalize'] or s['plan_calls']>=a.MAX_TOOL_CALLS-1 or s['rounds']>=a.MAX_TOOL_ROUNDS
        if final:choice='none'
        elif s['plan_calls']==0:choice={'type':'function','function':{'name':'local_search'}}
        elif s['explicit_web'] and s['query_urls'] and s['reads']==0:choice={'type':'function','function':{'name':'read_url'}}
        elif s['explicit_web'] and not s['query_urls'] and s['searches']==0:choice={'type':'function','function':{'name':'web_search'}}
        elif s['searches']>0 and s['reads']==0 and s['url_map']:choice={'type':'function','function':{'name':'read_url'}}
        else:choice='auto'
        response=self.model(s,'plan:'+str(s['plan_calls']),s['messages'],choice,json_mode=final,tools_enabled=not final)
        s['plan_calls']+=1
        if not response.tool_calls:
            from integrations.local_model import route
            if isinstance(choice,dict) and route(self.target):raise ModelError('local_model_tools_not_called')
            s['answer']=response.content;s['route']='evidence';return
        from integrations.local_model import route
        serial_local=(route(self.target) and len(response.tool_calls)<=a.MAX_TOOL_ROUNDS-s['rounds']
                      and all(call['name']=='local_search' for call in response.tool_calls))
        if final or (len(response.tool_calls)!=1 and not serial_local): raise ModelError('rag_turn_limit' if final else 'rag_tool_arguments')
        if choice!='auto' and any(call['name']!=choice['function']['name'] for call in response.tool_calls): raise ModelError('rag_tool_arguments')
        if serial_local:s['pending_calls']=response.tool_calls
        s['messages']+=wire([response]);s['pending_call']=response.tool_calls[0];s['route']='tools'
    def tools(self,s):
        for call in s.get('pending_calls') or [s['pending_call']]:
            s['pending_call']=call
            self.one_tool(s)
        s.pop('pending_calls',None)
    def one_tool(self,s):
        if s['rounds']>=a.MAX_TOOL_ROUNDS: raise ModelError('rag_turn_limit')
        call=s['pending_call'];name=call['name'];args=call['args']
        s['rounds']+=1;s['tool_names'].append(name)
        def execute(name,params):
            def run():
                # The old query/body protections remain inside these operations.
                return a.execute_tool(s,self.target,self.budget,name,params)
            return self.step(s,'tool:'+str(s['rounds']),{'name':name,'args':params},run)
        tools=tools_for(execute,s)
        if name not in tools: raise ModelError('rag_tool_arguments')
        # Successful cached tool state is revalidated immediately after restoration.
        update=tools[name].invoke(args,config={'callbacks':[]})
        s.update(update)
        validate_sources(current_sources(s),self.target)
        s['messages']+=wire([ToolMessage(json.dumps(update['output'],ensure_ascii=False,separators=(',',':'))[:18000],tool_call_id=call['id'])])
    def evidence(self,s): s.update(a.prepare_evidence(s,self.target))
    def format(self,s):
        if self.counts(s)['formatting']>=1 and not (self.store and self.store.done_step(self.request_id,'format')): raise ModelError('rag_turn_limit')
        from integrations.local_model import route
        request=a.format_request(s)
        if route(self.target):
            request=[{'role':'system','content':('根据本轮evidence回答question。全部为模拟通知、非学校实际政策。只依据摘录，逐字核对名称、楼层、编号、否定及页码；不得改写地点或编号。'
                '分别回答各主题。不要混用不同资料条件。用简洁中文Markdown，保留适用对象及否定条件。无需转述未询问事项。'
                '仅输出JSON：{"paragraphs":[{"text":"Markdown回答","citations":["L1"]}],"unknowns":[]}。'
                'citations使用支持本段事实的evidence.key。无依据时paragraphs为空，unknowns说明本轮未检索到依据，不得断言学校未发布。')},
                {'role':'user','content':json.dumps({'question':s['query'],'evidence':s['evidence']},ensure_ascii=False,separators=(',',':'))}]
        response=self.model(s,'format',request,'none',json_mode=True,tools_enabled=False)
        if response.tool_calls: raise ModelError('invalid_citations')
        s['answer']=response.content;s['format_calls']+=1
    def validate(self,s):
        result=a.validate_answer(s,self.target,self.budget,self.settings.model)
        validate_sources(result['sources'],self.target,external_fresh=True)
        s['result']=result
    def success(self,s): pass
    def failure(self,s):
        code=s.get('fail') or 'invalid_citations'
        if self.store:s['model_calls']=self.counts(s)['model']
        s['result']=a._result(s['query'],'error',a._message(code),[],[],[],self.settings.model,s['model_calls'],s['usage_total'],code,s['tool_names'],self.budget.snapshot())
        if code=='internal_model_unconfigured':s['result']['model']=None

def error_result(query,code,model=None,budget=None):
    return a._result(query,'error',a._message(code),[],[],[],model,0,{},code,[],budget or {'status':'not_sent'})

def ask(query,db_path,history=None,*,request_id=None,thread_id=None,explicit_retry=False,web=False):
    # Disable inherited LangSmith tracing too. No framework SDK remote client is constructed.
    from security.data_domains import space_context
    with space_context(db_path),tracing_context(enabled=False):
        return _ask(query,db_path,history,request_id=request_id,thread_id=thread_id,explicit_retry=explicit_retry,web=web)

def _ask(query,db_path,history,*,request_id,thread_id,explicit_retry,web=False):
    try:
        from integrations.local_model import route, require_model, settings_for
        local=route(db_path)
        settings=settings_for(db_path) if local else a.Settings.load();budget=a.RagBudget(db_path) if is_postgres(db_path) else a.RagBudget()
        persistent=is_postgres(db_path);store=Store(db_path) if persistent else None
        if persistent:
            assert_ready(db_path)
            if not request_id:
                ids=store.create(query,thread_id=thread_id);request_id=ids['request_id'];thread_id=ids['thread_id']
            row=store.get(request_id,thread_id)
            if row['query']!=query: raise ModelError('rag_step_conflict')
        with ExitStack() as stack:
            if store:
                stack.enter_context(store.lock(thread_id))
                # Read again under the thread lock: a concurrent completed request may have arrived.
                row=store.get(request_id,thread_id)
                if row['status']=='done':
                    require_model(db_path)
                    result=json.loads(row['result_json']);validate_sources(result['sources'],db_path,external_fresh=True)
                    validate_sources(result['retrieval']['hits'],db_path)
                    if local and result['retrieval'].get('retrieval_mode') not in {'hybrid', 'conversation_focus'}:
                        result['retrieval'].update(retrieval_mode='bm25',embedding_status='embedding_disabled',embedding_usage={})
                    result['agent']['reused_completed']=True;result['agent']['budget']=budget.snapshot();return result
                if explicit_retry: store.retry(request_id)
                deadline=store.started(request_id)
                saver=PostgresSaver(stack.enter_context(connect(db_path)))
                safe_history=[]
                for turn in store.history(thread_id):
                    try:validate_sources(turn['sources'],db_path,external_fresh=True)
                    except ModelError:continue
                    safe_history+=[{'role':'user','content':turn['query']},{'role':'assistant','content':turn['answer']}]
                history=safe_history
            else:
                request_id=request_id or __import__('uuid').uuid4().hex;thread_id=thread_id or request_id
                deadline=time.time()+110;saver=InMemorySaver()
            if web:
                # The public-web batch is scoped to this turn only; it never widens model egress.
                from security import web_scope
                stack.enter_context(web_scope.session(db_path))
            flow=Workflow(db_path,budget,settings,store,request_id);graph=flow.build(saver)
            config={'configurable':{'thread_id':request_id},'recursion_limit':40,'callbacks':[]}
            saved=graph.get_state(config)
            from security.data_domains import stamp, check_stamp
            if saved.values:check_stamp(db_path,saved.values['data'])
            inputs=None if saved.values else {'data':dict(new_state(query,history,request_id,thread_id,deadline,web=web),**stamp(db_path))}
            data=graph.invoke(inputs,config,durability='sync')['data']
            result=data.get('result') or error_result(query,data.get('fail') or 'invalid_citations',settings.model,budget.snapshot())
            if result['status']=='ok':validate_sources(result['sources'],db_path,external_fresh=True)
            # Source verification and checkpoint I/O also consume the answer's
            # total budget. A late valid draft must not become a success.
            if time.time()>data['deadline']:
                result=a._result(query,'error',a._message('rag_time_limit'),[],[],[],settings.model,
                    data['model_calls'],data['usage_total'],'rag_time_limit',data['tool_names'],budget.snapshot())
            result['agent'].update(orchestrator='langgraph-stategraph',state_version=STATE_VERSION,thread_id=thread_id,request_id=request_id,
                persistence='postgresql' if store else 'ephemeral-test',nodes=data['trace'],tool_rounds=data['rounds'],planning_calls=data['plan_calls'],formatting_calls=data['format_calls'])
            if local:
                cloud = local.get('generation_mode') == 'cloud'
                result['agent'].update(model_location='cloud' if cloud else 'local',
                    local_model_requests=0 if cloud else result['agent']['model_requests'],
                    cloud_model_requests=result['agent']['model_requests'] if cloud else 0)
                if result['retrieval'].get('retrieval_mode') not in {'hybrid', 'conversation_focus'}:
                    result['retrieval'].update(retrieval_mode='bm25',embedding_status='embedding_disabled',embedding_usage={})
            if store:store.completed(request_id,result)
            return result
    except StepUncertain as error:
        store.block(request_id,error.code)
        result=error_result(query,error.code,settings.model,budget.snapshot())
        count=store.counts(request_id)['model'];result['model_called']=count>0;result['agent']['model_requests']=count
        result['agent'].update(orchestrator='langgraph-stategraph',request_id=request_id,thread_id=thread_id,requires_explicit_retry=True)
        return result
    except (ModelError,BudgetError) as error:
        result=error_result(query,error.code)
        result['agent'].update(orchestrator='langgraph-stategraph',request_id=request_id,thread_id=thread_id)
        # A pre-send refusal still has to become a stored failure, otherwise the
        # turn stays "running" forever and the UI can only show "paused".
        if store:
            try:store.completed(request_id,result)
            except ModelError:pass
        return result
