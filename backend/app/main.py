from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import documents, llm
from app.api.accounts import router as auth_router, glossary
from app.api.admin import router as admin_router
from app.api.oidc import router as oidc_router
from app.core.config import get_settings
from app.core.logging_setup import setup_logging
from app.core.middleware import gateway
from app.core.request_context import get_request_id
from app.services.task_repository import DocumentBusy, WorkspaceLease

# BACKEND_LOG selects the CI/service destination; local startup uses .runtime.
# Configured when the application starts, not while importing route schemas.

settings = get_settings()


@asynccontextmanager
async def lifespan(app):
    setup_logging()
    if settings.auth_mode == 'sso' and settings.oidc_client_id:
        from app.core.config import portal_login_url
        portal_login_url(settings)
    lease = WorkspaceLease(settings.data_dir)
    lease.acquire()
    try:
        from app.services.accounts import global_model_config
        from app.services.blocking import run_blocking
        await run_blocking(global_model_config)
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
app.middleware("http")(gateway)


@app.exception_handler(DocumentBusy)
async def document_busy(request, exc):
    response = JSONResponse({'detail': str(exc)}, status_code=409)
    request_id = getattr(request.state, "request_id", "") or get_request_id()
    if request_id:
        response.headers["X-Request-Id"] = request_id
    return response


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    if isinstance(exc, (HTTPException, RequestValidationError)):
        raise exc
    response = JSONResponse({'detail': '服务暂时不可用'}, status_code=500)
    request_id = getattr(request.state, "request_id", "") or get_request_id()
    if request_id:
        response.headers["X-Request-Id"] = request_id
    return response


app.include_router(oidc_router)
app.include_router(auth_router)
app.include_router(glossary)
app.include_router(documents.router)
app.include_router(llm.router)
app.include_router(admin_router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "AcademicTranslate Agent"}
