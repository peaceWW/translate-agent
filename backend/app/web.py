"""Production entry point: API and prebuilt SPA on one port."""
import os
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from app.main import app
from app.system.config import get_settings


class SPAFiles(StaticFiles):
    async def get_response(self, path, scope):
        path = path.replace(os.sep, "/")
        if path == 'api' or path.startswith('api/'):
            raise HTTPException(404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            # Only application routes fall back; missing assets must remain 404.
            if exc.status_code == 404 and (path in ('translate', 'history', 'models', 'terms')
                                          or path.startswith('translate/')):
                return await super().get_response('index.html', scope)
            raise


settings = get_settings()
static_dir = settings.config_path(settings.frontend_dist or '../frontend/dist')
app.mount('/', SPAFiles(directory=static_dir, html=True), name='frontend')
