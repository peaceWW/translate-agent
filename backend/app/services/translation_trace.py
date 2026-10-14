"""Private per-run JSONL trace, inherited across asyncio tasks and worker threads."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import inspect
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock
from time import perf_counter

_context = ContextVar('translation_trace', default=None)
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
    context = _context.get()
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
        logger.exception('Unable to write translation trace doc=%s run=%s',identifiers.get('doc_id'),identifiers.get('run_id'))


@contextmanager
def trace_scope(path, *, secrets=None, **identifiers):
    secret_token = _secrets.set(tuple(s for s in secrets if s)) if secrets is not None else None
    token=_context.set((Path(path),identifiers))
    try:
        yield
    finally:
        _context.reset(token)
        if secret_token is not None:
            _secrets.reset(secret_token)


def traced(module):
    """Log async pipeline boundaries without exposing model credentials."""
    def decorate(function):
        @wraps(function)
        async def wrapped(*args,**kwargs):
            context=_context.get()
            if not context:
                return await function(*args,**kwargs)
            inputs=dict(inspect.signature(function).bind_partial(*args,**kwargs).arguments)
            inputs.pop('self',None)
            config=inputs.pop('config',None)
            if config is not None:
                inputs['model']={k:getattr(config,k,'') for k in ('model','translation_model','vision_model')}
            identifiers=dict(context[1],module=module)
            for value in inputs.values():
                candidate=value[0] if isinstance(value,list) and value else value
                if hasattr(candidate,'page'):
                    identifiers['page']=candidate.page
                    identifiers['source_ids']=[v.source_id for v in value if hasattr(v,'source_id')] if isinstance(value,list) else [getattr(candidate,'source_id',getattr(candidate,'primary_source_id',''))]
                    break
            with trace_scope(context[0],**identifiers):
                started=perf_counter()
                emit('start',inputs=inputs)
                try:
                    result=await function(*args,**kwargs)
                    emit('finish',seconds=round(perf_counter()-started,3),output=result)
                    return result
                except Exception as exc:
                    emit('error',seconds=round(perf_counter()-started,3),error=str(exc),error_type=type(exc).__name__)
                    raise
        return wrapped
    return decorate
