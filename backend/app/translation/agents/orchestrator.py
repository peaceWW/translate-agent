from __future__ import annotations
from app.translation.agents.layout_annotator import LayoutAnnotator
from app.translation.agents.layout_condenser import LayoutCondenser
from app.translation.agents.page_repair import PageRepairAgent
from app.translation.agents.translator import TranslationAgent
from app.translation.agents.vision_translator import VisionTranslationAgent
from app.translation.application.page_publication import PagePublication
from app.translation.application.run_lifecycle import RunLifecycle
from app.translation.application.translation_workflow import TranslationWorkflow
from app.translation.bootstrap import build_application
from app.system.config import get_settings
from app.system.model.schema import LLMConfig
from app.translation.schemas import ChatRequest, ChatResponse, DocumentMeta, LayoutBlock, TranslateRequest, TranslateResult, TranslatedBlock
from app.system.blocking import run_blocking
from app.translation.services.pdf_runtime import run_pdf
from app.translation.services.file_publication import FilePublication, UploadCoordinator
from app.translation.services.layout_rebuild import rebind_cached_translations
from app.translation.services.lazy import LazyService
from app.system.model.provider import create_model_service
from app.system.storage.provider import create_storage
from app.translation.services.page_renderer import PageRenderer
from app.translation.services.pdf_composer import PDFComposerService, LAYOUT_VERSION
from app.translation.services.pdf_parser import PDFParserService
from app.translation.services.pdf_regions import RegionRules
from app.translation.services.qa import QAService
from app.translation.services.snapshot_writer import SnapshotWriter
from app.translation.services.structured_translator import StructuredTranslator
from app.translation.services.task_repository import TaskRepository
from app.translation.services.translation_validation import validate_page, validate_result
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Optional
from uuid import uuid4
import asyncio
import json
import logging

logger = logging.getLogger(__name__)


