from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import documents, llm
from app.core.config import get_settings
from app.core.logging_setup import setup_logging

# BACKEND_LOG selects the CI/service destination; local startup uses .runtime.
# Configured when the application starts, not while importing route schemas.

settings = get_settings()

from contextlib import asynccontextmanager
from app.services.task_repository import WorkspaceLease, DocumentBusy


@asynccontextmanager
async def lifespan(app):
    setup_logging()
    if settings.auth_mode == 'sso' and settings.oidc_client_id:
        from app.core.config import portal_login_url
        portal_login_url(settings)
    lease = WorkspaceLease(settings.data_dir)
    lease.acquire()
    try:
        from app.services.accounts import reset_all_model_configs
        from app.services.blocking import run_blocking
        await run_blocking(reset_all_model_configs)
        # Reload only after gaining the writer lease, then reconcile interrupted work.
        agent = documents.document_agent.resolve() if hasattr(documents.document_agent, "resolve") else documents.document_agent
        app.state.document_agent = agent
        await run_blocking(agent.startup)
        try:
            yield
        finally:
            await agent.shutdown()
            if hasattr(documents.document_agent, "reset"):
                documents.document_agent.reset()
    finally:
        lease.release()


app = FastAPI(
    lifespan=lifespan,
    title="AcademicTranslate Agent",
    description="版面保真 + 内容保真的专业学术论文翻译智能体",
    version="0.1.0",
)

@app.exception_handler(DocumentBusy)
async def document_busy(request, exc):
    return JSONResponse({'detail': str(exc)}, status_code=409)


# Same-origin session cookies protect previews/downloads as well as JSON APIs.
from fastapi import Request
from fastapi.responses import JSONResponse
from urllib.parse import urlsplit
from app.api.accounts import router as auth_router, glossary

@app.middleware('http')
async def privacy_headers(request: Request, call_next):
    if request.url.path.startswith('/api/') and request.method not in {'GET','HEAD','OPTIONS'} and request.url.path != '/api/auth/oidc/backchannel-logout':
        origin = request.headers.get('origin')
        if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and urlsplit(origin).netloc != request.headers.get('host')):
            return JSONResponse({'detail':'不允许跨站请求'}, status_code=403)
    response = await call_next(request)
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store, private'
    return response

from app.api.oidc import router as oidc_router
app.include_router(oidc_router)
app.include_router(auth_router)
app.include_router(glossary)

app.include_router(documents.router)
app.include_router(llm.router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "AcademicTranslate Agent"}
