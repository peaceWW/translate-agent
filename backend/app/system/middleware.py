"""Single HTTP gateway: request id, same-origin writes, access log, cache headers."""
from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from app.system.request_context import clear_request_id, normalize_request_id, set_request_id

access_logger = logging.getLogger("app.access")
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_CSRF_EXEMPT = {"/api/auth/oidc/backchannel-logout"}


def _cross_site(request: Request) -> bool:
    origin = request.headers.get("origin")
    return request.headers.get("sec-fetch-site") == "cross-site" or (
        bool(origin) and urlsplit(origin).netloc != request.headers.get("host")
    )


async def gateway(request: Request, call_next):
    request_id = normalize_request_id(request.headers.get("x-request-id"))
    request.state.request_id = request_id
    set_request_id(request_id)
    started = time.perf_counter()
    try:
        if (
            request.url.path.startswith("/api/")
            and request.method not in _SAFE_METHODS
            and request.url.path not in _CSRF_EXEMPT
            and _cross_site(request)
        ):
            response = JSONResponse({"detail": "不允许跨站请求"}, status_code=403)
        else:
            response = await call_next(request)
        duration_ms = int((time.perf_counter() - started) * 1000)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, private"
            user = getattr(request.state, "user", None)
            user_id = user.get("id") if isinstance(user, dict) else "-"
            access_logger.info(
                "request_id=%s method=%s path=%s status=%s duration_ms=%s user_id=%s",
                request_id,
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
                user_id,
            )
        response.headers["X-Request-Id"] = request_id
        return response
    finally:
        clear_request_id()
