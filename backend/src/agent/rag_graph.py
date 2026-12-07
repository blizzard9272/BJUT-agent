"""The single Agent orchestrator: explicit LangGraph nodes, bounded side effects."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime,timezone
import json,re,time
from pathlib import Path
from typing_extensions import Annotated, TypedDict
from pydantic import ValidationError
from langgraph.graph import StateGraph,START,END
from langgraph.types import Send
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
from agent import cloud_intent
from agent import answer_pack as pack_mod
from agent.cloud_intent import (GRAPH_VERSION as CANDIDATE_GRAPH_VERSION,
                                STEP3_GRAPH_VERSION,
                                RETRIEVAL_GRAPH_VERSION,
                                INTENT_GRAPH_VERSION, LEGACY_GRAPH_VERSION)

CANDIDATE_MAX_RETRIEVAL_BATCHES = 2
CANDIDATE_MAX_ANSWER_CALLS = 1
CANDIDATE_MAX_SEMANTIC_REVIEW_CALLS = 1
CANDIDATE_MAX_CORRECTION_CALLS = 1


def reduce_branch_results(current, update):
    """Reducer keyed by task_id; retries are idempotent and conflicts fail closed."""
    merged = {}
    for raw in [*(current or []), *(update or [])]:
        value = cloud_intent.BranchResult.model_validate(raw).model_dump()
        previous = merged.get(value['task_id'])
        if previous is None or previous == value:
            merged[value['task_id']] = value
        else:
            merged[value['task_id']] = cloud_intent.BranchResult(
                task_id=value['task_id'], status='failed', evidence=[],
                detail_code='branch_result_conflict').model_dump()
    return [merged[key] for key in sorted(merged)]


def intent_from_metadata(metadata):
    """Read both current metadata and step-one checkpoints created before routing fields."""
    value={key:item for key,item in (metadata or {}).items() if key!='tasks'}
    if 'relation' not in value:
        value['relation']=('clarify' if value.get('needs_clarification') else
                           'followup' if value.get('is_followup') else 'new')
    value.setdefault('focus_keys',[])
    value.setdefault('query_type','fact')
    return cloud_intent.IntentOutput.model_validate(value)


_COVERAGE_RANK={'covered':3,'partial':2,'related':1,'missing':0}


def coverage_summary(asked,rows):
    """Aggregate per-item status across evidence; a body may only cover part."""
    asked=list(asked or [])
    statuses={}
    for row in rows or []:
        for item,status in cloud_intent.coverage_statuses(row).items():
            if item not in asked or status=='missing':continue
            if _COVERAGE_RANK.get(status,-1)>_COVERAGE_RANK.get(statuses.get(item),-1):
                statuses[item]=status
    return {'asked':asked,
            'covered':[item for item in asked if statuses.get(item)=='covered'],
            'partial':[item for item in asked if statuses.get(item)=='partial'],
            'related':[item for item in asked if statuses.get(item)=='related'],
            'missing':[item for item in asked if item not in statuses]}


class GraphState(TypedDict):
    data: dict


class CandidateGraphState(TypedDict, total=False):
    data: dict
    dispatch_task: dict
    screening_context: dict
    deadline: float
    branch_results: Annotated[list[dict], reduce_branch_results]

def validate_sources(sources,target,*,external_fresh=False):
    locals_=[s for s in sources if s.get('origin','local')=='local']
    standard=[]
    for source in locals_:
        candidate=source.get('_candidate_evidence')
        if isinstance(candidate,dict):
            try: cloud_intent.validate_evidence_version(candidate,target)
            except ValueError: raise ModelError('sources_changed') from None
        else: standard.append(source)
    if standard:
        try: a.validate_evidence({'hits':standard},target)
        except a.IndexUnavailable: raise ModelError('sources_changed') from None
        for source in standard:
            document=a.get_document(target,source['document_id'])
            from integrations.local_model import evidence_allowed
            if not document or not evidence_allowed(target,document): raise ModelError('sources_changed')
    for source in sources:
        if source.get('origin')=='external':
            if not a._official_url(source['url']): raise ModelError('sources_changed')
            if source.get('_candidate_evidence'): continue
            if external_fresh:
                collected=datetime.fromisoformat(source['collected_at']).timestamp()
                if time.time()-collected>110: raise ModelError('sources_changed')

def current_sources(state):
    return [dict(hit,origin='local') for _,hit in state['local'].values()]

def new_state(query,history,request_id,thread_id,deadline,web=False,graph_version=LEGACY_GRAPH_VERSION,routing=None):
    provided={m.rstrip('.,;，。；:!?！？)]}】》') for m in re.findall(r'https?://[^\s<>"\']+',query)}
    urls=sorted(u for u in provided if a._official_url(u))
    years={int(y) for y in re.findall(r'20\d{2}',query)}
    messages=[{'role':'system','content':a.SYSTEM}]
    for row in (history or [])[-4:]:
        if row.get('role') in {'user','assistant'} and isinstance(row.get('content'),str):
            messages.append({'role':row['role'],'content':row['content'][:1200]})
    messages.append({'role':'user','content':query})
    return dict(state_version=STATE_VERSION,graph_version=graph_version,query=query,request_id=request_id,thread_id=thread_id,deadline=deadline,
        messages=messages,provided_urls=sorted(provided),query_urls=urls,requested_year=next(iter(years)) if len(years)==1 else None,
        explicit_web=a._explicit_web_request(query) or bool(provided),web_enabled=bool(web),routing=routing,
        routing_program={},local={},external={},url_map={},read_cache={},searched_local_queries=[],
        latest_local_year=None,force_finalize=False,web_notice=None,searches=0,reads=0,rounds=0,plan_calls=0,format_calls=0,
        model_calls=0,intent_calls=0,semantic_review_calls=0,correction_calls=0,
        usage_total={},tool_names=[],answer=None,fail=None,route='plan',trace=[],
        intent=None,retrieval_tasks=[],
        screening_history=[row['content'][:1200] for row in (history or [])[-4:]
                           if row.get('role') == 'user' and isinstance(row.get('content'), str)])

class Workflow:
    def __init__(self,target,budget,settings,store=None,request_id=None):
        self.target=target;self.budget=budget;self.settings=settings;self.store=store;self.request_id=request_id
    def step(self,state,key,payload,function):
        if self.store: return self.store.step(self.request_id,key,payload,state['deadline'],function)
        return function() # Explicit ephemeral mode for isolated SQLite compatibility/tests.
    def counts(self,state):
        return self.store.counts(self.request_id) if self.store else {
            'model':state['model_calls'],'planning':state['plan_calls'],
            'formatting':state['format_calls'],
            'semantic_review':state.get('semantic_review_calls',0),
            'correction':state.get('correction_calls',0)}
    def build_legacy(self,saver):
        return self._build(saver, with_intent=False)
    def build_intent_candidate(self,saver):
        """Frozen step-one topology for unfinished cloud-intent-v1 requests."""
        return self._build(saver, with_intent=True)
    def _build_candidate(self,saver,*,with_semantic_review,with_routing=False):
        """Build the accepted retrieval graph with optional v3/v4 tails."""
        self.review_tail=bool(with_semantic_review)
        builder=StateGraph(CandidateGraphState)
        names=['scope','intent','prepare_dispatch','collect_results','merge_evidence',
                     'supplement_evidence','decide_coverage','candidate_answer',
                     'candidate_validate','plan','tools','evidence','format','validate',
                     'success','failure']
        if with_semantic_review:names+=['semantic_review','candidate_correct','answer_correct']
        if with_routing:names+=['knowledge_answer']
        for name in names:
            builder.add_node(name,self.candidate_node(name) if name=='collect_results' else self.node(name))
        builder.add_node('retrieval_worker',self.retrieval_worker)
        builder.add_edge(START,'scope')
        builder.add_conditional_edges('scope',lambda s:'failure' if s['data']['fail'] else 'intent')
        builder.add_conditional_edges('intent',self.after_candidate_intent)
        if with_routing:
            builder.add_conditional_edges('knowledge_answer',self.after_knowledge_answer,
                                          ['prepare_dispatch','success','failure'])
        builder.add_conditional_edges('prepare_dispatch',self.dispatch_sends,
                                      ['retrieval_worker','candidate_answer','failure'])
        builder.add_edge('retrieval_worker','collect_results')
        builder.add_conditional_edges('collect_results',
                                      lambda s:'failure' if s['data']['fail'] else 'merge_evidence')
        builder.add_conditional_edges('merge_evidence',
                                      lambda s:'failure' if s['data']['fail'] else 'supplement_evidence')
        builder.add_conditional_edges('supplement_evidence',
                                      lambda s:'failure' if s['data']['fail'] else 'decide_coverage')
        builder.add_conditional_edges('decide_coverage',
                                      lambda s:'failure' if s['data']['fail'] else s['data']['candidate_route'])
        builder.add_edge('candidate_answer','candidate_validate')
        if with_semantic_review:
            builder.add_conditional_edges('candidate_validate',self.after_candidate_validate,
                                          ['answer_correct','semantic_review','success','failure'])
            builder.add_conditional_edges('semantic_review',self.after_semantic_review,
                                          ['candidate_correct','success','failure'])
            builder.add_edge('candidate_correct','candidate_validate')
            builder.add_edge('answer_correct','candidate_validate')
        else:
            builder.add_conditional_edges('candidate_validate',lambda s:'failure' if s['data']['fail'] else 'success')
        # Clarification and the frozen step-three knowledge path keep the step-one route.
        builder.add_conditional_edges('plan',lambda s:s['data']['route'])
        builder.add_conditional_edges('tools',lambda s:'failure' if s['data']['fail'] else 'plan')
        builder.add_conditional_edges('evidence',lambda s:'failure' if s['data']['fail'] else 'format')
        builder.add_conditional_edges('format',lambda s:'failure' if s['data']['fail'] else 'validate')
        builder.add_conditional_edges('validate',lambda s:'failure' if s['data']['fail'] else 'success')
        builder.add_edge('success',END);builder.add_edge('failure',END)
        return builder.compile(checkpointer=saver)
    def build_candidate(self,saver):
        """Fourth-step graph: program-owned routing plus bounded semantic review."""
        return self._build_candidate(saver,with_semantic_review=True,with_routing=True)
    def build_step3_candidate(self,saver):
        """Frozen third-step topology for unfinished cloud-multisource-v3 requests."""
        return self._build_candidate(saver,with_semantic_review=True)
    def build_retrieval_candidate(self,saver):
        """Frozen second-step topology for unfinished cloud-multisource-v2 requests."""
        return self._build_candidate(saver,with_semantic_review=False)
    def build(self,saver,graph_version=LEGACY_GRAPH_VERSION):
        if graph_version in cloud_intent.AUTO_ROUTING_GRAPHS:return self.build_candidate(saver)
        if graph_version==STEP3_GRAPH_VERSION:return self.build_step3_candidate(saver)
        if graph_version==RETRIEVAL_GRAPH_VERSION:return self.build_retrieval_candidate(saver)
        if graph_version==INTENT_GRAPH_VERSION:return self.build_intent_candidate(saver)
        if graph_version!=LEGACY_GRAPH_VERSION:raise ModelError('rag_state_version')
        return self.build_legacy(saver)
    def _build(self,saver,with_intent):
        builder=StateGraph(GraphState)
        names=['scope']+(['intent'] if with_intent else [])+['plan','tools','evidence','format','validate','success','failure']
        for name in names:
            builder.add_node(name,self.node(name)) # No RetryPolicy; side effects use receipts.
        builder.add_edge(START,'scope')
        builder.add_conditional_edges('scope',lambda s:'failure' if s['data']['fail'] else ('intent' if with_intent else 'plan'))
        if with_intent:
            builder.add_conditional_edges('intent',lambda s:'failure' if s['data']['fail'] else 'plan')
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
    def candidate_node(self,name):
        """Node wrapper that exposes reducer output only to the batch collector."""
        def execute(state):
            data=deepcopy(state['data'])
            data['_reducer_results']=deepcopy(state.get('branch_results') or [])
            start=time.monotonic();status='ok'
            try:
                if time.time()>data['deadline']:raise ModelError('rag_time_limit')
                getattr(self,name)(data)
            except StepUncertain:
                status='uncertain';raise
            except (ModelError,a.IndexUnavailable,ValidationError,ValueError,TypeError,KeyError) as error:
                status='error';data['fail']=getattr(error,'code','local_index_unavailable' if isinstance(error,a.IndexUnavailable) else 'invalid_citations');data['route']='failure'
            finally:
                data.pop('_reducer_results',None)
                data['trace']=(data['trace']+[{'node':name,'status':status,'elapsed_ms':int((time.monotonic()-start)*1000)}])[-40:]
                if self.store:self.store.event(self.request_id,name,status,int((time.monotonic()-start)*1000),self.counts(data))
            return {'data':data}
        return execute

    @staticmethod
    def after_candidate_intent(state):
        data=state['data']
        if data.get('fail'):return 'failure'
        intent=data.get('intent') or {}
        if data.get('conversation_clarification'):return 'plan'
        if intent.get('answer_mode')=='knowledge':
            # v4 owns a direct knowledge answer; frozen graphs keep step-one plan.
            return 'knowledge_answer' if data.get('routing') is not None else 'plan'
        return 'prepare_dispatch'

    @staticmethod
    def after_knowledge_answer(state):
        data=state['data']
        if data.get('fail'):return 'failure'
        return data.get('knowledge_route','success')

    @staticmethod
    def web_available(target):
        """Program-side authorization check; quota exhaustion stays branch-local."""
        from security import web_scope
        try:
            return web_scope.configuration(target) is not None
        except (ModelError,OSError,ValueError):
            return False

    def _task_seeds(self,s,intent,*,branches,round_no=1,items=None):
        """Keep an explicitly supplied official URL in the web task.

        The intent model is allowed to rewrite the question, but the URL itself
        is a program-owned read target and must survive that rewrite.
        """
        tasks=cloud_intent.task_seeds(s['request_id'],intent,round_no=round_no,
                                      branches=branches,items=items)
        if s.get('graph_version') == cloud_intent.EVIDENCE_GRAPH_VERSION:
            original = s.get('original_query') or s['query']
            reading = cloud_intent.ReadingRequest(original_query=original,
                summary=intent.query_type == 'overview', document_ids=(s.get('conversation_focus_ids') or [])[:4])
            tasks = [task.model_copy(update={'reading': reading}) if task.branch == 'local' else task for task in tasks]
        urls=sorted(set(s.get('query_urls') or []))
        if not urls or 'web' not in branches:
            return tasks
        kept=[]
        for task in tasks:
            if task.branch=='web' and not all(url in task.query for url in urls):
                query=(' '.join(urls) + ' ' + task.query)[:1000]
                task=cloud_intent.retrieval_tasks(
                    s['request_id'],query=query,items=task.items,
                    branches=['web'],round_no=task.round_no)[0]
            kept.append(task)
        return kept

    def prepare_dispatch(self,s):
        intent=intent_from_metadata(s.get('intent'))
        if not s.get('retrieval_batch_no'):
            routing=s.get('routing')
            if routing is None:
                branches=cloud_intent.program_branches(
                    intent,web_enabled=bool(s.get('web_enabled')),
                    explicit_web=bool(s.get('explicit_web') or s.get('query_urls')))
                reason='frozen_step3'
                available=bool(s.get('web_enabled'))
            else:
                available=self.web_available(self.target)
                branches=cloud_intent.program_branches(
                    intent,web_enabled=True,routing=routing,web_available=available,
                    explicit_web=bool(s.get('explicit_web') or s.get('query_urls')))
                reason=cloud_intent.routing_reason(
                    intent,routing=routing,branches=branches,web_available=available,
                    explicit_web=bool(s.get('explicit_web') or s.get('query_urls')))
            s['routing_program']={'mode':routing or 'frozen','reason':reason,
                                  'web_available':available}
            if (routing=='auto' and not available
                    and (s.get('explicit_web') or s.get('query_urls')
                         or cloud_intent.time_sensitive(intent))):
                s['routing_program']['web_notice']=(
                    '官网未核实：本轮联网检索不可用；以下回答仅依据本地资料。')
            s['retrieval_tasks']=[task.model_dump() for task in self._task_seeds(
                s,intent,branches=branches)]
            s['retrieval_batch_no']=1
        tasks=[cloud_intent.RetrievalTask.model_validate(task) for task in s.get('retrieval_tasks') or []]
        if not tasks:
            s['candidate_route']='candidate_answer';return
        if any(task.round_no!=s['retrieval_batch_no'] for task in tasks):
            raise ModelError('rag_step_conflict')
        s['batch_expected_task_ids']=sorted(task.task_id for task in tasks)
        dispatched=dict(s.get('dispatched_tasks') or {})
        for task in tasks:dispatched[task.task_id]=task.model_dump()
        s['dispatched_tasks']=dispatched
        fragments=[row['excerpt'] for row in s.get('merged_evidence') or []
                   if row.get('excerpt') and row.get('source_kind')!='public_web']
        prior=[value for value in s.get('screening_history') or [] if str(value).strip()]
        has_material=bool(prior or fragments)
        s['web_screening_context']={
            'prior_user_messages':prior[:16], 'private_fragments':fragments[:24],
            'confirmed_empty':not has_material}

    @staticmethod
    def dispatch_sends(state):
        data=state['data']
        if data.get('fail'):
            return 'failure'
        if not data.get('retrieval_tasks'):
            return 'candidate_answer'
        return [Send('retrieval_worker',{
            'dispatch_task':task,
            'screening_context':data['web_screening_context'],
            'deadline':data['deadline'],
        }) for task in data['retrieval_tasks']]

    def retrieval_worker(self,state):
        task=cloud_intent.RetrievalTask.model_validate(state['dispatch_task'])
        payload={'task':task.model_dump()}
        if task.branch=='web':
            payload['screening_context']=state.get('screening_context')
        key=f"retrieval:{task.round_no}:{task.task_id}"
        def run():
            if task.branch=='local':
                from agent.local_retrieval_graph import run_local_retrieval
                return run_local_retrieval(task,self.target).model_dump()
            from agent.web_retrieval_graph import retrieve_web_task
            return retrieve_web_task(task,self.target,self.budget,
                                     screening_context=state.get('screening_context')).model_dump()
        try:
            result=(self.store.step(self.request_id,key,payload,state['deadline'],run)
                    if self.store else run())
        except StepUncertain:
            raise
        except (ModelError,ValidationError,ValueError,TypeError,KeyError) as error:
            result=cloud_intent.BranchResult(
                task_id=task.task_id,status='failed',evidence=[],
                detail_code=getattr(error,'code','retrieval_worker_failed')).model_dump()
        return {'branch_results':[result]}

    def collect_results(self,s):
        expected=set(s.get('batch_expected_task_ids') or [])
        values={row['task_id']:cloud_intent.BranchResult.model_validate(row)
                for row in s.get('_reducer_results') or []}
        if expected-set(values):raise ModelError('retrieval_batch_incomplete')
        current=[values[key] for key in sorted(expected)]
        if any(row.detail_code=='branch_result_conflict' for row in current):
            raise ModelError('rag_step_conflict')
        all_results={row.task_id:row for row in
                     [cloud_intent.BranchResult.model_validate(value)
                      for value in s.get('branch_results') or []]}
        all_results.update({row.task_id:row for row in current})
        s['branch_results']=[all_results[key].model_dump() for key in sorted(all_results)]
        s['latest_branch_results']=[row.model_dump() for row in current]
        tasks=s.get('dispatched_tasks') or {}
        for row in current:
            branch=(tasks.get(row.task_id) or {}).get('branch')
            if branch:s['tool_names'].append(branch+'_retrieval')

    def merge_evidence(self,s):
        exact={};identity_versions={};conflicts=[]
        for result in s.get('branch_results') or []:
            value=cloud_intent.BranchResult.model_validate(result)
            for record in value.evidence:
                cloud_intent.validate_evidence_version(record,self.target)
                row=record.model_dump()
                key=(record.source_kind,record.source_identity,record.version_or_url,
                     record.locator,record.fingerprint,record.excerpt)
                if key in exact:
                    exact[key]['covered_items']=list(dict.fromkeys(
                        exact[key]['covered_items']+row['covered_items']))
                    exact[key]['related_items']=list(dict.fromkeys(
                        exact[key]['related_items']+row['related_items']))
                    exact[key]['coverage']=cloud_intent.merge_coverage(
                        exact[key]['coverage'],row['coverage'])
                    continue
                conflict_key=(record.source_kind,record.source_identity,record.locator)
                prior=identity_versions.get(conflict_key)
                if prior and prior!=key:
                    conflicts.append({'source_identity':record.source_identity,
                                      'locator':record.locator})
                identity_versions[conflict_key]=key
                exact[key]=row
        merged=list(exact.values())
        merged.sort(key=lambda row:(row['source_kind'],row['source_identity'],row['version_or_url'],
                                    (row.get('page_number') or 0, row['offsets'][0]) if row.get('offsets') else (0,-1),
                                    row['locator'],row.get('fingerprint') or ''))
        for index,row in enumerate(merged,1):row['key']=f'E{index}'
        asked=list((s.get('intent') or {}).get('asked_items') or [])
        s['merged_evidence']=merged
        s['evidence_conflicts']=conflicts
        s['coverage']=coverage_summary(asked,merged)

    def supplement_evidence(self,s):
        """Re-evaluate already returned body text before authorizing another batch."""
        from agent.local_retrieval_graph import item_status
        coverage=s.get('coverage') or {}
        asked=list(coverage.get('asked') or [])
        for row in s.get('merged_evidence') or []:
            statuses=cloud_intent.coverage_statuses(row)
            additions={}
            for item in asked:
                status=item_status(item,row['excerpt'])
                if status=='missing':
                    continue
                if _COVERAGE_RANK.get(status,-1)>_COVERAGE_RANK.get(statuses.get(item),-1):
                    additions[item]=status
            if not additions:continue
            row['coverage']=cloud_intent.merge_coverage(
                row.get('coverage') or [],
                [{'item':item,'status':status} for item,status in additions.items()])
            statuses=cloud_intent.coverage_statuses(row)
            row['covered_items']=[item for item in asked if statuses.get(item)=='covered']
            row['related_items']=[item for item in asked if statuses.get(item) in {'partial','related'}]
        s['coverage']={**coverage_summary(asked,s.get('merged_evidence') or []),
                       'existing_body_rechecked':True}

    def decide_coverage(self,s):
        coverage=s.get('coverage') or {}
        # A body that merely mentions the subject still leaves the asked value
        # unproven, so a factual item may justify one bounded extra batch.
        missing=list(dict.fromkeys([*(coverage.get('missing') or []),
                                    *(coverage.get('partial') or [])]))
        if (not missing or int(s.get('retrieval_batch_no') or 1)>=CANDIDATE_MAX_RETRIEVAL_BATCHES):
            s['candidate_route']='candidate_answer';return
        tasks=s.get('dispatched_tasks') or {}
        branches=[]
        for raw in s.get('latest_branch_results') or []:
            result=cloud_intent.BranchResult.model_validate(raw)
            branch=(tasks.get(result.task_id) or {}).get('branch')
            if branch and result.status in {'hit','no_result'}:branches.append(branch)
        branches=list(dict.fromkeys(branches))
        if s.get('routing')=='auto':
            attempted={task.get('branch') for task in tasks.values() if isinstance(task,dict)}
            if 'web' not in attempted and self.web_available(self.target):
                # Local evidence left an item uncovered: one bounded official-site
                # supplement.  A restricted/failed web branch is never retried.
                branches.append('web')
                s['routing_program']={**(s.get('routing_program') or {}),
                    'reason':'auto_local_missing','upgraded':True,'web_available':True}
        branches=list(dict.fromkeys(branches))
        if not branches:
            s['candidate_route']='candidate_answer';return
        intent=intent_from_metadata(s.get('intent'))
        next_round=int(s.get('retrieval_batch_no') or 1)+1
        s['retrieval_tasks']=[task.model_dump() for task in self._task_seeds(
            s,intent,round_no=next_round,branches=branches,items=missing)]
        s['retrieval_batch_no']=next_round
        s['candidate_route']='prepare_dispatch'

    def candidate_answer(self,s):
        evidence=s.get('merged_evidence') or []
        coverage=s.get('coverage') or {}
        asked=list(coverage.get('asked') or [])
        query_object=(s.get('intent') or {}).get('query_object') or ''
        evidence_mode = s.get('graph_version') == cloud_intent.EVIDENCE_GRAPH_VERSION
        query_type=(s.get('intent') or {}).get('query_type') or 'fact'
        summary = evidence_mode and query_type == 'overview'
        if not evidence:
            gaps = [*(coverage.get('missing') or []), *(coverage.get('partial') or [])]
            s['candidate_raw_answer'] = {'paragraphs': [], 'unknowns': [
                '本轮证据不足：' + ('、'.join(gaps) if gaps else '未检索到可核对正文。')]}
            return
        if self.counts(s).get('formatting',0)>=CANDIDATE_MAX_ANSWER_CALLS:
            raise ModelError('rag_turn_limit')
        prompt=('你是校内资料问答助手，只依据给定证据作答，不得补充证据以外的信息。\n'
            '1. 依据coverage和可核验原文；每条事实性结论必须能在引用的原文中找到对应表述。'
            'covered、partial、related、missing均为程序匹配提示，不代替核对原文；不能仅凭标签断定日期、费用、资格、对象、地点、方式等具体结论。\n'
            '2. 每个事实性结论都必须引用支持它的证据key。\n'
            '3. 日期必须与事项用途一致：报名截止、网上确认截止、统计截止是不同用途，不能互相替代；'
            '文件标题/版本/招生年度与问题对象不一致时，不得把该段当作指定文件的结论。\n'
            '4. 原文确实未说明的事项在unknowns中写明待核实；原文已有直接表述时可据实回答，不因程序标为missing而否定原文，不得用其他主题的段落代替。\n'
            '5. discovery（发现类）：可以列出相关候选活动或通知，但必须由原文说明其类别、参加对象、状态与限制。'
            '类别必须如实，训练营、培训、讲座不得称为比赛，比赛也不得称为训练营。\n'
            '6. overview（概述类）：只概述证据中目标资料的正文内容，不扩展到其他资料；引用该资料原文。\n'
            '7. 涉及“近期、可以参加、仍可报名”时，用as_of与原文时间判断：已过期的活动只能作为历史参考，'
            '不得声称仍可报名；没有可确认的新活动时，明确说明检索范围与信息不足之处。\n'
            '8. 每段citations至少一项，不得编造或使用不存在的key；同一结论涉及多份资料时并列引用，'
            '版本或结论冲突时并列说明、不自行裁决。\n'
            '9. 只有完全没有可核对结论时paragraphs才为空，并在unknowns逐项说明缺什么。\n'
            '输出严格JSON，只含paragraphs与unknowns，符合以下Schema：'
            +json.dumps(cloud_intent.AnswerOutput.model_json_schema(),ensure_ascii=False,
                        separators=(',',':')))
        if any(row.get('media_notes') for row in evidence):
            prompt += ('\n若证据包含media_notes（关联配图人工说明），仅可作为补充参考，'
                       '回答中必须明确标注“根据关联配图说明”，不得与官方通知正文条款混淆。')
        payload={'question':s['query'],'query_type':query_type,
                 'as_of':datetime.now().date().isoformat(),
                 'asked_items':asked,
                 'coverage':coverage,
                 'evidence':evidence,'conflicts':s.get('evidence_conflicts') or []}
        if evidence_mode:
            from agent import evidence_context
            from retrieval.evidence_retrieval import configuration
            prompt += ('\nanswer_pack的事项匹配仅供参考，needs_review表示程序无法判定，不表示没有依据。'
                       '根据evidence原文判断可回答的部分并引用allowed_evidence_keys；原文存在相关活动描述即可回答有该活动，'
                       '不要求原文逐字出现“活动名称”“活动内容”等抽象事项名称，不要求所有附加事项都有答案。'
                       '逐项核对原文与question和query_object是否同一主题；其他活动的日期、参加人员不能挪用。'
                       '对本地资料与官网证据，按source_kind分别归因。'
                       '概述时按原文区间顺序归纳，各节分别引用；证据只有部分区间时要标注范围。'
                       '事项的support_text只作定位，核对完整原文段中的表头、适用范围、否定和例外。')
            packed, messages, diagnostics = evidence_context.pack(
                self.settings.model, configuration(self.target) or {}, prompt, payload, query_object,
                evidence, summary=summary)
            s['answer_pack'] = packed
            s['evidence_context'] = diagnostics
            if not packed['allowed_evidence_keys']:
                s['candidate_raw_answer'] = {'paragraphs': [], 'unknowns': pack_mod.pack_unknowns(packed)}
                return
        else:
            messages=[{'role':'system','content':prompt},
                      {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}]
        response=self.model(s,'answer',messages,'none',json_mode=True,tools_enabled=False)
        if response.tool_calls:raise ModelError('answer_format_invalid')
        s['answer']=response.content;s['format_calls']+=1

    @staticmethod
    def semantic_review_reasons(s,raw):
        """Return deterministic reasons; model confidence never controls this route."""
        if not raw.get('paragraphs'):return []
        reasons=[]
        if s.get('evidence_conflicts'):reasons.append('source_conflict')
        asked=(s.get('coverage') or {}).get('asked') or []
        if len(asked)>1:reasons.append('multiple_items')
        condition=re.compile(r'预报名|正式报名|仅限|除外|例外|同时满足|须同时|不得|不适用|适用对象|资格条件')
        if any(len(condition.findall(row.get('excerpt','')))>=1
               for row in s.get('merged_evidence') or []):
            reasons.append('complex_conditions')
        return reasons

    @staticmethod
    def after_candidate_validate(state):
        data=state['data']
        if data.get('fail'):return 'failure'
        return data.get('candidate_review_route','success')

    @staticmethod
    def after_semantic_review(state):
        data=state['data']
        if data.get('fail'):return 'failure'
        return data.get('semantic_review_route','success')

    def knowledge_answer(self,s):
        """v4 direct answer for explanation questions; never fabricates citations."""
        if self.counts(s).get('formatting',0)>=CANDIDATE_MAX_ANSWER_CALLS:
            raise ModelError('rag_turn_limit')
        prompt=('直接回答用户的常识或原理解释问题，不需要检索资料，也不要声称查阅了校内文件。'
                '无法确定的事实不要猜测；涉及本校政策、日期或名额时放入unknowns并提示需要取证。'
                '每段不超过1000字。输出严格JSON：{"paragraphs":[{"text":"中文Markdown"}],"unknowns":[]}。')
        payload={'question':s['query'],
                 'query_object':(s.get('intent') or {}).get('query_object') or ''}
        response=self.model(s,'answer',[{'role':'system','content':prompt},
            {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}],
            'none',json_mode=True,tools_enabled=False)
        if response.tool_calls:raise ModelError('candidate_answer_shape')
        s['answer']=response.content;s['format_calls']+=1
        raw=a._parse_json(response.content)
        if set(raw)-{'paragraphs','unknowns'}:raise ValueError('candidate_answer_shape')
        paragraphs=raw.get('paragraphs');unknowns=raw.get('unknowns',[])
        if (not isinstance(paragraphs,list) or not paragraphs or len(paragraphs)>8
                or not isinstance(unknowns,list) or len(unknowns)>32):
            raise ValueError('candidate_answer_shape')
        output=[]
        for paragraph in paragraphs:
            if not isinstance(paragraph,dict) or set(paragraph)-{'text'}:raise ValueError('candidate_answer_shape')
            text=paragraph.get('text')
            if not isinstance(text,str) or not text.strip() or len(text)>1000:
                raise ValueError('candidate_answer_shape')
            output.append({'text':a._strip_inline_citation_markers(text),
                           'source_ids':[],'scope_contexts':[]})
        if any(not isinstance(item,str) or not item.strip() or len(item)>500 for item in unknowns):
            raise ValueError('candidate_answer_shape')
        asked=list((s.get('intent') or {}).get('asked_items') or [])
        s['result']=a._result(s['query'],'ok','',output,list(unknowns),[],self.settings.model,
            s['model_calls'],s['usage_total'],None,s['tool_names'],self.budget.snapshot(),[])
        s['result']['agent']['candidate']={
            'retrieval_batches':0,'branch_results':[],
            'coverage':{'asked':asked,'covered':[],'missing':[]},
            'conflicts':[],
            'semantic_review':{'triggered':False,'reasons':['knowledge'],
                               'review_calls':0,'correction_calls':0},
            'routing':{**(s.get('routing_program') or {}),'mode':'knowledge'}}
        s['knowledge_route']='success'

    @staticmethod
    def provable_citation(text,evidence):
        """Only a verbatim match proves which single record a paragraph came from."""
        body=''.join(str(text or '').split())
        if len(body)<8:return None
        hits=[key for key,row in evidence.items()
              if body in ''.join(str(row.get('excerpt') or '').split())]
        return hits[0] if len(hits)==1 else None

    def candidate_validate(self,s):
        defects=[]
        previous_defects=list(s.get('answer_defect_carry') or [])
        raw=s.get('candidate_raw_answer')
        if raw is None:
            try:raw=a._parse_json(s.get('answer'))
            except (ValueError,TypeError):defects.append('answer_format_invalid');raw={}
        if not isinstance(raw,dict) or set(raw)-{'paragraphs','unknowns'}:
            defects.append('answer_format_invalid');raw={}
        paragraphs=raw.get('paragraphs');unknowns=raw.get('unknowns',[])
        if not isinstance(paragraphs,list) or len(paragraphs)>8:
            defects.append('answer_format_invalid');paragraphs=[]
        if not isinstance(unknowns,list) or len(unknowns)>32:
            defects.append('answer_format_invalid');unknowns=[]
        unknowns=[item.strip() for item in unknowns
                  if isinstance(item,str) and item.strip() and len(item)<=500][:32]
        answer_pack=s.get('answer_pack') or {}
        for note in pack_mod.pack_unknowns(answer_pack):
            if note not in unknowns and len(unknowns)<32:unknowns.append(note)
        allowed=pack_mod.pack_allowed_keys(answer_pack)
        known_keys = {row['key'] for row in s.get('merged_evidence') or []}
        evidence={row['key']:row for row in s.get('merged_evidence') or []
                  if not allowed or row['key'] in allowed}
        sources=[];source_ids={}
        for key,row in evidence.items():
            try:
                record=cloud_intent.EvidenceRecord.model_validate({k:v for k,v in row.items() if k!='key'})
            except ValidationError:raise ModelError('answer_evidence_unverified')
            match=re.search(r'document:(\d+)',record.source_identity)
            document_id=int(match.group(1)) if match else None
            document=None
            if document_id is not None:
                from persistence.storage import get_document
                document=get_document(self.target,document_id)
            source={'title':(document or {}).get('title') or record.source_identity,
                    'document_id':document_id,'chunk_id':None,'locator':record.locator,
                    'page_number':record.page_number,'excerpt':record.excerpt,'context':'',
                    'url':record.version_or_url if record.source_kind=='public_web' else (document or {}).get('url'),
                    'view_url':None,'source_kind':record.source_kind,
                    'origin':'external' if record.source_kind=='public_web' else 'local',
                    '_candidate_evidence':record.model_dump(),'citation_id':len(sources)+1}
            sources.append(source);source_ids[key]=source['citation_id']
        output=[];sanitized=[];salvaged=[];valid_rows=[];defect_rows=[]
        for index,paragraph in enumerate(paragraphs):
            if not isinstance(paragraph,dict) or set(paragraph)-{'text','citations'}:
                defects.append('answer_format_invalid');defect_rows.append({'index':index,'text':''});continue
            text=paragraph.get('text');citations=paragraph.get('citations')
            if not isinstance(text,str) or not text.strip() or len(text)>1000:
                defects.append('answer_format_invalid');defect_rows.append({'index':index,'text':''});continue
            if not isinstance(citations,list) or not citations:
                key=self.provable_citation(text,evidence)
                if key is None:
                    # Never invent a citation for an unsupported paragraph.
                    defects.append('answer_missing_citation');salvaged.append(text.strip())
                    defect_rows.append({'index':index,'text':text.strip()});continue
                citations=[key]
            unsupported=[key for key in citations if isinstance(key,str) and key in known_keys and allowed and key not in allowed]
            if unsupported:
                defects.append('answer_unsupported_item');salvaged.append(text.strip())
                defect_rows.append({'index':index,'text':text.strip()});continue
            valid=[key for key in citations if isinstance(key,str) and key in source_ids]
            if len(valid)!=len(citations):
                defects.append('answer_unknown_citation')
                if not valid:
                    salvaged.append(text.strip())
                    defect_rows.append({'index':index,'text':text.strip()});continue
            text=a._strip_inline_citation_markers(text.strip())
            row={'text':text,'citations':list(dict.fromkeys(valid))}
            sanitized.append(row)
            valid_rows.append({'index':index,**row})
            output.append({'text':text,
                           'source_ids':sorted({source_ids[key] for key in valid}),
                           'scope_contexts':[]})
        if defects and getattr(self,'review_tail',False) and not s.get('answer_repaired') \
                and int(s.get('correction_calls') or 0)<CANDIDATE_MAX_CORRECTION_CALLS:
            # One bounded repair attempt, shared with the semantic correction budget.
            s['candidate_defects']=list(dict.fromkeys(defects))
            s['candidate_salvage']=list(salvaged)
            s['answer_valid_paragraphs']=deepcopy(valid_rows)
            s['answer_defect_paragraphs']=deepcopy(defect_rows)
            s['answer_original_unknowns']=list(unknowns)
            s['candidate_raw_answer']={'paragraphs':deepcopy(paragraphs),'unknowns':unknowns}
            s['candidate_review_route']='answer_correct'
            return
        if not output:
            # Nothing provable survived: answer with an explicit gap, never with an
            # invented citation.  The defect codes stay in agent.candidate.
            labels={'answer_format_invalid':'回答结构未通过校验',
                    'answer_missing_citation':'回答缺少可核实引用',
                    'answer_unsupported_item':'回答引用了不支持该事项的证据',
                    'answer_unknown_citation':'回答引用了不存在的证据编号'}
            notes=[label+'，未生成可核实内容。' for code,label in labels.items()
                   if code in defects]
            coverage=s.get('coverage') or {}
            gaps=[*(coverage.get('missing') or []),*(coverage.get('partial') or [])]
            if gaps:notes.append('尚未覆盖：'+'、'.join(gaps)+'。')
            unknowns.extend(notes or ['本轮回答未通过校验，未生成可核实内容。'])
        for text in salvaged:
            unknowns.append('待核实：'+text[:80]+'（引用缺失或编号无效）')
        s['candidate_defects']=list(dict.fromkeys(defects))
        s['answer_defect_carry']=None
        s['candidate_raw_answer']={'paragraphs':deepcopy(sanitized),'unknowns':list(unknowns)}
        local_hits=[source for source in sources if source['origin']=='local']
        status='ok' if output else 'insufficient'
        s['result']=a._result(s['query'],status,'' if output else '本轮没有找到足以支持答案的已核验依据。',
            output,unknowns,local_hits,self.settings.model,s['model_calls'],s['usage_total'],None,
            s['tool_names'],self.budget.snapshot(),sources)
        s['result']['agent']['candidate']={
            'retrieval_batches':int(s.get('retrieval_batch_no') or 0),
            'branch_results':[{'task_id':row['task_id'],'status':row['status'],
                               'detail_code':row.get('detail_code')}
                              for row in s.get('branch_results') or []],
            'coverage':s.get('coverage') or {},'conflicts':s.get('evidence_conflicts') or [],
            'answer_pack':{'items':[{'item':row['item'],'status':row['status'],
                                     'missing_reason':row.get('missing_reason'),
                                     'support_keys':[support.get('evidence_key') for support in row['supports']]}
                                    for row in (answer_pack.get('items') or [])],
                           'covered_items':answer_pack.get('covered_items') or [],
                           'missing_items':answer_pack.get('missing_items') or []},
            'answer_defects':list(dict.fromkeys([*previous_defects,*defects])),
            'semantic_review':deepcopy(s.get('semantic_review_summary') or {
                'triggered':False,'reasons':self.semantic_review_reasons(s,raw),
                'review_calls':int(s.get('semantic_review_calls') or 0),
                'correction_calls':int(s.get('correction_calls') or 0)})}
        pipeline = [row['local_diagnostics'] for row in s.get('branch_results') or []
                    if row.get('local_diagnostics') is not None]
        if pipeline:
            meta = pipeline[-1]
            mode = {'hybrid_chunk_rrf': 'hybrid', 'conversation_focus_document': 'conversation_focus'}
            s['result']['retrieval'].update(pipeline=pipeline, retrieval_mode=mode.get(meta['mode'], 'bm25'),
                                            embedding_status=meta['embedding_status'])
        if s.get('evidence_context'):
            s['result']['agent']['candidate']['evidence_context'] = s['evidence_context']
        if s.get('routing') is not None:
            routing={**(s.get('routing_program') or {})}
            tasks=s.get('dispatched_tasks') or {}
            web_rows=[row for row in s.get('branch_results') or []
                      if (tasks.get(row['task_id']) or {}).get('branch')=='web']
            routing['web_attempted']=bool(web_rows)
            web_sources=[source for source in sources if source['origin']=='external']
            if web_rows:
                last=web_rows[-1]
                routing.update({'web_status':last['status'],
                                'web_detail_code':last.get('detail_code')})
                meta={'attempted':True,'enabled':bool(web_sources),
                      'status':last['status'],'detail_code':last.get('detail_code'),
                      'reads':len({source['url'] for source in web_sources})}
                if not web_sources:
                    missing=list((s.get('coverage') or {}).get('missing') or [])
                    subject=('、'.join(missing) if missing else '本轮问题')[:300]
                    notice=('官网未核实：'+subject
                            +'；以下回答仅依据本地资料。' if (sources or output)
                            else '官网未核实：'+subject+'。')
                    meta['notice']=notice
                    routing['web_notice']=notice
                s['result']['agent']['web']=meta
            s['result']['agent']['candidate']['routing']=routing
        reasons=self.semantic_review_reasons(s,raw)
        s['semantic_review_reasons']=reasons
        s['candidate_review_route']=('semantic_review' if reasons and output
                                     and not s.get('semantic_review_completed') else 'success')

    @staticmethod
    def semantic_review_unavailable(s,code):
        """Keep already validated paragraphs when review output is unusable."""
        s['semantic_review_completed']=True
        s['semantic_review_route']='success'
        summary=s.get('semantic_review_summary') or {}
        summary.update({'triggered':True,
                        'status':'not_completed','completed':False,'review_passed':False,
                        'message':'语义复核未完成，已保留程序校验通过的答案。',
                        'invalid_review':code,'invalid_review_fallback':True,
                        'review_calls':int(s.get('semantic_review_calls') or 0),
                        'correction_calls':int(s.get('correction_calls') or 0)})
        s['semantic_review_summary']=summary

    def semantic_review(self,s):
        raw=s['candidate_raw_answer']
        if int(s.get('semantic_review_calls') or 0)>=CANDIDATE_MAX_SEMANTIC_REVIEW_CALLS:
            raise ModelError('rag_turn_limit')
        evidence={row['key']:row for row in s.get('merged_evidence') or []}
        if s.get('graph_version') == cloud_intent.EVIDENCE_GRAPH_VERSION:
            cited_keys = dict.fromkeys(key for paragraph in raw['paragraphs'] for key in paragraph['citations'])
            cited = [{key: evidence[ident][key] for key in ('key', 'source_kind', 'source_identity', 'locator', 'excerpt')}
                     for ident in cited_keys]
        else:
            cited=[]
            for index,paragraph in enumerate(raw['paragraphs']):
                cited.append({'paragraph_index':index,'text':paragraph['text'],
                    'citations':[{'key':key,'source_kind':evidence[key]['source_kind'],
                                  'source_identity':evidence[key]['source_identity'],
                                  'locator':evidence[key]['locator'],'excerpt':evidence[key]['excerpt'][:1200]}
                                 for key in paragraph['citations']]})
        from agent import grounded_qa
        request=grounded_qa.semantic_review_request(
            s['query'],raw,cited,s.get('semantic_review_reasons') or [],
            cloud_intent.SemanticReviewOutput.model_json_schema())
        response=self.model(s,'semantic_review',request,
            'none',json_mode=True,tools_enabled=False)
        s['semantic_review_calls']=int(s.get('semantic_review_calls') or 0)+1
        if response.tool_calls:
            self.semantic_review_unavailable(s,'semantic_review_invalid')
            return
        try:
            payload=a._parse_json(response.content)
            reported=(payload.get('needs_revision')
                      if isinstance(payload,dict) and isinstance(payload.get('needs_revision'),bool)
                      else None)
            review=cloud_intent.validate_semantic_review(
                payload,raw['paragraphs'],s.get('merged_evidence') or [])
        except (TypeError,ValueError):
            # A malformed review is advisory metadata, not a reason to discard
            # paragraphs that already passed candidate_validate.
            self.semantic_review_unavailable(s,'semantic_review_shape')
            return
        s['semantic_review_output']=review.model_dump()
        s['semantic_review_links']={str(item.review_id):{
            'paragraph_index':item.paragraph_index,'conclusion':item.conclusion,
            'status':item.status,'original_paragraph':deepcopy(raw['paragraphs'][item.paragraph_index])}
            for item in review.items}
        summary={'triggered':True,'reasons':list(s.get('semantic_review_reasons') or []),
                 'review_calls':s['semantic_review_calls'],
                 'correction_calls':int(s.get('correction_calls') or 0),
                 'needs_revision':review.needs_revision,
                 'reported_needs_revision':reported,
                 'findings':[{'review_id':item.review_id,'paragraph_index':item.paragraph_index,
                              'status':item.status,'reason':item.reason}
                             for item in review.items]}
        s['semantic_review_summary']=summary
        if review.needs_revision:
            s['semantic_review_route']='candidate_correct'
        else:
            s['semantic_review_completed']=True
            s['semantic_review_route']='success'
            if s.get('result'):
                s['result']['model_called']=s['model_calls']>0
                s['result']['usage']=deepcopy(s['usage_total'])
                s['result']['agent']['model_requests']=s['model_calls']
                s['result']['agent']['budget']=self.budget.snapshot()
                s['result']['agent']['candidate']['semantic_review']=deepcopy(summary)

    def candidate_correct(self,s):
        if int(s.get('correction_calls') or 0)>=CANDIDATE_MAX_CORRECTION_CALLS:
            # The single repair budget was already spent on the format repair:
            # keep every valid paragraph and move only challenged claims aside.
            self.salvage_review(s)
            return
        review=cloud_intent.SemanticReviewOutput.model_validate(s['semantic_review_output'])
        failed=[item for item in review.items if item.status!='supported']
        schema=cloud_intent.SemanticCorrectionOutput.model_json_schema()
        prompt=('依据语义复核问题最多提出一次关联修正，只用给定原文。不要返回完整答案。'
                '每个replacement必须绑定原paragraph_index，并在resolved_review_ids列出该替换实际解决的复核项。'
                '无法可靠修正的review_id放入unresolved_review_ids；即使换一种措辞，也不得把该结论放入replacement。'
                '未被质疑的段落和原unknowns由程序保留，无需回传。citations只能使用现有证据key。'
                '只输出符合JSON Schema的对象：'+
                json.dumps(schema,ensure_ascii=False,separators=(',',':')))
        original=deepcopy(s['candidate_raw_answer'])
        payload={'question':s['query'],'draft':original,'review':review.model_dump(),
                 'correction_targets':s.get('semantic_review_links') or {},
                 'evidence':s.get('merged_evidence') or []}
        response=self.model(s,'candidate_correct',[{'role':'system','content':prompt},
            {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}],
            'none',json_mode=True,tools_enabled=False)
        if response.tool_calls:raise ModelError('semantic_correction_invalid')
        value=cloud_intent.SemanticCorrectionOutput.model_validate(a._parse_json(response.content))
        failed_ids={item.review_id for item in failed}
        unresolved=set(value.unresolved_review_ids)
        if not unresolved.issubset(failed_ids):raise ValueError('semantic_correction_shape')
        failed_by_paragraph={}
        for item in failed:
            failed_by_paragraph.setdefault(item.paragraph_index,set()).add(item.review_id)
        replacements={}
        resolved=set()
        for replacement in value.replacements:
            index=replacement.paragraph_index
            if index in replacements or index not in failed_by_paragraph:
                raise ValueError('semantic_correction_shape')
            associated=set(replacement.resolved_review_ids)
            if not associated.issubset(failed_by_paragraph[index]):
                raise ValueError('semantic_correction_shape')
            replacements[index]=replacement
            resolved.update(associated-unresolved)
        unresolved.update(failed_ids-resolved)
        kept=[]
        for index,paragraph in enumerate(original['paragraphs']):
            challenged=failed_by_paragraph.get(index)
            if not challenged:
                kept.append(paragraph)
                continue
            replacement=replacements.get(index)
            if challenged & unresolved or replacement is None:
                unresolved.update(challenged)
                continue
            if set(replacement.resolved_review_ids)!=challenged:
                unresolved.update(challenged)
                continue
            kept.append({'text':replacement.text,'citations':replacement.citations})
        unknowns=[*original.get('unknowns',[]),*value.unknowns]
        for item in failed:
            if item.review_id in unresolved:
                unknowns.append('待核实：'+item.conclusion+'（'+item.reason+'）')
        s['candidate_raw_answer']={'paragraphs':kept,'unknowns':list(dict.fromkeys(unknowns))}
        s['answer']=json.dumps(s['candidate_raw_answer'],ensure_ascii=False,separators=(',',':'))
        s['correction_calls']=int(s.get('correction_calls') or 0)+1
        s['semantic_review_completed']=True
        summary=s['semantic_review_summary']
        summary['correction_calls']=s['correction_calls']
        summary['unresolved_review_ids']=sorted(unresolved)

    def salvage_review(self,s):
        """Keep valid paragraphs and move unproven claims to unknowns (no extra call)."""
        review=cloud_intent.SemanticReviewOutput.model_validate(s['semantic_review_output'])
        failed=[item for item in review.items if item.status!='supported']
        original=deepcopy(s.get('candidate_raw_answer') or {'paragraphs':[],'unknowns':[]})
        challenged={}
        for item in failed:challenged.setdefault(item.paragraph_index,set()).add(item.review_id)
        kept=[paragraph for index,paragraph in enumerate(original.get('paragraphs') or [])
              if index not in challenged]
        unknowns=list(original.get('unknowns') or [])
        for item in failed:
            unknowns.append('待核实：'+item.conclusion+'（'+item.reason+'）')
        s['candidate_raw_answer']={'paragraphs':kept,'unknowns':list(dict.fromkeys(unknowns))}
        s['answer']=json.dumps(s['candidate_raw_answer'],ensure_ascii=False,separators=(',',':'))
        s['semantic_review_completed']=True
        s['salvaged_review_ids']=sorted(item.review_id for item in failed)
        summary=s.get('semantic_review_summary') or {}
        summary['correction_calls']=int(s.get('correction_calls') or 0)
        summary['unresolved_review_ids']=sorted(item.review_id for item in failed)
        summary['salvaged']=True
        s['semantic_review_summary']=summary

    def answer_correct(self,s):
        """One bounded repair that only replaces defective paragraphs.

        Paragraphs already validated before the repair and the original
        ``unknowns`` are kept by the program: the model neither has to repeat
        them nor may it drop them.  The repair shares the single semantic
        correction budget.
        """
        if (int(s.get('correction_calls') or 0)>=CANDIDATE_MAX_CORRECTION_CALLS
                or s.get('answer_repaired')):
            # No repair budget left: the next validation pass salvages instead.
            s['candidate_review_route']='success'
            return
        defects=list(s.get('candidate_defects') or [])
        valid=[dict(row) for row in s.get('answer_valid_paragraphs') or []]
        broken=[dict(row) for row in s.get('answer_defect_paragraphs') or []]
        original_unknowns=[str(item).strip() for item in s.get('answer_original_unknowns') or []
                           if str(item).strip()]
        schema=cloud_intent.AnswerRepairOutput.model_json_schema()
        prompt=('上一次回答只有部分段落未通过程序校验，缺陷：'+'、'.join(defects)+'。\n'
                '只输出需要替换的缺陷段落，每段必须带index（原段落序号，从0开始）；'
                '已通过校验的段落由程序原样保留，不需要重复输出，也不得改动其内容。\n'
                '每条事实性结论都必须引用给出的现有证据key（如E1），citations至少一项且不得为空，'
                '不得使用不存在的key；无法由证据证明的缺陷段落直接省略，程序会把它移入待核实。\n'
                '类别必须如实：训练营、培训、讲座不是比赛；已过期活动不得说成仍可报名。\n'
                'unknowns只写新增的待确认内容，原有unknowns由程序保留。\n'
                '输出严格JSON，只含paragraphs与unknowns，符合以下Schema：'
                +json.dumps(schema,ensure_ascii=False,separators=(',',':')))
        payload={'question':s['query'],'defects':defects,
                 'valid_paragraphs':valid,'defect_paragraphs':broken,
                 'previous':s.get('candidate_raw_answer') or {},
                 'as_of':datetime.now().date().isoformat(),
                 'coverage':s.get('coverage') or {},
                 'evidence':s.get('merged_evidence') or []}
        response=self.model(s,'answer_correct',[{'role':'system','content':prompt},
            {'role':'user','content':json.dumps(payload,ensure_ascii=False,separators=(',',':'))}],
            'none',json_mode=True,tools_enabled=False)
        s['answer_repaired']=True
        if response.tool_calls:raise ModelError('answer_format_invalid')
        s['correction_calls']=int(s.get('correction_calls') or 0)+1
        paragraphs,unknowns=self.merge_answer_repair(response.content,valid,broken,original_unknowns)
        s['answer_defect_carry']=list(dict.fromkeys(defects))
        s['candidate_raw_answer']={'paragraphs':paragraphs,'unknowns':unknowns}
        s['answer']=json.dumps(s['candidate_raw_answer'],ensure_ascii=False,separators=(',',':'))
        s['answer_repair_merge']={'kept':len(valid),'defective':len(broken),
                                  'replaced':len(paragraphs)-len(valid),
                                  'unknowns':len(unknowns)}

    @staticmethod
    def merge_answer_repair(content,valid,broken,original_unknowns):
        """Restore validated paragraphs; replacement is index-bound to defects.

        The repair output may only replace paragraphs recorded in ``broken``.
        Unknown, valid, missing or duplicated ``index`` values never take part
        in a replacement, so a repair can neither rewrite a validated paragraph
        nor shift content onto another slot.
        """
        def citations_of(value):
            return [key.strip() for key in value or [] if isinstance(key,str) and key.strip()]

        try:value=a._parse_json(content)
        except (ValueError,TypeError):value=None
        rows=value.get('paragraphs') if isinstance(value,dict) else None
        new_unknowns=[]
        if isinstance(value,dict) and isinstance(value.get('unknowns'),list):
            new_unknowns=[item.strip() for item in value['unknowns']
                          if isinstance(item,str) and item.strip() and len(item)<=500][:32]
        defect_indexes={row['index'] for row in broken}
        candidates={}
        if isinstance(rows,list):
            for item in rows:
                if not isinstance(item,dict):continue
                index=item.get('index')
                if not isinstance(index,int) or isinstance(index,bool):continue
                if index not in defect_indexes:continue
                text=item.get('text')
                entry=None
                if isinstance(text,str) and text.strip() and len(text)<=1000:
                    entry={'text':text.strip(),'citations':citations_of(item.get('citations'))}
                candidates.setdefault(index,[]).append(entry)
        repaired={index:entries[0] for index,entries in candidates.items()
                  if len(entries)==1 and entries[0] is not None}
        valid_indexes={row['index'] for row in valid}
        broken_text={row['index']:(row.get('text') or '').strip() for row in broken}
        paragraphs=[];unknowns=list(original_unknowns)
        for index in sorted(valid_indexes|defect_indexes):
            if index in valid_indexes:
                row=next(item for item in valid if item['index']==index)
                paragraphs.append({'text':row['text'],'citations':list(row.get('citations') or [])})
                continue
            if index in repaired:
                paragraphs.append(dict(repaired[index]))
                continue
            text=broken_text.get(index)
            unknowns.append('待核实：'+(text[:80] if text else '原第'+str(index+1)+'段回答')
                            +'（引用缺失或编号无效）')
        unknowns.extend(new_unknowns)
        return paragraphs,list(dict.fromkeys(unknowns))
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
    def intent(self,s):
        raise ModelError('cloud_intent_unavailable')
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

def ask(query,db_path,history=None,*,request_id=None,thread_id=None,explicit_retry=False,web=None,routing=None,graph_version=None):
    # Disable inherited LangSmith tracing too. No framework SDK remote client is constructed.
    from security.data_domains import space_context
    with space_context(db_path),tracing_context(enabled=False):
        return _ask(query,db_path,history,request_id=request_id,thread_id=thread_id,explicit_retry=explicit_retry,
                    web=web,routing=routing,graph_version=graph_version)

def ask_legacy(query,db_path,history=None,**kwargs):
    """Stable comparison/rollback entry; never selects the candidate graph."""
    return ask(query,db_path,history,graph_version=LEGACY_GRAPH_VERSION,**kwargs)

def _ask(query,db_path,history,*,request_id,thread_id,explicit_retry,web=None,routing=None,graph_version=None):
    store = None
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
            try:
                stored=json.loads(row['input_json'] or '{}')
            except ValueError:
                stored={}
            stored_version=stored.get('graph_version',LEGACY_GRAPH_VERSION)
            if graph_version is not None and graph_version!=stored_version:raise ModelError('rag_step_conflict')
            graph_version=stored_version
            if graph_version in cloud_intent.AUTO_ROUTING_GRAPHS:
                stored_web=stored.get('web') if 'web' in stored else None
                stored_routing=stored.get('routing') or cloud_intent.routing_for(stored_web)
                if routing is not None and routing!=stored_routing:raise ModelError('rag_step_conflict')
                if web is not None and stored_web is not None and bool(web)!=bool(stored_web):
                    raise ModelError('rag_step_conflict')
                routing=stored_routing
            else:
                routing=None
        else:
            graph_version=graph_version or LEGACY_GRAPH_VERSION
            routing=routing if graph_version in cloud_intent.AUTO_ROUTING_GRAPHS else None
        if graph_version in cloud_intent.AUTO_ROUTING_GRAPHS:
            routing=routing or cloud_intent.routing_for(web)
            if routing not in cloud_intent.ROUTING_MODES:raise ModelError('routing_invalid')
            web_enabled=routing in {'auto','web'}
        else:
            web_enabled=bool(web) if web is not None else False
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
            if web_enabled and graph_version not in cloud_intent.AUTO_ROUTING_GRAPHS | {STEP3_GRAPH_VERSION,RETRIEVAL_GRAPH_VERSION}:
                # The public-web batch is scoped to this turn only; it never widens model egress.
                from security import web_scope
                stack.enter_context(web_scope.session(db_path))
            flow=Workflow(db_path,budget,settings,store,request_id);graph=flow.build(saver,graph_version)
            config={'configurable':{'thread_id':request_id},'recursion_limit':40,'callbacks':[]}
            saved=graph.get_state(config)
            from security.data_domains import stamp, check_stamp
            if saved.values:check_stamp(db_path,saved.values['data'])
            inputs=None if saved.values else {'data':dict(new_state(query,history,request_id,thread_id,deadline,web=web_enabled,
                                                                    graph_version=graph_version,routing=routing),**stamp(db_path))}
            data=graph.invoke(inputs,config,durability='sync')['data']
            result=data.get('result') or error_result(query,data.get('fail') or 'invalid_citations',settings.model,budget.snapshot())
            if result['status']=='ok':validate_sources(result['sources'],db_path,external_fresh=True)
            # Source verification and checkpoint I/O also consume the answer's
            # total budget. A late valid draft must not become a success.
            if time.time()>data['deadline']:
                result=a._result(query,'error',a._message('rag_time_limit'),[],[],[],settings.model,
                    data['model_calls'],data['usage_total'],'rag_time_limit',data['tool_names'],budget.snapshot())
            result['agent'].update(orchestrator='langgraph-stategraph',state_version=STATE_VERSION,thread_id=thread_id,request_id=request_id,
                graph_version=graph_version,persistence='postgresql' if store else 'ephemeral-test',nodes=data['trace'],
                tool_rounds=data['rounds'],intent_calls=data.get('intent_calls',0),planning_calls=data['plan_calls'],
                formatting_calls=data['format_calls'],semantic_review_calls=data.get('semantic_review_calls',0),
                correction_calls=data.get('correction_calls',0))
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
