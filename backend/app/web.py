"""Production entry point: API and prebuilt SPA on one port."""
import os
from pathlib import Path
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from app.main import app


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


static_dir = Path(os.environ['FRONTEND_DIST'])
app.mount('/', SPAFiles(directory=static_dir, html=True), name='frontend')
