from fastapi import APIRouter, Depends, HTTPException
from app.system.model.schema import LLMConfig
from app.system.model.provider import create_model_service
from app.system.auth.dependencies import current_user, require_admin
from app.system.model.config import load_model_config, save_model_config
from app.system.blocking import run_blocking

router = APIRouter(prefix='/api/llm', tags=['models'], dependencies=[Depends(current_user)])
service = create_model_service()
KEY_FIELDS = ('api_key', 'translation_api_key', 'vision_api_key')


def mask_config(config: LLMConfig) -> LLMConfig:
    masked = config.model_copy()
    for field in KEY_FIELDS:
        if getattr(masked, field):
            setattr(masked, field, "****")
    return masked


@router.get("/preset/deepseek")
async def get_deepseek_preset() -> LLMConfig:
    return mask_config(await run_blocking(load_model_config))


@router.get('/health')
async def model_health(force: bool = False):
    """Model endpoint availability; `force=1` bypasses the probe cache."""
    return await service.availability(force=force)


@router.get('/config')
@router.get('/config/raw', deprecated=True)
def get_config():
    return mask_config(load_model_config())


@router.put('/config')
def update_config(body: LLMConfig, user=Depends(require_admin)):
    try:
        saved = save_model_config(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return mask_config(saved)


@router.post('/test')
async def test_connection():
    return await service.test_connection(await run_blocking(load_model_config))
