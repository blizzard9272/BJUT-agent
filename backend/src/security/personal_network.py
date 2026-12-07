"""P3.3 Python-process egress guard: PostgreSQL, Ollama and collector loopback only."""
from __future__ import annotations

import json
import socket
import threading
import time
from contextvars import ContextVar
from pathlib import Path

from integrations.llm_client import ModelError

_installed = False


def web_request_allowed(url, method):
    """Exact Firecrawl v2 endpoints, only inside an approved web batch session."""
    from security import web_scope
    try:
        return web_scope.endpoint_allowed(url, method)
    except ModelError:
        return False


def install(log_path: Path, *, database_port: int = 55432, collector_port: int = 18106, cloud_endpoint=None, embedding_endpoint=None, ocr_endpoint=None, portal_enabled=None, local_embedding=False):
    global _installed
    if _installed:
        return
    _installed = True
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo
    original_pair = socket.socketpair
    making_pair = ContextVar('p33_socketpair', default=False)
    if not isinstance(database_port, int) or not 1024 <= database_port <= 65535:
        raise ValueError('invalid_database_port')
    if not isinstance(collector_port,int) or not 1024<=collector_port<=65535:
        raise ValueError('invalid_collector_port')
    allowed_ports = {database_port, 11435, collector_port, 18107}
    if portal_enabled is None:portal_enabled=not bool(cloud_endpoint)
    if not portal_enabled:allowed_ports.discard(collector_port)
    from urllib.parse import urlsplit
    from security.cloud_scope import capability
    from security.cloud_embedding import capability as embedding_capability
    from integrations.cloud_ocr import capability as ocr_capability
    from security.portal_runtime import bridge_request
    from security import web_scope
    import ipaddress
    cloud_host = urlsplit(cloud_endpoint).hostname if cloud_endpoint else None
    embedding_host = urlsplit(embedding_endpoint).hostname if embedding_endpoint else None
    ocr_host = urlsplit(ocr_endpoint).hostname if ocr_endpoint else None
    addresses_by_host = {}
    def active_hosts():
        hosts=set()
        if capability.get() and cloud_host:hosts.add(cloud_host)
        grant=embedding_capability.get()
        if grant and grant['endpoint']==embedding_endpoint and embedding_host:hosts.add(embedding_host)
        ocr_grant = ocr_capability.get()
        if ocr_grant and ocr_grant['endpoint'] == ocr_endpoint and ocr_host:hosts.add(ocr_host)
        if web_scope.host_open():hosts.add(web_scope.HOST)
        return hosts
    if cloud_host:
        allowed_ports = {database_port}
    if local_embedding:
        from retrieval.evidence_retrieval import loopback_embedding

    def record(kind, address, allowed):
        with lock:
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'time': time.time(), 'kind': kind,
                                        'destination': str(address), 'allowed': allowed}, separators=(',', ':')) + '\n')

    def is_allowed(address):
        try:
            host, port = address[0], int(address[1])
            if cloud_host and portal_enabled and bridge_request.get() and host in {'127.0.0.1','::1'} and port==collector_port:
                return True
            if local_embedding and host == '127.0.0.1' and port == 11435 and loopback_embedding.get():
                return True
            if port == 443 and any(host in addresses_by_host.get(h,set()) for h in active_hosts()):
                return True
            return host in {'127.0.0.1', '::1'} and (port in allowed_ports or making_pair.get())
        except (IndexError, TypeError, ValueError):
            return False

    def connect(sock, address):
        ok = is_allowed(address)
        record('tcp', address, ok)
        if not ok:
            raise ModelError('space_egress_denied')
        return original_connect(sock, address)

    def connect_ex(sock, address):
        ok = is_allowed(address)
        record('tcp_ex', address, ok)
        if not ok:
            raise ModelError('space_egress_denied')
        return original_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        name=host.decode() if isinstance(host,bytes) else host
        if name in active_hosts():
            result = original_getaddrinfo(host, *args, **kwargs)
            addresses = {row[4][0] for row in result}
            if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
                raise ModelError('space_egress_denied')
            addresses_by_host.setdefault(name,set()).update(addresses)
            return result
        if host not in {'127.0.0.1', '::1', b'127.0.0.1', b'::1'}:
            record('dns', host, False)
            raise ModelError('space_egress_denied')
        return original_getaddrinfo(host, *args, **kwargs)

    def socketpair(*args, **kwargs):
        token = making_pair.set(True)
        try:
            return original_pair(*args, **kwargs)
        finally:
            making_pair.reset(token)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo
    socket.socketpair = socketpair
    import httpx
    original_http = httpx.HTTPTransport.handle_request

    def http(transport, request):
        url = str(request.url)
        api = (request.url.host == '127.0.0.1' and request.url.port == collector_port
               and request.method == 'POST' and request.url.path.startswith('/v1/'))
        ollama = (url in {'http://127.0.0.1:11435/api/tags', 'http://127.0.0.1:11435/api/show',
                          'http://127.0.0.1:11435/api/chat', 'http://127.0.0.1:11435/api/embed'}
                  and (request.method, request.url.path) in {('GET', '/api/tags'), ('POST', '/api/show'), ('POST', '/api/chat'), ('POST', '/api/embed')})
        reranker = (url == 'http://127.0.0.1:18107/reranking' and request.method == 'POST'
                    or url == 'http://127.0.0.1:18107/props' and request.method == 'GET'
                    or url == 'http://127.0.0.1:18107/tokenize' and request.method == 'POST')
        cloud = bool(cloud_endpoint and capability.get() and request.method == 'POST'
                     and url == cloud_endpoint + '/chat/completions')
        grant=embedding_capability.get()
        embedding=bool(embedding_endpoint and grant and grant['endpoint']==embedding_endpoint
                       and request.method=='POST' and url==embedding_endpoint)
        ocr_grant = ocr_capability.get()
        ocr = bool(ocr_endpoint and ocr_grant and ocr_grant['endpoint'] == ocr_endpoint
                   and request.method == 'POST' and url == ocr_endpoint)
        portal=bool(portal_enabled and api and bridge_request.get()==url)
        web = web_request_allowed(url, request.method)
        local_dense = False
        if local_embedding and ollama and request.url.path in {'/api/tags', '/api/embed'}:
            local_dense = loopback_embedding.get()
        ok = cloud or embedding or ocr or portal or web or local_dense or (not cloud_endpoint and ((api and portal_enabled) or ollama or reranker))
        record('http:' + request.method, url, ok)
        if not ok:
            raise ModelError('space_egress_denied')
        return original_http(transport, request)

    httpx.HTTPTransport.handle_request = http

