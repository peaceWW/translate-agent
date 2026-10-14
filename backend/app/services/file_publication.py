"""Blocking file publication adapter; no task state is mutated here."""
from pathlib import Path
import asyncio
import logging
from app.services.task_repository import DocumentBusy

logger = logging.getLogger(__name__)
from app.services import accounts


class FilePublication:
    def __init__(self, settings, objects):
        self.settings = settings
        self.objects = objects

    def upload(self, doc_id: str, path: Path):
        s = self.settings
        if not all((s.s3_endpoint_url, s.s3_bucket, s.s3_access_key, s.s3_secret_key)):
            raise ValueError('请配置 OSS 地址、bucket 和访问凭据')
        owner = accounts.repository().owner(doc_id)
        if not owner:
            raise ValueError('未找到文件所属用户')
        return self.objects.put(doc_id, owner, 'translated.pdf', path.read_bytes(), kind='translated')


class UploadCoordinator:
    """Publication state transitions, with injected task persistence and version guards."""
    def __init__(self, publisher, get_meta, save_state, assert_idle, assert_current, output_path, state_lock):
        self.publisher = publisher
        self.get_meta = get_meta
        self.save_state = save_state
        self.assert_idle = assert_idle
        self.assert_current = assert_current
        self.output_path = output_path
        self.state_lock = state_lock

    def _begin_upload(self, doc_id, path):
        with self.state_lock:
            meta = self.get_meta(doc_id)
            if meta.oss_upload_status == 'uploading':
                raise DocumentBusy('译文正在上传，请等待完成')
            if path is None:
                self.assert_idle(doc_id)
                if meta.status != 'completed' or not meta.output_ready:
                    raise ValueError('请等待译文 PDF 生成完成后上传')
                path = self.output_path(doc_id)
            previous = (meta.oss_upload_status, meta.oss_upload_message, meta.oss_object_key)
            meta.oss_upload_status = 'uploading'
            meta.oss_upload_message = '正在上传译文并校验完整性'
            meta.oss_object_key = None
            try:
                self.save_state()
            except Exception:
                meta.oss_upload_status, meta.oss_upload_message, meta.oss_object_key = previous
                raise
            return meta.translation_run_id, path

    def _end_upload(self, doc_id, run_id, row=None, error=None, required=False):
        with self.state_lock:
            self.assert_current(doc_id, run_id)
            meta = self.get_meta(doc_id)
            meta.oss_upload_status = 'failed' if error else 'uploaded'
            meta.oss_upload_message = ('OSS 上传失败，本地译文已保留。请检查存储配置和连接后重试。'
                                       if error else '译文已上传 OSS，完整性校验通过')
            meta.oss_object_key = row['object_key'] if row else None
            self.save_state()
            if error:
                logger.warning('OSS upload failed doc=%s error_type=%s', doc_id, type(error).__name__)
                if required:
                    raise ValueError(meta.oss_upload_message) from error
            return meta

    def upload(self, doc_id, path=None, *, required=False):
        """Synchronous maintenance API; HTTP and translation use the async adapter."""
        run_id, path = self._begin_upload(doc_id, path)
        row, error = None, None
        try:
            row = self.publisher.upload(doc_id, path)
        except Exception as exc:
            error = exc
        return self._end_upload(doc_id, run_id, row, error, required)

    async def upload_async(self, doc_id, path=None, *, required=False):
        run_id, path = self._begin_upload(doc_id, path)
        # Shield the underlying worker: cancellation must not let another run
        # overwrite its file/object while the network operation is still active.
        worker = asyncio.create_task(asyncio.to_thread(self.publisher.upload, doc_id, path))
        row, error, cancelled = None, None, False
        try:
            row = await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
            try:
                row = await worker
            except Exception as exc:
                error = exc
        except Exception as exc:
            error = exc
        meta = self._end_upload(doc_id, run_id, row, error, required)
        if cancelled:
            raise asyncio.CancelledError()
        return meta
