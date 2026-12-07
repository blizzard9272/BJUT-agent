"""Frozen offline scope fixture; independent of the retired experiment server."""
def install_fixed_scope_middleware(app, allowed_queries, allowed_answers):
    """Allow only read-only app routes and exact preapproved /search and /ask bodies."""
    from fastapi.responses import JSONResponse

    @app.middleware("http")
    async def enforce_fixed_scope(request, call_next):
        path = request.url.path
        if path in {"/docs", "/redoc", "/openapi.json"}:
            return JSONResponse({"detail": "M6.2验收副本未开放API文档。"}, status_code=404)
        if request.method in {"PUT", "PATCH", "DELETE"} or (
                request.method == "POST" and path not in {"/api/search", "/api/ask"}):
            return JSONResponse({"detail": "M6.2验收副本只开放只读资料和已授权固定问题。"}, status_code=403)
        if request.method == "POST" and path in {"/api/search", "/api/ask"}:
            try:
                payload = await request.json()
                query = payload.get("query") if isinstance(payload, dict) else None
            except Exception:
                query = None
            allowed = allowed_queries if path == "/api/search" else allowed_answers
            if query not in allowed:
                return JSONResponse({"detail": "本验收副本仅允许预先固定并授权的问题。"}, status_code=403)
        return await call_next(request)

    return app
