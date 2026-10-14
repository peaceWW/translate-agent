from fastapi import APIRouter, Depends
from sqlalchemy import delete
from app.models.schemas import LLMConfig
from app.services.llm import LLMService
from app.services.accounts import current_user, user_config, engine, configs

router = APIRouter(prefix='/api/llm', tags=['personal models'], dependencies=[Depends(current_user)])
service = LLMService()


def mask_config(config: LLMConfig) -> LLMConfig:
    masked = config.model_copy()
    for field in ("api_key", "translation_api_key", "vision_api_key"):
        if getattr(masked, field):
            setattr(masked, field, "****")
    return masked


@router.get("/preset/deepseek")
async def get_deepseek_preset() -> LLMConfig:
    return mask_config(service.deepseek_config())

@router.get('/config')
async def get_config(user=Depends(current_user)):
    cfg = user_config(user['id'])
    for key in ('api_key','translation_api_key','vision_api_key'):
        if getattr(cfg,key): setattr(cfg,key,'****')
    return cfg

@router.get('/config/raw')
async def get_raw(user=Depends(current_user)):
    return user_config(user['id'])

def resolve(config, user):
    current = user_config(user['id'])
    if config is None: return current
    for key in ('api_key','translation_api_key','vision_api_key'):
        if '****' in getattr(config,key): setattr(config,key,getattr(current,key))
    config.protected_terms = []
    return config

@router.put('/config')
async def save_config(config: LLMConfig, user=Depends(current_user)):
    cfg = resolve(config,user)
    with engine().begin() as db:
        db.execute(delete(configs).where(configs.c.user_id==user['id']))
        db.execute(configs.insert().values(user_id=user['id'],value=cfg.model_dump_json()))
    return cfg

@router.post('/test')
async def test_connection(config: LLMConfig | None = None, user=Depends(current_user)):
    return await service.test_connection(resolve(config,user))
