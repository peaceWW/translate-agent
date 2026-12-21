from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.translation.api import documents, terminology
from app.system.model import routes as llm
from app.system.auth.routes import router as auth_router
from app.system.admin import router as admin_router
from app.system.auth.oidc_routes import router as oidc_router
from app.system.config import get_settings
from app.system.logging_setup import setup_logging
from app.system.middleware import gateway
from app.system.request_context import get_request_id
from app.translation.services.task_repository import DocumentBusy, WorkspaceLease

@asynccontextmanager
async def lifespan(app):
    from app.system.auth.provider import AUTH_PROVIDERS
    from app.system.model.provider import MODEL_PROVIDERS
    from app.system.storage.provider import STORAGE_PROVIDERS

    settings = get_settings()
    setup_logging()
    AUTH_PROVIDERS.require(settings.auth_mode)
    MODEL_PROVIDERS.require(settings.model_provider)
    STORAGE_PROVIDERS.require(settings.storage_backend)
    if settings.auth_mode == 'sso' and settings.oidc_client_id:
        from app.system.config import portal_login_url
        portal_login_url(settings)
    lease = WorkspaceLease(settings.data_dir)
    lease.acquire()
    try:
        from app.system.model.config import load_model_config
        from app.system.blocking import run_blocking
        from app.system.db.database import engine
        from app.system.yaml_config import current_profile
        await run_blocking(load_model_config)
        if current_profile() != "local":
            await run_blocking(engine)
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
app.include_router(terminology.router)
app.include_router(documents.router)
app.include_router(llm.router)
app.include_router(admin_router)


@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "AcademicTranslate Agent"}
