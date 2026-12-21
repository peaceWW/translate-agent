from __future__ import annotations
from app.system.model.schema import LLMConfig
from app.translation.schemas import QASummary, TranslateRequest, TranslateResult
from app.translation.services.document_state import set_status
from app.translation.services.pdf_composer import LAYOUT_VERSION
from app.translation.services.task_repository import RUNNING, atomic_json, DocumentBusy
from app.translation.services.translation_trace import trace_scope, emit
from uuid import uuid4
import asyncio
import logging

logger = logging.getLogger(__name__)


class RunLifecycle:
    """Lifecycle owner; the agent retains state aliases for legacy callers."""
    def __init__(self, agent):
        self.agent = agent

    def transition(self, meta, status):
        set_status(meta, status)

    def assert_current_run(self, doc_id, run_id):
        agent = self.agent
        if agent._docs[doc_id].translation_run_id != run_id:
            raise ValueError('翻译任务已更新，拒绝旧任务写入')

    def recover_interrupted(self):
        """Called only after the server acquires its exclusive workspace lease."""
        agent = self.agent
        for meta in agent._docs.values():
            result = agent.get_result(meta.doc_id)
            if result and result.translation_run_id != meta.translation_run_id:
                set_status(meta, 'failed')
                meta.output_ready = False
                meta.completed_pages = []
                meta.translated_pages = []
                meta.message = '任务发布未完成，结果版本不一致，请重新翻译'
            if meta.status in RUNNING:
                result = agent.get_result(meta.doc_id)
                same_run = result and result.translation_run_id == meta.translation_run_id
                meta.completed_pages = agent.store.valid_published_pages(meta) if same_run else []
                meta.translated_pages = agent.store.valid_published_pages(
                    meta, set(meta.translated_pages) | set(meta.completed_pages)) if same_run else []
                meta.current_page = None
                agent.fail_translation(meta.doc_id, '服务重启导致任务中断，可重试；已发布页面保留')
            if meta.oss_upload_status == 'uploading':
                meta.oss_upload_status = 'failed'
                meta.oss_upload_message = '上传因服务重启中断，请重试；本地文件已保留'
        agent._save_index()

    def _assert_idle(self, doc_id, *, allow_start=False):
        agent = self.agent
        meta = agent._docs[doc_id]
        if doc_id in agent._pending_result_writes:
            raise DocumentBusy("任务结果仍在保存，请等待完成")
        if doc_id in agent._starting and not allow_start:
            raise DocumentBusy("该文档正在准备翻译，请等待完成")
        if agent._closing:
            raise DocumentBusy("服务正在停止，请稍后重试")
        if meta.status in RUNNING or meta.oss_upload_status == 'uploading' or doc_id in agent._executing:
            raise DocumentBusy('该文档正在处理，请等待完成')

    def _start_maintenance(self, doc_id, status):
        agent = self.agent
        agent.writer.recover()
        with agent._state_lock:
            agent._assert_idle(doc_id)
            meta = agent._docs[doc_id]
            before = meta.model_copy(deep=True)
            agent._executing.add(doc_id)
            try:
                set_status(meta, status)
                meta.completed_pages = []
                meta.output_ready = False
                agent._save_index()
            except Exception:
                for key, value in before:
                    setattr(meta, key, value)
                agent._executing.discard(doc_id)
                raise
            return before

    def begin_translation(self, doc_id: str, req: TranslateRequest, config: LLMConfig, *, reserved=False) -> str:
        agent = self.agent
        agent.writer.recover()
        with agent._state_lock:
            before = agent._docs[doc_id].model_copy(deep=True)
            previous_result = agent.get_result(doc_id)
            try:
                return self._begin_translation(doc_id, req, config, reserved=reserved)
            except Exception:
                for key, value in before:
                    setattr(agent._docs[doc_id], key, value)
                if previous_result is not None:
                    agent._results[doc_id] = previous_result
                else:
                    agent._results.pop(doc_id, None)
                raise

    def _begin_translation(self, doc_id: str, req: TranslateRequest, config: LLMConfig, *, reserved=False) -> str:
        agent = self.agent
        self._assert_idle(doc_id, allow_start=reserved)
        meta = agent._docs[doc_id]
        pages = req.pages if req.pages is not None else list(range(1, meta.page_count+1))
        if not pages or any(isinstance(p, bool) or p < 1 or p > meta.page_count for p in pages):
            raise ValueError('请选择有效页码，范围为 1 到文档总页数')
        selected = sorted(set(pages))
        previous = agent.get_result(doc_id)
        same_language = meta.target_lang == req.target_lang and meta.source_lang == req.source_lang
        if previous and not same_language and len(selected) != meta.page_count:
            raise ValueError("更换翻译语种时请选择全文，避免混合不同语种的译文")
        if not same_language:
            previous = None
        previous_layout = agent.get_layout(doc_id) if previous else []
        if req.repair_only and (not previous or meta.target_lang != req.target_lang or meta.source_lang != req.source_lang):
            raise ValueError("补译需要相同语种的已有翻译任务")
        next_run = uuid4().hex
        retained_pages = list(meta.translated_pages) if previous else []
        # Snapshot last published pages before changing the active run. A failed
        # retry must leave the previous translation readable.
        for page in retained_pages:
            target = agent._doc_dir(doc_id) / 'runs' / next_run / f'page-{page}.pdf'
            if meta.output_ready and agent.output_pdf_path(doc_id).exists():
                agent.composer.copy_page(agent.output_pdf_path(doc_id), target, page)
            else:
                agent.composer.copy_page(agent.page_pdf_path(doc_id, page), target, 1)
        meta.selected_pages = selected
        meta.protected_terms = list(config.protected_terms)
        meta.translated_pages = retained_pages
        meta.translation_run_id = next_run
        if previous:
            snapshot = agent._doc_dir(doc_id) / 'runs' / meta.translation_run_id / 'retry-source.json'
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(snapshot, {
                'layout': [b.model_dump() for b in previous_layout],
                'blocks': [b.model_dump() for b in previous.blocks],
            })
        meta.translation_model = config.model
        meta.translation_provider = config.provider
        meta.source_lang = req.source_lang
        meta.target_lang = req.target_lang
        meta.oss_upload_status = "not_uploaded"
        meta.oss_upload_message = ""
        meta.oss_object_key = None
        meta.completed_pages = []
        meta.current_page = None
        meta.output_ready = False
        set_status(meta, "queued")
        meta.progress = 1
        meta.message = "已加入翻译队列"
        # A new run must not show the previous run's 处理结果 (retained blocks,
        # warnings, timings) for pages being re-translated. Diagnostics survive
        # only for kept pages whose existing translation stays in the output.
        kept_report = {"version": LAYOUT_VERSION, "status": "in_progress"}
        if previous:
            kept_report.update({
                key: [entry for entry in (previous.layout_report.get(key) or [])
                      if entry.get('page') not in set(selected)]
                for key in ('retained_blocks', 'layout_decisions', 'block_outcomes',
                            'style_warnings', 'page_timings', 'page_failures')
            })
        agent._save_result(TranslateResult(
            doc_id=doc_id, translation_run_id=meta.translation_run_id,
            status="queued", progress=1, message=meta.message,
            blocks=[b.model_copy(deep=True) for b in previous.blocks] if previous else [],
            qa=QASummary(),
            layout_report=kept_report,
        ))
        agent._save_index()
        return meta.translation_run_id

    def stop_translation(self, doc_id: str) -> dict:
        """User-requested stop of the live run; completed pages stay readable.

        Also settles zombie runs (status running but no live task, e.g. after a
        crash) so a stuck document can always be stopped, deleted or retried.
        """
        agent = self.agent
        with agent._state_lock:
            if doc_id not in agent._docs:
                raise ValueError("文档不存在")
            if agent._docs[doc_id].status not in RUNNING:
                raise ValueError("当前没有正在进行的翻译")
            agent._stop_requested.add(doc_id)
            task = agent._run_tasks.get(doc_id)
            executing = doc_id in agent._executing
        if task is not None and not task.done():
            task.get_loop().call_soon_threadsafe(task.cancel)
            return {"ok": True, "message": "正在停止翻译，已完成的页面会保留"}
        if not executing:
            # No live task owns the run: settle it right here.
            agent.fail_translation(doc_id, '已手动停止翻译')
            agent._stop_requested.discard(doc_id)
        return {"ok": True, "message": "已停止翻译，已完成的页面仍可查看"}

    def fail_translation(self, doc_id: str, message: str) -> None:
        agent = self.agent
        agent.writer.recover()
        meta = agent._docs[doc_id]
        set_status(meta, "failed")
        meta.output_ready = False
        meta.message = f"{message}；已完成 {len(meta.completed_pages)}/{len(meta.selected_pages or range(1, meta.page_count + 1))} 页仍可查看"
        result = agent.get_result(doc_id)
        if result and result.translation_run_id == meta.translation_run_id:
            result.status = "failed"
            result.progress = meta.progress
            result.message = meta.message
            agent._save_result(result)
        agent._save_index()

    async def run_translation(self, doc_id: str, req: TranslateRequest,
                              config: LLMConfig | None = None, run_id: str | None = None) -> TranslateResult:
        agent = self.agent
        if doc_id not in agent._docs:
            raise ValueError("文档不存在")
        config = config or agent.llm.load_config()
        run_id = run_id or agent.begin_translation(doc_id, req, config)
        if agent._docs[doc_id].translation_run_id != run_id:
            raise ValueError("翻译任务已更新")
        if agent._docs[doc_id].status != "queued":
            raise ValueError("任务不在待执行状态，拒绝重复执行")
        if doc_id in agent._executing:
            raise ValueError('翻译任务已被认领')
        agent._executing.add(doc_id)
        task = asyncio.current_task()
        if task is not None:
            agent._run_tasks[doc_id] = task
        trace_path = agent._doc_dir(doc_id) / 'runs' / run_id / 'translation.jsonl'
        with trace_scope(trace_path, doc_id=doc_id, run_id=run_id,
                         secrets=(config.api_key, config.translation_api_key, config.vision_api_key)):
            emit('run_start', selected_pages=agent._docs[doc_id].selected_pages)
            try:
                if doc_id in agent._stop_requested:
                    # Stopped between queueing and execution.
                    raise asyncio.CancelledError()
                # Pre-flight: refuse doomed runs in seconds when the endpoint
                # is down, instead of burning timeouts on every page.
                await agent.llm.ensure_available()
                result = await agent._translate_pages(doc_id, req, config)
                emit('run_finish', status=result.status, qa=result.qa, layout_report=result.layout_report)
                return result
            except asyncio.CancelledError:
                try:
                    await agent.writer.flush()
                except (Exception, asyncio.CancelledError):
                    pass  # All queued writes settled; record the failed run next.
                message = '已手动停止翻译' if doc_id in agent._stop_requested else '任务已中断，可重试'
                emit('run_error', error_type='CancelledError', error=message)
                if agent._docs[doc_id].translation_run_id == run_id:
                    agent.fail_translation(doc_id, message)
                raise
            except Exception as exc:
                try:
                    await agent.writer.flush()
                except (Exception, asyncio.CancelledError):
                    pass
                emit('run_error', error_type=type(exc).__name__, error=str(exc))
                if agent._docs[doc_id].translation_run_id == run_id:
                    agent.fail_translation(doc_id, str(exc) or '任务已中断，可重试')
                raise
            finally:
                agent._executing.discard(doc_id)
                agent._run_tasks.pop(doc_id, None)
                agent._stop_requested.discard(doc_id)
