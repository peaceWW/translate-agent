from fastapi import APIRouter, Depends
from app.models.schemas import LLMConfig
from app.services.llm import LLMService
from app.api.auth import current_user
from app.services.accounts import user_config, save_user_config
from app.services.blocking import run_blocking

router = APIRouter(prefix='/api/llm', tags=['personal models'], dependencies=[Depends(current_user)])
service = LLMService()
KEY_FIELDS = ('api_key', 'translation_api_key', 'vision_api_key')


def masked(cfg):
    public = cfg.model_copy(deep=True)
    for key in KEY_FIELDS:
        if getattr(public, key):
            setattr(public, key, '****')
    return public



def mask_config(config: LLMConfig) -> LLMConfig:
    masked = config.model_copy()
    for field in ("api_key", "translation_api_key", "vision_api_key"):
        if getattr(masked, field):
            setattr(masked, field, "****")
    return masked


@router.get("/preset/deepseek")
async def get_deepseek_preset() -> LLMConfig:
    return mask_config(service.deepseek_config())


@router.get('/health')
async def model_health(force: bool = False):
    """Model endpoint availability; `force=1` bypasses the probe cache."""
    return await service.availability(force=force)

@router.get('/config')
@router.get('/config/raw', deprecated=True)
def get_config(user=Depends(current_user)):
    return masked(service.normalize_config(user_config(user['id'])))


def resolve(config, user):
    current = user_config(user['id'])
    cfg = (config or current).model_copy(deep=True)
    for key in KEY_FIELDS:
        if getattr(cfg, key) == '****':
            setattr(cfg, key, getattr(current, key))
    cfg = service.normalize_config(cfg)
    cfg.protected_terms = []
    return cfg


@router.put('/config')
def save_config(config: LLMConfig, user=Depends(current_user)):
    cfg = resolve(config,user)
    save_user_config(user['id'], cfg)
    return masked(cfg)

@router.post('/test')
async def test_connection(config: LLMConfig | None = None, user=Depends(current_user)):
    return await service.test_connection(await run_blocking(resolve, config, user))
