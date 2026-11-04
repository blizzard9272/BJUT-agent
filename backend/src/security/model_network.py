"""Process-wide P3.2 transport guard, installed only by its dedicated server.

Permits the owned PostgreSQL port and approved Ollama loopback port. Audits real
connect calls and pre-send denials; no claim about unrelated host applications.
"""
import ipaddress,json,socket,threading,time
from contextvars import ContextVar
from pathlib import Path
from integrations.llm_client import ModelError
_installed=False

def install(log):
    global _installed
    if _installed:return
    _installed=True
    path=Path(log);lock=threading.Lock()
    connect=socket.socket.connect;connect_ex=socket.socket.connect_ex
    pair=socket.socketpair
    making_pair=ContextVar('p32_stdlib_socketpair',default=False)
    sendto=socket.socket.sendto;getaddrinfo=socket.getaddrinfo
    def audit(kind,address,allowed):
        with lock,path.open('a',encoding='utf-8') as f:
            f.write(json.dumps({'time':time.time(),'kind':kind,'destination':str(address),'allowed':allowed},ensure_ascii=False)+'\n')
    def allowed(address):
        try:return address[0] in {'127.0.0.1','::1'} and (int(address[1]) in {55432,11435} or making_pair.get())
        except (IndexError,ValueError,TypeError):return False
    def guarded(sock,address):
        ok=allowed(address);audit('tcp',address,ok)
        if not ok:raise ModelError('space_egress_denied')
        return connect(sock,address)
    def guarded_ex(sock,address):
        ok=allowed(address);audit('tcp_ex',address,ok)
        if not ok:raise ModelError('space_egress_denied')
        return connect_ex(sock,address)
    def guarded_udp(sock,data,*args):
        audit('udp',args[-1],False);raise ModelError('space_egress_denied')
    def dns(host,*args,**kwargs):
        if host not in {'127.0.0.1','::1',b'127.0.0.1',b'::1'}:
            audit('dns',host,False);raise ModelError('space_egress_denied')
        return getaddrinfo(host,*args,**kwargs)
    def socketpair(*args,**kwargs):
        # Windows asyncio uses a stdlib loopback socket pair for wakeups. The
        # permission lasts only inside that synchronous stdlib implementation.
        token=making_pair.set(True)
        try:return pair(*args,**kwargs)
        finally:making_pair.reset(token)
    socket.socket.connect=guarded;socket.socket.connect_ex=guarded_ex
    socket.socket.sendto=guarded_udp;socket.getaddrinfo=dns
    socket.socketpair=socketpair
    import httpx
    handle=httpx.HTTPTransport.handle_request
    def http(transport,request):
        ok=(str(request.url) in {'http://127.0.0.1:11435/api/tags','http://127.0.0.1:11435/api/show','http://127.0.0.1:11435/api/chat'}
            and (request.method,request.url.path) in {('GET','/api/tags'),('POST','/api/show'),('POST','/api/chat')})
        audit('http:'+request.method,str(request.url),ok)
        if not ok:raise ModelError('space_egress_denied')
        return handle(transport,request)
    httpx.HTTPTransport.handle_request=http
