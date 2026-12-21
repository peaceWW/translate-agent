"""Administrator diagnostics. Document bodies stay out of this surface."""
from collections import deque
from pathlib import Path
import re

from fastapi import APIRouter, Depends

from app.system.auth.dependencies import require_admin
from app.system.config import get_settings
from app.system.logging_setup import default_log_path
from app.system.model.config import load_model_config
from app.system.blocking import run_blocking

router = APIRouter(prefix='/api/admin', tags=['admin'], dependencies=[Depends(require_admin)])
_SECRET = re.compile(r'(?i)(api[_-]?key|secret|password|authorization|cookie)\s*[:=]\s*\S+')


def _redact(line: str) -> str:
    return _SECRET.sub(lambda match: match.group(1) + '=***', line)[:500]


def _tail(path: Path, limit: int = 80) -> list[str]:
    if not path.is_file():
        return []
    with path.open('r', encoding='utf-8', errors='replace') as handle:
        return [_redact(line.rstrip('\n')) for line in deque(handle, maxlen=limit)]


@router.get('/diagnostics')
async def diagnostics():
    settings = get_settings()
    log_path = default_log_path() if settings.log_file_enabled else None
    config = await run_blocking(load_model_config)
    return {
        'auth_mode': settings.auth_mode,
        'storage_backend': settings.storage_backend,
        'model': config.model,
        'base_url': config.base_url,
        'log_path': str(log_path) if log_path else '',
        'recent_logs': _tail(log_path) if log_path else [],
    }
