"""External attempt context, shared by model, webpage and Embedding gateways."""
from contextvars import ContextVar
from contextlib import contextmanager
import socket,threading
import time
from integrations.llm_client import ModelError

current_step = ContextVar('rag_external_step', default=None)

def timeout_seconds(maximum):
    step=current_step.get()
    if step is None: return maximum
    remaining=step['deadline']-time.time()
    if remaining<=0: raise ModelError('rag_time_limit')
    return min(maximum,remaining)

@contextmanager
def response_deadline(response):
    """Interrupt a real response socket at the answer's wall-clock deadline."""
    step=current_step.get()
    if step is None:
        yield;return
    def interrupt():
        stream=response.extensions.get('network_stream')
        sock=stream.get_extra_info('socket') if stream else None
        if sock:
            try:sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
        else:response.close()
    timer=threading.Timer(max(.001,step['deadline']-time.time()),interrupt);timer.daemon=True;timer.start()
    try:yield
    finally:timer.cancel()

def read_limited(response,maximum,error_code):
    raw=bytearray()
    with response_deadline(response):
        for part in response.iter_bytes():
            timeout_seconds(110)
            raw.extend(part)
            if len(raw)>maximum:raise ModelError(error_code)
    return raw

def bind_reservation(connection, path, ledger_id):
    """Called inside the ledger INSERT transaction, before any HTTP send."""
    step=current_step.get()
    if step is None: return
    if str(path.resolve())!=step['database']: raise ModelError('rag_budget_unavailable')
    timeout_seconds(110)
    row=connection.execute('SELECT provider FROM rag_requests WHERE request_id=?',(ledger_id,)).fetchone()
    provider=row['provider']
    existing=connection.execute('''SELECT COUNT(*) FROM p2_attempts a JOIN rag_requests r
        ON r.request_id=a.ledger_id WHERE a.request_id=? AND r.provider=?''',(step['request_id'],provider)).fetchone()[0]
    from security import web_scope
    request=web_scope.request_limits()
    limit={'firecrawl_search':request['searches_per_request'],
           'firecrawl_read':request['reads_per_request'],'model':7}.get(provider)
    if provider=='embedding' and step['key'].startswith('retrieval:'):
        limit=2
    if limit is not None and existing>=limit: raise ModelError('rag_turn_limit')
    if provider=='model':
        if step['key'].startswith('plan:'):
            stage='plan:%';stage_limit=6
        elif step['key']=='intent':
            stage='intent';stage_limit=1
        else:
            stage='answer' if step['key']=='answer' else 'format';stage_limit=1
        used=connection.execute('''SELECT COUNT(*) FROM p2_attempts a JOIN rag_requests r
            ON r.request_id=a.ledger_id WHERE a.request_id=? AND r.provider='model' AND a.step_key LIKE ?''',(step['request_id'],stage)).fetchone()[0]
        if used >= stage_limit:raise ModelError('rag_turn_limit')
    connection.execute('INSERT INTO p2_attempts(ledger_id,request_id,step_key,attempt) VALUES(?,?,?,?)',
                       (ledger_id,step['request_id'],step['key'],step['attempt']))
