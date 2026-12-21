from functools import wraps
import inspect
from time import perf_counter

from app.system.trace import emit, trace_context, trace_scope


def traced(module):
    """Log async pipeline boundaries without exposing model credentials."""
    def decorate(function):
        @wraps(function)
        async def wrapped(*args,**kwargs):
            context=trace_context.get()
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
