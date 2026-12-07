"""LangChain interfaces over the existing single-attempt, metered gateway."""
import json
from typing import Any
from pydantic import BaseModel,ConfigDict,Field,PrivateAttr
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage
from langchain_core.outputs import ChatGeneration,ChatResult
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from integrations.llm_client import ModelError

def wire(messages):
    result=[]
    for message in messages:
        if isinstance(message,SystemMessage): row={'role':'system','content':message.content}
        elif isinstance(message,HumanMessage): row={'role':'user','content':message.content}
        elif isinstance(message,ToolMessage): row={'role':'tool','content':message.content,'tool_call_id':message.tool_call_id}
        elif isinstance(message,AIMessage):
            row={'role':'assistant','content':message.content or None}
            if message.tool_calls:
                row['tool_calls']=[{'id':t['id'],'type':'function','function':{'name':t['name'],'arguments':json.dumps(t['args'],ensure_ascii=False,separators=(',',':'))}} for t in message.tool_calls]
        else: raise ModelError('invalid_citations')
        result.append(row)
    return result

def from_wire(messages):
    result=[]
    for row in messages:
        role=row['role'];content=row.get('content') or ''
        if role=='system': result.append(SystemMessage(content))
        elif role=='user': result.append(HumanMessage(content))
        elif role=='tool': result.append(ToolMessage(content,tool_call_id=row['tool_call_id']))
        elif role=='assistant': result.append(ai_message(row,{}))
        else: raise ModelError('invalid_citations')
    return result

def ai_message(row,usage):
    calls=[]
    for call in row.get('tool_calls') or []:
        try:
            args=json.loads(call['function']['arguments'])
            if not isinstance(args,dict) or not isinstance(call['id'],str) or not 1<=len(call['id'])<=128: raise ValueError()
            calls.append({'name':call['function']['name'],'args':args,'id':call['id'],'type':'tool_call'})
        except (ValueError,KeyError,TypeError): raise ModelError('rag_tool_arguments') from None
    metadata=None
    if usage:
        inp=usage.get('prompt_tokens',0);out=usage.get('completion_tokens',0)
        metadata={'input_tokens':inp,'output_tokens':out,'total_tokens':inp+out}
    return AIMessage(content=row.get('content') or '',tool_calls=calls,usage_metadata=metadata)

class GatewayChatModel(BaseChatModel):
    model: str
    _gateway: Any=PrivateAttr()
    def __init__(self,model,gateway):
        super().__init__(model=model,cache=False,callbacks=[])
        self._gateway=gateway
    @property
    def _llm_type(self): return 'bjut-metered-qwen'
    def bind_tools(self,tools,**kwargs):
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools],**kwargs)
    def _generate(self,messages,stop=None,run_manager=None,**kwargs):
        raw,finish,usage=self._gateway(wire(messages),kwargs.get('tool_choice','auto'),kwargs.get('json_mode',False),kwargs.get('tools') or [])
        msg=ai_message(raw,usage)
        return ChatResult(generations=[ChatGeneration(message=msg,generation_info={'finish_reason':finish})],llm_output={'token_usage':usage})

class SearchArguments(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    query: str=Field(min_length=1,max_length=1000)

class WebSearchArguments(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    query: str=Field(min_length=1,max_length=300)

class ReadArguments(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    url: str=Field(min_length=1,max_length=2048)

def tools_for(executor, state=None):
    from agent import rag_agent as a
    schemas=[SearchArguments,WebSearchArguments,ReadArguments]
    result={}
    for definition,schema in zip(a.TOOLS,schemas):
        name=definition['function']['name']
        def call(_name=name,**args): return executor(_name,args)
        result[name]=StructuredTool.from_function(call,name=name,description=definition['function']['description'],args_schema=schema)
    return result
