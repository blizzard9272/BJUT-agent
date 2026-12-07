"""Same-origin local catalogue endpoints, with no inference on GET."""
from typing import Annotated
from fastapi import APIRouter, HTTPException, Query, Path
from pydantic import BaseModel, ConfigDict, Field
from integrations.llm_client import ModelError
from persistence.conversation_store import Conversations

ID = Annotated[str, Path(pattern=r'^[a-f0-9]{32}$')]
MESSAGES = {
    'rag_thread_unknown': '该会话不存在或已从列表移除。',
    'rag_request_unknown': '该提问不属于当前会话。',
    'rag_thread_busy': '本会话正在生成回答，请稍后再操作。',
    'conversation_previous_pending': '请先继续上一条未完成的提问；超时后可提交新问题。',
    'conversation_turn_limit': '本会话已达到32次提问上限，请创建新对话。',
    'rag_state_limit': '会话存储已达到当前容量上限，请联系维护者。',
    'conversation_conflict': '会话已在其他页面变化，请刷新后重试。',
    'conversation_migration_required': '会话功能尚未完成数据库升级，请联系维护者。',
    'rag_step_conflict': '重复请求内容不一致，请重新提交。',
}


def checked(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ModelError as error:
        raise HTTPException(status_code=404 if error.code in {'rag_thread_unknown','rag_request_unknown'} else 409,
                            detail={'code': error.code, 'message': MESSAGES.get(error.code, '暂时无法读取或修改此会话。')}) from None


class Prepare(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=1000)
    thread_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{32}$')
    client_token: str = Field(pattern=r'^[a-f0-9]{32}$')
    web: bool | None = Field(default=None, strict=True)


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    revision: int = Field(ge=1, strict=True)


def make_router(target):
    router = APIRouter(prefix='/api/p33/conversations', tags=['personal-conversations'])
    service = Conversations(target)

    @router.get('')
    def listing(before: Annotated[str | None, Query(pattern=r'^[a-f0-9]{32}$')] = None,
                limit: Annotated[int, Query(ge=1, le=50)] = 30) -> dict:
        return checked(service.listing, before, limit)

    @router.post('/requests')
    def prepare(body: Prepare) -> dict:
        return checked(service.prepare, body.query, body.thread_id, body.client_token, body.web)

    @router.get('/{thread_id}/turns')
    def turns(thread_id: ID, before: Annotated[int | None, Query(ge=1)] = None,
              limit: Annotated[int, Query(ge=1, le=32)] = 10) -> dict:
        return checked(service.turns, thread_id, before, limit)

    @router.patch('/{thread_id}')
    def edit(thread_id: ID, body: Edit) -> dict:
        return checked(service.edit, thread_id, body.revision, title=body.title)

    @router.delete('/{thread_id}')
    def remove(thread_id: ID, revision: Annotated[int, Query(ge=1)]) -> dict:
        return checked(service.edit, thread_id, revision, delete=True)

    return router


def install(app, target):
    service = Conversations(target)
    service.ready()
    app.include_router(make_router(target))
    # Guard legacy execution entry points too; removed conversations cannot run.
    app.state.agent_prepare_request = lambda body: checked(service.prepare, body.query, body.thread_id, None, getattr(body, 'web', None))
    app.state.agent_run_request = lambda body: checked(service.run, body.query, body.thread_id, body.request_id, body.explicit_retry, getattr(body, 'web', None))