class DocumentAgent:
    """Orchestrates: parse → vision translate → QA → compose."""

    def __init__(self, *, settings=None, dependencies=None, load=True) -> None:
        self.settings = settings or get_settings()
        dependencies = dependencies or {}
        self.writer = SnapshotWriter(getattr(self.settings, "snapshot_max_pending", 32))
        self._closing = False
        self._starting = set()
        self._background_tasks = set()
        self._pending_result_writes = {}
        self.object_files = dependencies.get("object_files") or create_storage(self.settings)
        self.store = dependencies.get("store") or TaskRepository(self.settings.data_dir)
        self.publication = dependencies.get("publication") or FilePublication(self.settings, self.object_files)
        self._state_lock = RLock()
        self._executing = set()
        # User-requested stops: flagged docs + the asyncio task of each live run.
        self._stop_requested: set[str] = set()
        self._run_tasks: dict[str, asyncio.Task] = {}
        self.uploads = UploadCoordinator(self.publication, self.get_meta, self._save_index,
            self._assert_idle, self.assert_current_run, self.output_pdf_path, self._state_lock)
        self.llm = dependencies.get("llm") or create_model_service(self.settings)
        self.llm.settings = self.settings
        self.parser = dependencies.get("parser") or PDFParserService(RegionRules(enabled=self.settings.pdf_region_analysis))
        self.composer = dependencies.get("composer") or PDFComposerService()
        self.renderer = dependencies.get("renderer") or PageRenderer()
        self.translator = dependencies.get("translator") or TranslationAgent(self.llm)
        self.vision = dependencies.get("vision") or VisionTranslationAgent(self.llm)
        self.layout_annotator = dependencies.get("layout_annotator") or LayoutAnnotator(self.llm)
        self.structured = dependencies.get("structured") or StructuredTranslator(self.llm)
        self.page_repair = dependencies.get("page_repair") or PageRepairAgent(self.llm)
        self.condenser = dependencies.get("condenser") or LayoutCondenser(self.llm)
        self.qa = dependencies.get("qa") or QAService()
        self._docs: dict[str, DocumentMeta] = {}
        self._layouts: dict[str, list[LayoutBlock]] = {}
        self._results: dict[str, TranslateResult] = {}
        for name, dependency in dependencies.items():
            if name not in {"store", "llm", "parser", "composer", "renderer", "translator", "vision", "layout_annotator", "structured", "page_repair", "condenser", "qa", "object_files", "publication"}:
                raise ValueError(f"Unknown dependency: {name}")
            setattr(self, name, dependency)
        self.lifecycle = RunLifecycle(self)
        self.pages = PagePublication(self)
        self.workflow = TranslationWorkflow(self)
        if load:
            self._load_index()

    @asynccontextmanager
    async def operation(self):
        if self._closing:
            from app.translation.services.task_repository import DocumentBusy
            raise DocumentBusy('服务正在停止，请稍后重试')
        task = asyncio.current_task()
        added = task not in self._background_tasks
        if added:
            self.track_task(task)
        try:
            yield
        finally:
            if added:
                self._background_tasks.discard(task)

    async def begin_translation_async(self, doc_id, req, config):
        with self._state_lock:
            self._assert_idle(doc_id)
            self._starting.add(doc_id)
        try:
            return await run_blocking(self.lifecycle.begin_translation, doc_id, req, config, reserved=True)
        except asyncio.CancelledError:
            if self._docs[doc_id].status == "queued":
                self.fail_translation(doc_id, "任务启动已中断，可重试")
            raise
        finally:
            self._starting.discard(doc_id)

    def track_task(self, task):
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def shutdown(self):
        self._closing = True
        tasks = set(self._background_tasks) | set(self._run_tasks.values())
        tasks.discard(asyncio.current_task())
        for task in tasks:
            task.cancel()
        if tasks:
            from app.system.blocking import drain_on_cancel
            await drain_on_cancel(asyncio.gather(*tasks, return_exceptions=True))
        await self.writer.close()

    def _index_path(self) -> Path:
        return self.store.index_path

    def _doc_dir(self, doc_id: str) -> Path:
        return self.store.document_dir(doc_id)

    def _load_index(self) -> None:
        path = self._index_path()
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            dirty = False
            for item in raw:
                meta = DocumentMeta.model_validate(item)
                # Self-healing: if the doc directory was deleted (e.g. by delete_doc
                # but the index wasn't saved, or Windows file lock prevented rmtree),
                # skip it and mark the index for rewrite.
                doc_dir = self._doc_dir(meta.doc_id)
                if not doc_dir.exists():
                    dirty = True
                    continue
                if "output_ready" not in item:
                    meta.output_ready = meta.status == "completed" and self.output_pdf_path(meta.doc_id).exists()
                if "translated_pages" not in item:
                    selected = set(meta.selected_pages or range(1, meta.page_count + 1))
                    available = set(meta.completed_pages)
                    if meta.output_ready:
                        available.update(selected)
                    meta.translated_pages = sorted(selected & available)
                    meta.completed_pages = sorted(selected & set(meta.completed_pages))
                    dirty = True
                self._docs[meta.doc_id] = meta
            # Rewrite index if any stale entries were removed
            # Startup reconciliation persists under the workspace writer lease.

    def _save_index(self) -> None:
        with self._state_lock:
            self.writer.write(self.store.save_index, list(self._docs.values()))

    def result_revision(self, doc_id):
        return self.store.revision(doc_id)

    def assert_current_run(self, doc_id, run_id):
        return self.lifecycle.assert_current_run(doc_id, run_id)

    def startup(self):
        self._docs.clear()
        self._layouts.clear()
        self._results.clear()
        self._load_index()
        self.recover_interrupted()

    def recover_interrupted(self):
        return self.lifecycle.recover_interrupted()

    def _assert_idle(self, doc_id):
        return self.lifecycle._assert_idle(doc_id)

    def _start_maintenance(self, doc_id, status):
        return self.lifecycle._start_maintenance(doc_id, status)

    async def save_upload(self, filename: str, content: bytes, user_id: str | None = None) -> DocumentMeta:
        doc_id = uuid4().hex
        doc_dir = self._doc_dir(doc_id)
        doc_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = doc_dir / 'source.pdf'
        try:
            await run_blocking(pdf_path.write_bytes, content)
            page_count = await run_pdf(self.parser.page_count, pdf_path)
            if self.object_files.enabled:
                if not user_id:
                    raise ValueError('OSS 上传需要登录用户')
                await run_blocking(self.object_files.put, doc_id, user_id, filename, content)
                pdf_path.unlink()
            meta = DocumentMeta(doc_id=doc_id, filename=filename, page_count=page_count,
                status='uploaded', progress=0.0, created_at=datetime.now(timezone.utc).isoformat(),
                message='上传成功，待翻译')
            with self._state_lock:
                self._docs[doc_id] = meta
                try:
                    self._save_index()
                except Exception:
                    self._docs.pop(doc_id, None)
                    raise
            return meta
        except BaseException:
            pdf_path.unlink(missing_ok=True)
            if self.object_files.enabled:
                try:
                    await run_blocking(self.object_files.delete_objects, doc_id)
                    await run_blocking(self.object_files.forget, doc_id)
                except Exception:
                    logger.exception('OSS upload compensation failed doc=%s', doc_id)
            try:
                doc_dir.rmdir()  # Only remove the newly allocated directory if empty.
            except OSError:
                pass
            raise

    def list_docs(self) -> list[DocumentMeta]:
        return sorted(self._docs.values(), key=lambda d: d.created_at, reverse=True)

    def get_meta(self, doc_id: str) -> Optional[DocumentMeta]:
        return self._docs.get(doc_id)

    def delete_doc(self, doc_id: str) -> None:
        with self._state_lock:
            self._assert_idle(doc_id)
            self._executing.add(doc_id)
        try:
            self._delete_doc(doc_id)
        finally:
            self._executing.discard(doc_id)

    def _delete_doc(self, doc_id: str) -> None:
        """Delete a document and all associated files (source, translation, assets)."""
        if doc_id not in self._docs:
            raise ValueError("文档不存在")
        has_remote = self.object_files.enabled or bool(self.object_files.get(doc_id, 'translated'))
        if has_remote:
            self.object_files.delete_objects(doc_id)
        import shutil
        directory = self._doc_dir(doc_id)
        if directory.exists():
            shutil.rmtree(directory)  # Failure must be visible; never report false success.
        if has_remote:
            self.object_files.forget(doc_id)
        with self._state_lock:
            self._docs.pop(doc_id, None)
            self._results.pop(doc_id, None)
            self._layouts.pop(doc_id, None)
            self._save_index()

    def get_result(self, doc_id: str) -> Optional[TranslateResult]:
        if doc_id in self._results:
            return self._results[doc_id]
        result_path = self._doc_dir(doc_id) / "result.json"
        if result_path.exists():
            result = TranslateResult.model_validate(json.loads(result_path.read_text(encoding="utf-8")))
            self._results[doc_id] = result
            return result
        return None

    def get_layout(self, doc_id: str) -> list[LayoutBlock]:
        if doc_id in self._layouts:
            return self._layouts[doc_id]
        layout_path = self._doc_dir(doc_id) / "layout.json"
        if layout_path.exists():
            data = json.loads(layout_path.read_text(encoding="utf-8"))
            blocks = [LayoutBlock.model_validate(x) for x in data]
            self._layouts[doc_id] = blocks
            return blocks
        return []

    def source_pdf_path(self, doc_id: str) -> Path:
        path = self._doc_dir(doc_id) / "source.pdf"
        if self.object_files.enabled:
            return self.object_files.materialize(doc_id, path)
        return path

    def output_pdf_path(self, doc_id: str) -> Path:
        return self._doc_dir(doc_id) / "translated.pdf"

    def _save_result(self, result: TranslateResult) -> None:
        self.assert_current_run(result.doc_id, result.translation_run_id)
        self.writer.write(self.store.save_result, result)
        self._results[result.doc_id] = result
        if result.status in {'completed', 'failed'}:
            self._log_quality_result(result)

    async def _save_result_async(self, result: TranslateResult, *, publish_cache=True) -> None:
        """Freeze the queued result and prevent a run switch until it settles."""
        with self._state_lock:
            self.assert_current_run(result.doc_id, result.translation_run_id)
            self._pending_result_writes[result.doc_id] = self._pending_result_writes.get(result.doc_id, 0) + 1
        try:
            snapshot = result.model_copy(deep=True)
            await self.writer.submit(self.store.save_result, snapshot)
            self.assert_current_run(snapshot.doc_id, snapshot.translation_run_id)
            if publish_cache:
                self._results[snapshot.doc_id] = snapshot
            if snapshot.status in {'completed', 'failed'}:
                self._log_quality_result(snapshot)
        finally:
            remaining = self._pending_result_writes[result.doc_id] - 1
            if remaining:
                self._pending_result_writes[result.doc_id] = remaining
            else:
                self._pending_result_writes.pop(result.doc_id, None)

    def upload_translated(self, doc_id, path=None, *, required=False):
        return self.uploads.upload(doc_id, path, required=required)

    async def upload_translated_async(self, doc_id, path=None, *, required=False):
        async with self.operation():
            return await self.uploads.upload_async(doc_id, path, required=required)

    async def _publish_completed(self, result, *, publish_cache=True):
        self.assert_current_run(result.doc_id, result.translation_run_id)
        if self.object_files.enabled or self.settings.upload_translated_to_oss:
            await self.upload_translated_async(result.doc_id, Path(result.output_pdf), required=self.object_files.enabled)
        await self._save_result_async(result, publish_cache=publish_cache)

    @staticmethod
    def _log_quality_result(result: TranslateResult) -> None:
        logger.info('内容保真检查 doc_id=%s run_id=%s passed=%s missing_paragraphs=%s',
                    result.doc_id, result.translation_run_id, result.qa.overall_pass,
                    result.qa.missing_paragraphs)
        for detail in result.qa.details:
            logger.warning('内容保真检查 doc_id=%s: %s', result.doc_id, detail)

    def page_pdf_path(self, doc_id: str, page_number: int) -> Path:
        meta = self._docs[doc_id]
        if not meta.translation_run_id:
            raise ValueError("该任务没有逐页结果")
        return self._doc_dir(doc_id) / "runs" / meta.translation_run_id / f"page-{page_number}.pdf"

    def begin_translation(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> str:
        return self.lifecycle.begin_translation(doc_id, req, config)

    def _begin_translation(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> str:
        return self.lifecycle._begin_translation(doc_id, req, config)

    def stop_translation(self, doc_id: str) -> dict:
        return self.lifecycle.stop_translation(doc_id)

    def fail_translation(self, doc_id: str, message: str) -> None:
        return self.lifecycle.fail_translation(doc_id, message)

    async def run_translation(self, doc_id: str, req: TranslateRequest,
                              config: LLMConfig | None = None, run_id: str | None = None) -> TranslateResult:
        return await self.lifecycle.run_translation(doc_id, req, config, run_id)

    async def _translate_pages(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> TranslateResult:
        return await self.workflow._translate_pages(doc_id, req, config)

    async def _condense_and_refit(self, doc_id: str, pdf_path: Path, page_number: int,
                                  page_blocks: list[LayoutBlock], page_results: list[TranslatedBlock],
                                  report: dict, *, target_lang: str,
                                  config: LLMConfig) -> tuple[dict, list[TranslatedBlock], int]:
        return await self.workflow._condense_and_refit(doc_id, pdf_path, page_number, page_blocks, page_results, report, target_lang=target_lang, config=config)

    def rebuild_layout(self, doc_id: str) -> TranslateResult:
        self._start_maintenance(doc_id, 'composing')
        meta = self._docs[doc_id]
        try:
            result = self._rebuild_layout(doc_id)
            if self.object_files.enabled or self.settings.upload_translated_to_oss:
                self.upload_translated(doc_id, Path(result.output_pdf), required=self.object_files.enabled)
            self.lifecycle.transition(meta, 'completed')
            self._save_index()
            return result
        except Exception as exc:
            self.fail_translation(doc_id, str(exc))
            raise
        finally:
            self._executing.discard(doc_id)

    def _rebuild_layout(self, doc_id: str) -> TranslateResult:
        """Recompose cached translations without another model call."""
        meta = self.get_meta(doc_id)
        result = self.get_result(doc_id)
        if not meta or not result:
            raise ValueError("尚无可重排的译文")
        old = [b.model_copy(deep=True) for b in self.get_layout(doc_id)]
        fresh = self.parser.parse(self.source_pdf_path(doc_id), self._doc_dir(doc_id) / "assets")
        font_profile = next((b.meta.get('body_font') for b in old if b.meta.get('body_font')), 'yahei')
        from app.translation.services.personal_terms import apply_terms
        apply_terms(fresh, set(meta.translated_pages), meta.protected_terms)
        for block in fresh:
            block.meta["body_font"] = font_profile
        for page in sorted({b.page for b in fresh}):
            self.layout_annotator.annotate_page_heuristic([b for b in fresh if b.page == page])
        apply_terms(fresh, set(meta.translated_pages), meta.protected_terms)
        rebound = rebind_cached_translations(fresh, old, result.blocks)
        rebound = validate_page(fresh, rebound, meta.target_lang)
        report = dict(version=LAYOUT_VERSION, status='passed', page_count=meta.page_count,
                      translated_blocks=0, protected_regions_checked=0, absorbed_blocks=0,
                      retained_blocks=[], details=[], layout_decisions=[], block_outcomes=[],
                      pixel_warnings=[], style_warnings=[], coverage_counts={})
        # Keep HTML / font resources bounded to one page, just as translation
        # does. A whole-document insert_htmlbox session can exhaust native RAM.
        stage = self._doc_dir(doc_id) / 'runs' / f'layout-rebuild-{uuid4().hex}'
        page_files = [None] * meta.page_count
        pages = sorted(set(meta.translated_pages))
        for index, page in enumerate(pages, 1):
            meta.current_page = page
            meta.progress = 5 + 90 * (index - 1) / max(1, len(pages))
            meta.message = f'正在逐页重排第 {page}/{meta.page_count} 页'
            self._save_index()
            page_report = {}
            target = stage / f'page-{page}.pdf'
            self.composer.compose_page(self.source_pdf_path(doc_id), target, page,
                                       fresh, rebound, report=page_report)
            page_files[page - 1] = target
            for key in ('translated_blocks', 'protected_regions_checked', 'absorbed_blocks'):
                report[key] += page_report.get(key, 0)
            for key in ('retained_blocks', 'details', 'layout_decisions', 'block_outcomes',
                        'pixel_warnings', 'style_warnings'):
                report[key].extend(page_report.get(key, []))
            for key, count in page_report.get('coverage_counts', {}).items():
                report['coverage_counts'][key] = report['coverage_counts'].get(key, 0) + count
        if report['retained_blocks'] or report['pixel_warnings'] or report['style_warnings']:
            report['status'] = 'needs_review'
        self.composer.assemble_pages(self.source_pdf_path(doc_id), self.output_pdf_path(doc_id), page_files)
        result.blocks = rebound
        self._layouts[doc_id] = fresh
        self.writer.write(self.store.save_layout, doc_id, fresh)
        result.status = "completed"
        result.output_pdf = str(self.output_pdf_path(doc_id))
        result.layout_report = report
        result.qa = self.qa.check(rebound, target_lang=meta.target_lang)
        if report['status'] != 'passed':
            result.qa.overall_pass = False
            result.qa.details.append('重排存在保留原文或样式告警，请查看排版报告')
        result.message = "重排完成" if report['status'] == 'passed' else "重排完成（部分区域保留原文，请核对）"
        self._save_result(result)
        meta.output_ready = True
        meta.progress = 100
        meta.current_page = None
        meta.message = result.message
        self._save_index()
        return result

    async def chat(self, req: ChatRequest, config: LLMConfig | None = None) -> ChatResponse:
        result = self.get_result(req.doc_id)
        layout = self.get_layout(req.doc_id)
        context_parts: list[str] = []
        if result:
            for b in result.blocks:
                if req.page and b.page != req.page:
                    continue
                if b.translate and b.translated_text:
                    context_parts.append(f"[P{b.page}] {b.source_text}\n→ {b.translated_text}")
        elif layout:
            for b in layout:
                if req.page and b.page != req.page:
                    continue
                if b.text:
                    context_parts.append(f"[P{b.page}] {b.text}")

        context = "\n\n".join(context_parts[:40]) or "(暂无文档内容)"
        prompt = (
            f"基于以下论文片段回答用户问题。若不确定请说明。\n\n"
            f"文档内容：\n{context}\n\n问题：{req.question}"
        )
        answer = await self.llm.chat(prompt, config=config)
        citations = [p.split("\n", 1)[0] for p in context_parts[:5]]
        return ChatResponse(answer=answer, citations=citations)

    async def retranslate_block(self, doc_id, source_id, **kwargs):
        async with self.operation():
            return await self._retranslate_guarded(doc_id, source_id, **kwargs)

    async def _retranslate_guarded(self, doc_id, source_id, **kwargs):
        before = self._start_maintenance(doc_id, 'translating')
        meta = self._docs[doc_id]
        try:
            value = await self._retranslate_block(doc_id, source_id, **kwargs)
            if value is None:
                for key, previous in before:
                    setattr(meta, key, previous)
            else:
                self.lifecycle.transition(meta, 'completed' if meta.output_ready else 'failed')
            self._save_index()
            return value
        except (Exception, asyncio.CancelledError) as exc:
            self.fail_translation(doc_id, str(exc) or '重译中断，请重试')
            raise
        finally:
            self._executing.discard(doc_id)

    async def _retranslate_block(
        self,
        doc_id: str,
        source_id: str,
        *,
        source_lang: str = "en",
        target_lang: str = "zh",
        manual_text: Optional[str] = None,
        config: LLMConfig | None = None,
    ) -> Optional[TranslatedBlock]:
        result = self.get_result(doc_id)
        layout = self.get_layout(doc_id)
        if not result:
            return None
        block = next((b for b in layout if b.source_id == source_id), None)
        if not block:
            return None

        if manual_text is not None:
            tb = TranslatedBlock(
                source_id=source_id,
                page=block.page,
                type=block.type,
                source_text=block.text,
                translated_text=manual_text,
                translate=block.translate,
            )
        else:
            tb = await self.translator.translate_block(
                block,
                source_lang=source_lang,
                target_lang=target_lang,
                config=config,
            )

        tb = validate_result(block, tb, target_lang)
        new_blocks = [tb if b.source_id == source_id else b for b in result.blocks]
        qa = self.qa.check(new_blocks, target_lang=target_lang)
        result.blocks = new_blocks
        result.qa = qa
        self._save_result(result)
        # A modified block must invalidate the previous PDF on any layout failure.
        report = {}
        meta = self.get_meta(doc_id)
        try:
            source = await run_blocking(self.source_pdf_path, doc_id)
            await run_pdf(self.composer.compose, source, self.output_pdf_path(doc_id), layout, new_blocks, report=report)
            result.output_pdf = str(self.output_pdf_path(doc_id))
            result.status = 'completed'
            result.message = '区块重译与排版完成'
            await self._publish_completed(result)
            if meta:
                meta.output_ready = True
                meta.message = result.message
        except Exception as exc:
            result.status = 'failed'
            result.message = f'区块重译排版失败：{exc}'
            if meta:
                meta.message = result.message
            result.output_pdf = None
            report.update(version=LAYOUT_VERSION, status="failed", details=[str(exc)])
            result.qa.overall_pass = False
            if meta:
                meta.output_ready = False
        result.layout_report = report
        self._save_result(result)
        self._log_quality_result(result)
        self._save_index()
        self._results[doc_id] = result
        return tb


# Compatibility entry point; importing the module never loads documents.
document_agent = LazyService(lambda: build_application(get_settings(), factory=DocumentAgent))
