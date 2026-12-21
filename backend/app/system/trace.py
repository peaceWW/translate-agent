"""Private, scoped JSONL trace, inherited across asyncio tasks and worker threads."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock

trace_context = ContextVar('translation_trace', default=None)
_secrets = ContextVar('translation_trace_secrets', default=())
_lock = Lock()
logger = logging.getLogger(__name__)


def safe(value):
    if hasattr(value, 'model_dump'):
        value = value.model_dump()
    if isinstance(value, dict):
        return {str(k): ('[redacted]' if any(word in str(k).lower() for word in ('api_key','password','authorization','database_url'))
                         else safe(v)) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(v) for v in value]
    if isinstance(value, bytes):
        return {'bytes':len(value)}
    if isinstance(value, str):
        if value.startswith('data:image/'):
            return '[image data omitted]'
        for secret in _secrets.get():
            value = value.replace(secret, '[redacted]')
        value = re.sub(r'sk-[A-Za-z0-9_.-]+', '[redacted]', value)
        return re.sub(r'(?i)Bearer\s+\S+', 'Bearer [redacted]', value)
    if value is None or isinstance(value,(int,float,bool)):
        return value
    return str(value)


def emit(event, **fields):
    context = trace_context.get()
    if not context:
        return
    path, identifiers = context
    row = safe(dict(time=datetime.now(timezone.utc).isoformat(), **identifiers, event=event, **fields))
    try:
        encoded=(json.dumps(row,ensure_ascii=False)+'\n').encode('utf-8')
        with _lock:
            path.parent.mkdir(parents=True,exist_ok=True)
            descriptor=os.open(path,os.O_CREAT|os.O_APPEND|os.O_WRONLY,0o600)
            with os.fdopen(descriptor,'ab') as stream:
                stream.write(encoded)
    except OSError:
        logger.exception('Unable to write scoped diagnostic trace')


@contextmanager
def trace_scope(path, *, secrets=None, **identifiers):
    secret_token = _secrets.set(tuple(s for s in secrets if s)) if secrets is not None else None
    token=trace_context.set((Path(path),identifiers))
    try:
        yield
    finally:
        trace_context.reset(token)
        if secret_token is not None:
            _secrets.reset(secret_token)
