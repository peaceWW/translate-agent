"""HTTP-independent document mutation use cases."""
from app.services.blocking import run_blocking
import logging

logger = logging.getLogger(__name__)


class DocumentApplication:
    def __init__(self, agent, repository_factory):
        self.agent = agent
        self.repository_factory = repository_factory

    async def upload(self, filename, content, user_id):
        async with self.agent.operation():
            return await self._upload(filename, content, user_id)

    async def _upload(self, filename, content, user_id):
        meta = await self.agent.save_upload(filename, content, user_id)
        if self.agent.object_files.enabled:
            return meta
        try:
            await run_blocking(self.repository_factory().add_owner, meta.doc_id, user_id)
        except BaseException:
            # Cancellation may arrive after add_owner committed in its worker.
            # Compensate both stores, including that committed ownership row.
            try:
                await run_blocking(self.agent.delete_doc, meta.doc_id)
                await run_blocking(self.repository_factory().forget_owner, meta.doc_id)
            except Exception:
                logger.exception('Upload compensation requires retry doc=%s', meta.doc_id)
            raise
        return meta

    async def delete(self, doc_id):
        async with self.agent.operation():
            await run_blocking(self.agent.delete_doc, doc_id)
            await run_blocking(self.repository_factory().forget_owner, doc_id)

    async def start(self, doc_id, request, config):
        # Reserve before yielding to the worker that snapshots old PDF pages.
        async with self.agent.operation():
            return await self.agent.begin_translation_async(doc_id, request, config)
