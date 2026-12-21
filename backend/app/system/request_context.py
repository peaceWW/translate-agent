"""Request-scoped identifiers shared by middleware, logs and handlers."""
from __future__ import annotations

import re
import uuid
from contextvars import ContextVar

_REQUEST_ID = ContextVar("request_id", default="")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


def normalize_request_id(value: str | None) -> str:
    candidate = (value or "").strip()
    if _REQUEST_ID_RE.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


def set_request_id(value: str) -> None:
    _REQUEST_ID.set(value)


def get_request_id() -> str:
    return _REQUEST_ID.get()


def clear_request_id() -> None:
    _REQUEST_ID.set("")
