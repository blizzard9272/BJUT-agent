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


def install(log_path: Path, *, database_port: int = 55432, collector_port: int = 18106):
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

    def record(kind, address, allowed):
        with lock:
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'time': time.time(), 'kind': kind,
                                        'destination': str(address), 'allowed': allowed}, separators=(',', ':')) + '\n')

    def is_allowed(address):
        try:
            host, port = address[0], int(address[1])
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
        ok = api or ollama or reranker
        record('http:' + request.method, url, ok)
        if not ok:
            raise ModelError('space_egress_denied')
        return original_http(transport, request)

    httpx.HTTPTransport.handle_request = http

