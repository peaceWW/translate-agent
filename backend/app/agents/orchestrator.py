from __future__ import annotations

import json
import logging
import asyncio
from time import perf_counter
from app.services.page_pipeline import ordered_pages
from app.services.translation_trace import trace_scope, emit
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

import aiofiles

from app.agents.translator import TranslationAgent
from app.agents.page_repair import PageRepairAgent
from app.agents.layout_condenser import LayoutCondenser, char_budget_from_decision
from app.agents.vision_translator import VisionTranslationAgent
from app.agents.layout_annotator import LayoutAnnotator
from app.core.config import get_settings
from app.models.schemas import (
    ChatRequest,
    ChatResponse,
    DocumentMeta,
    LayoutBlock,
    LLMConfig,
    QASummary,
    TranslateRequest,
    TranslateResult,
    TranslatedBlock,
)
from app.services.llm import LLMService, ModelUnavailable
from app.services.layout_absorb import apply_semantic_absorbs
from app.services.layout_rebuild import rebind_cached_translations
from app.services.translation_validation import validate_page, validate_result, normalized, is_literal
from app.services.page_renderer import PageRenderer
from app.services.pdf_composer import PDFComposerService, LAYOUT_VERSION
from app.services.pdf_parser import PDFParserService
from app.services.pdf_regions import RegionRules
from app.services.qa import QAService
from app.services.object_storage import ObjectFiles
from app.services.task_repository import TaskRepository, RUNNING, atomic_json, DocumentBusy
from app.services.file_publication import FilePublication, UploadCoordinator
from threading import RLock
from app.services.structured_translator import StructuredTranslator

logger = logging.getLogger(__name__)


class DocumentAgent:
    """Orchestrates: parse → vision translate → QA → compose."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.object_files = ObjectFiles(self.settings)
        self.store = TaskRepository(self.settings.data_dir)
        self.publication = FilePublication(self.settings, self.object_files)
        self._state_lock = RLock()
        self._executing = set()
        # User-requested stops: flagged docs + the asyncio task of each live run.
        self._stop_requested: set[str] = set()
        self._run_tasks: dict[str, asyncio.Task] = {}
        self.uploads = UploadCoordinator(self.publication, self.get_meta, self._save_index,
            self._assert_idle, self.assert_current_run, self.output_pdf_path, self._state_lock)
        self.llm = LLMService()
        self.parser = PDFParserService(RegionRules(enabled=self.settings.pdf_region_analysis))
        self.composer = PDFComposerService()
        self.renderer = PageRenderer()
        self.translator = TranslationAgent(self.llm)
        self.vision = VisionTranslationAgent(self.llm)
        self.layout_annotator = LayoutAnnotator(self.llm)
        self.structured = StructuredTranslator(self.llm)
        self.page_repair = PageRepairAgent(self.llm)
        self.condenser = LayoutCondenser(self.llm)
        self.qa = QAService()
        self._docs: dict[str, DocumentMeta] = {}
        self._layouts: dict[str, list[LayoutBlock]] = {}
        self._results: dict[str, TranslateResult] = {}
        self._load_index()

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
            self.store.save_index(self._docs.values())

    def result_revision(self, doc_id):
        return self.store.revision(doc_id)

    def assert_current_run(self, doc_id, run_id):
        if self._docs[doc_id].translation_run_id != run_id:
            raise ValueError('翻译任务已更新，拒绝旧任务写入')

    def startup(self):
        self._docs.clear()
        self._layouts.clear()
        self._results.clear()
        self._load_index()
        self.recover_interrupted()

    def recover_interrupted(self):
        """Called only after the server acquires its exclusive workspace lease."""
        for meta in self._docs.values():
            result = self.get_result(meta.doc_id)
            if result and result.translation_run_id != meta.translation_run_id:
                meta.status = 'failed'
                meta.output_ready = False
                meta.completed_pages = []
                meta.translated_pages = []
                meta.message = '任务发布未完成，结果版本不一致，请重新翻译'
            if meta.status in RUNNING:
                result = self.get_result(meta.doc_id)
                same_run = result and result.translation_run_id == meta.translation_run_id
                meta.completed_pages = self.store.valid_published_pages(meta) if same_run else []
                meta.translated_pages = self.store.valid_published_pages(
                    meta, set(meta.translated_pages) | set(meta.completed_pages)) if same_run else []
                meta.current_page = None
                self.fail_translation(meta.doc_id, '服务重启导致任务中断，可重试；已发布页面保留')
            if meta.oss_upload_status == 'uploading':
                meta.oss_upload_status = 'failed'
                meta.oss_upload_message = '上传因服务重启中断，请重试；本地文件已保留'
        self._save_index()

    def _assert_idle(self, doc_id):
        meta = self._docs[doc_id]
        if meta.status in RUNNING or meta.oss_upload_status == 'uploading' or doc_id in self._executing:
            raise DocumentBusy('该文档正在处理，请等待完成')

    def _start_maintenance(self, doc_id, status):
        with self._state_lock:
            self._assert_idle(doc_id)
            meta = self._docs[doc_id]
            before = meta.model_copy(deep=True)
            self._executing.add(doc_id)
            try:
                meta.status = status
                meta.completed_pages = []
                meta.output_ready = False
                self._save_index()
            except Exception:
                for key, value in before:
                    setattr(meta, key, value)
                self._executing.discard(doc_id)
                raise
            return before

    async def save_upload(self, filename: str, content: bytes, user_id: str | None = None) -> DocumentMeta:
        doc_id = uuid4().hex
        doc_dir = self._doc_dir(doc_id)
        doc_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = doc_dir / "source.pdf"
        async with aiofiles.open(pdf_path, "wb") as f:
            await f.write(content)

        try:
            page_count = self.parser.page_count(pdf_path)
            if self.object_files.enabled:
                if not user_id:
                    raise ValueError('OSS 上传需要登录用户')
                await asyncio.to_thread(self.object_files.put, doc_id, user_id, filename, content)
                pdf_path.unlink()
        except Exception:
            pdf_path.unlink(missing_ok=True)
            if self.object_files.enabled:
                try:
                    await asyncio.to_thread(self.object_files.delete_objects, doc_id)
                    await asyncio.to_thread(self.object_files.forget, doc_id)
                except Exception:
                    logger.exception('OSS upload compensation failed doc=%s', doc_id)
            raise
        meta = DocumentMeta(
            doc_id=doc_id,
            filename=filename,
            page_count=page_count,
            status="uploaded",
            progress=0.0,
            created_at=datetime.now(timezone.utc).isoformat(),
            message="上传成功，待翻译",
        )
        self._docs[doc_id] = meta
        self._save_index()
        return meta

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
        self.store.save_result(result)
        self._results[result.doc_id] = result
        if result.status in {'completed', 'failed'}:
            self._log_quality_result(result)

    async def _save_result_async(self, result: TranslateResult) -> None:
        """Persist without blocking the loop: result.json grows to megabytes."""
        self.assert_current_run(result.doc_id, result.translation_run_id)
        await asyncio.to_thread(self.store.save_result, result)
        self._results[result.doc_id] = result
        if result.status in {'completed', 'failed'}:
            self._log_quality_result(result)

    def upload_translated(self, doc_id, path=None, *, required=False):
        return self.uploads.upload(doc_id, path, required=required)

    async def upload_translated_async(self, doc_id, path=None, *, required=False):
        return await self.uploads.upload_async(doc_id, path, required=required)

    async def _publish_completed(self, result):
        if self.object_files.enabled or self.settings.upload_translated_to_oss:
            await self.upload_translated_async(result.doc_id, Path(result.output_pdf), required=self.object_files.enabled)
        self._save_result(result)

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
        with self._state_lock:
            before = self._docs[doc_id].model_copy(deep=True)
            previous_result = self.get_result(doc_id)
            try:
                return self._begin_translation(doc_id, req, config)
            except Exception:
                for key, value in before:
                    setattr(self._docs[doc_id], key, value)
                if previous_result is not None:
                    self._results[doc_id] = previous_result
                else:
                    self._results.pop(doc_id, None)
                raise

    def _begin_translation(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> str:
        self._assert_idle(doc_id)
        meta = self._docs[doc_id]
        pages = req.pages if req.pages is not None else list(range(1, meta.page_count+1))
        if not pages or any(isinstance(p, bool) or p < 1 or p > meta.page_count for p in pages):
            raise ValueError('请选择有效页码，范围为 1 到文档总页数')
        selected = sorted(set(pages))
        previous = self.get_result(doc_id)
        same_language = meta.target_lang == req.target_lang and meta.source_lang == req.source_lang
        if previous and not same_language and len(selected) != meta.page_count:
            raise ValueError("更换翻译语种时请选择全文，避免混合不同语种的译文")
        if not same_language:
            previous = None
        previous_layout = self.get_layout(doc_id) if previous else []
        if req.repair_only and (not previous or meta.target_lang != req.target_lang or meta.source_lang != req.source_lang):
            raise ValueError("补译需要相同语种的已有翻译任务")
        next_run = uuid4().hex
        retained_pages = list(meta.translated_pages) if previous else []
        # Snapshot last published pages before changing the active run. A failed
        # retry must leave the previous translation readable.
        for page in retained_pages:
            target = self._doc_dir(doc_id) / 'runs' / next_run / f'page-{page}.pdf'
            if meta.output_ready and self.output_pdf_path(doc_id).exists():
                self.composer.copy_page(self.output_pdf_path(doc_id), target, page)
            else:
                self.composer.copy_page(self.page_pdf_path(doc_id, page), target, 1)
        meta.selected_pages = selected
        meta.protected_terms = list(config.protected_terms)
        meta.translated_pages = retained_pages
        meta.translation_run_id = next_run
        if previous:
            snapshot = self._doc_dir(doc_id) / 'runs' / meta.translation_run_id / 'retry-source.json'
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
        meta.status = "queued"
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
        self._save_result(TranslateResult(
            doc_id=doc_id, translation_run_id=meta.translation_run_id,
            status="queued", progress=1, message=meta.message,
            blocks=[b.model_copy(deep=True) for b in previous.blocks] if previous else [],
            qa=QASummary(),
            layout_report=kept_report,
        ))
        self._save_index()
        return meta.translation_run_id

    def stop_translation(self, doc_id: str) -> dict:
        """User-requested stop of the live run; completed pages stay readable.

        Also settles zombie runs (status running but no live task, e.g. after a
        crash) so a stuck document can always be stopped, deleted or retried.
        """
        with self._state_lock:
            if doc_id not in self._docs:
                raise ValueError("文档不存在")
            if self._docs[doc_id].status not in RUNNING:
                raise ValueError("当前没有正在进行的翻译")
            self._stop_requested.add(doc_id)
            task = self._run_tasks.get(doc_id)
            executing = doc_id in self._executing
        if task is not None and not task.done():
            task.cancel()
            return {"ok": True, "message": "正在停止翻译，已完成的页面会保留"}
        if not executing:
            # No live task owns the run: settle it right here.
            self.fail_translation(doc_id, '已手动停止翻译')
            self._stop_requested.discard(doc_id)
        return {"ok": True, "message": "已停止翻译，已完成的页面仍可查看"}

    def fail_translation(self, doc_id: str, message: str) -> None:
        meta = self._docs[doc_id]
        meta.status = "failed"
        meta.output_ready = False
        meta.message = f"{message}；已完成 {len(meta.completed_pages)}/{len(meta.selected_pages or range(1, meta.page_count + 1))} 页仍可查看"
        result = self.get_result(doc_id)
        if result and result.translation_run_id == meta.translation_run_id:
            result.status = "failed"
            result.progress = meta.progress
            result.message = meta.message
            self._save_result(result)
        self._save_index()

    async def run_translation(self, doc_id: str, req: TranslateRequest,
                              config: LLMConfig | None = None, run_id: str | None = None) -> TranslateResult:
        if doc_id not in self._docs:
            raise ValueError("文档不存在")
        config = config or self.llm.load_config()
        run_id = run_id or self.begin_translation(doc_id, req, config)
        if self._docs[doc_id].translation_run_id != run_id:
            raise ValueError("翻译任务已更新")
        if self._docs[doc_id].status != "queued":
            raise ValueError("任务不在待执行状态，拒绝重复执行")
        if doc_id in self._executing:
            raise ValueError('翻译任务已被认领')
        self._executing.add(doc_id)
        task = asyncio.current_task()
        if task is not None:
            self._run_tasks[doc_id] = task
        trace_path = self._doc_dir(doc_id) / 'runs' / run_id / 'translation.jsonl'
        with trace_scope(trace_path, doc_id=doc_id, run_id=run_id,
                         secrets=(config.api_key, config.translation_api_key, config.vision_api_key)):
            emit('run_start', selected_pages=self._docs[doc_id].selected_pages)
            try:
                if doc_id in self._stop_requested:
                    # Stopped between queueing and execution.
                    raise asyncio.CancelledError()
                # Pre-flight: refuse doomed runs in seconds when the endpoint
                # is down, instead of burning timeouts on every page.
                await self.llm.ensure_available()
                result = await self._translate_pages(doc_id, req, config)
                emit('run_finish', status=result.status, qa=result.qa, layout_report=result.layout_report)
                return result
            except asyncio.CancelledError:
                message = '已手动停止翻译' if doc_id in self._stop_requested else '任务已中断，可重试'
                emit('run_error', error_type='CancelledError', error=message)
                if self._docs[doc_id].translation_run_id == run_id:
                    self.fail_translation(doc_id, message)
                raise
            except Exception as exc:
                emit('run_error', error_type=type(exc).__name__, error=str(exc))
                if self._docs[doc_id].translation_run_id == run_id:
                    self.fail_translation(doc_id, str(exc) or '任务已中断，可重试')
                raise
            finally:
                self._executing.discard(doc_id)
                self._run_tasks.pop(doc_id, None)
                self._stop_requested.discard(doc_id)

    async def _translate_pages(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> TranslateResult:
        meta = self._docs[doc_id]
        result = self.get_result(doc_id)
        assert result is not None
        meta.status = "parsing"
        meta.progress = 5
        meta.message = f"正在解析本次选中的 {len(meta.selected_pages)} 页版面..."
        self._save_index()
        pdf_path = await asyncio.to_thread(self.source_pdf_path, doc_id)
        emit("parse_start", input=str(pdf_path), pages=meta.selected_pages)
        blocks = await asyncio.to_thread(self.parser.parse, pdf_path, asset_dir=self._doc_dir(doc_id) / "assets",
                                         pages=meta.selected_pages)
        emit("parse_finish", blocks=blocks)
        for block in blocks:
            block.meta["body_font"] = config.body_font
        from app.services.personal_terms import apply_terms
        apply_terms(blocks, set(meta.selected_pages or range(1,meta.page_count+1)), meta.protected_terms)
        old_layout = self.get_layout(doc_id)
        blocks = [b for b in blocks if b.page not in meta.translated_pages or b.page in meta.selected_pages] + [
            b.model_copy(deep=True) for b in old_layout if b.page in meta.translated_pages and b.page not in meta.selected_pages]
        blocks.sort(key=lambda b: b.page)
        self._layouts[doc_id] = blocks
        self.store.save_layout(doc_id, blocks)
        if not any(b.text.strip() for b in blocks):
            raise ValueError("未识别到可翻译文本，暂不支持扫描版 PDF")

        meta.status = "annotating"
        meta.progress = 8
        meta.message = "正在标注版面策略（角色 / strategy_id）…"
        self._save_index()
        run_dir = self._doc_dir(doc_id) / "runs" / (meta.translation_run_id or "default")
        render_dir = run_dir / "page-images"
        scale = float(getattr(config, "vision_scale", 2.0) or 2.0)
        retry_cache = None
        snapshot = run_dir / 'retry-source.json'
        if req.repair_only and snapshot.exists():
            retry_cache = json.loads(snapshot.read_text(encoding='utf8'))
        contexts = [b.model_copy(deep=True) for b in blocks]
        context_pages = set(meta.selected_pages) | {b.page for b in contexts}
        context_lock = asyncio.Lock()

        async def repair_context(page_number):
            # Adjacent pages are only needed if translation fails. Cache them
            # within this run, without adding them to translation/layout output.
            neighbors = {p for p in (page_number - 1, page_number + 1) if 1 <= p <= meta.page_count}
            async with context_lock:
                missing = sorted(neighbors - context_pages)
                if missing:
                    emit("context_parse_start", pages=missing, for_page=page_number)
                    extra = await asyncio.to_thread(self.parser.parse, pdf_path,
                        asset_dir=self._doc_dir(doc_id) / "assets", pages=missing)
                    contexts.extend(extra)
                    context_pages.update(missing)
                    emit("context_parse_finish", pages=missing, for_page=page_number, blocks=extra)
            return ([b for b in contexts if b.page == page_number - 1],
                    [b for b in contexts if b.page == page_number + 1])

        annotate_stats = dict(pages=0, candidates=0, llm=0, heuristic=0, failed=0)

        aggregate = dict(version=LAYOUT_VERSION, status="in_progress", translated_blocks=0,
                         retained_blocks=[], details=[], page_count=0, protected_regions_checked=0,
                         translation_mode="vision", layout_decisions=[], pixel_warnings=[],
                         page_failures=[], layout_annotations=annotate_stats)
        # Keep diagnostics for retained pages; replace a page's entries only
        # after its replacement PDF has successfully passed composition.
        page_report_keys = ('retained_blocks', 'layout_decisions', 'block_outcomes',
                            'style_warnings', 'page_timings', 'page_failures')
        for key in page_report_keys:
            aggregate[key] = list(result.layout_report.get(key, []))
        # ── Page-level vision translation with classic text fallback ──
        _translate_sem = asyncio.Semaphore(max(6, self.settings.llm_concurrency))
        # Prefer vision whenever a VL model is configured / detected; else text pipeline.
        use_vision = config.has_vision_model()

        async def _classic_one(block: LayoutBlock) -> TranslatedBlock:
            async with _translate_sem:
                try:
                    translated = await self.translator.translate_block(
                        block, source_lang=req.source_lang, target_lang=req.target_lang,
                        config=config,
                    )
                    return validate_result(block, translated, req.target_lang)
                except ModelUnavailable:
                    # Endpoint outage: no point queueing more doomed fallback work.
                    raise
                except Exception as exc:
                    return TranslatedBlock(
                        source_id=block.source_id, page=block.page, type=block.type,
                        source_text=block.text,
                        translated_text=f'[翻译失败: {exc}]',
                        translate=True,
                    )

        async def _fallback_failed(page_blocks: list[LayoutBlock],
                                   page_results: list[TranslatedBlock]) -> list[TranslatedBlock]:
            by_id = {tb.source_id: tb for tb in page_results}
            need = [
                b for b in page_blocks
                if b.translate and (b.text or "").strip()
                and by_id.get(b.source_id)
                and by_id[b.source_id].translated_text.startswith("[翻译失败:")
            ]
            if not need:
                return page_results
            logger.info('translation fallback page=%s blocks=%s reasons=%s',
                need[0].page, len(need), [by_id[b.source_id].qa.get('translation_status', 'invalid') for b in need])
            if use_vision:
                # Vision failures arrive per page: repair them with one batched
                # structured request instead of N per-block calls. Units that
                # still fail fall through to _classic_one inside translate_page_units.
                repaired = await self.structured.translate_page_units(
                    need,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                    config=config,
                    translate_block_fn=_classic_one,
                )
            else:
                repaired = await asyncio.gather(*[_classic_one(b) for b in need])
            for tb in repaired:
                by_id[tb.source_id] = tb
            order = {b.source_id: i for i, b in enumerate(page_blocks)}
            return sorted(by_id.values(), key=lambda t: order.get(t.source_id, 10_000))

        run_dir = self._doc_dir(doc_id) / "runs" / (meta.translation_run_id or "default")
        render_dir = run_dir / "page-images"
        scale = float(getattr(config, "vision_scale", 2.0) or 2.0)

        chrome_cache = {}  # Per-run: model configuration and target language are frozen.
        async def prepare_page(page_number):
            started = perf_counter()
            aggregate = {}
            page_blocks = [b for b in blocks if b.page == page_number]
            image_path = render_dir / f"page-{page_number}.png"
            if meta.selected_pages and page_number not in meta.selected_pages:
                return page_blocks, [], {}, {}, dict(render=0, annotate=0, translate=0), 0, 0
            if use_vision:
                emit("render_start", page=page_number)
                await asyncio.to_thread(self.renderer.render_page, pdf_path, page_number,
                                        image_path, scale=scale)
            emit("render_finish", page=page_number, skipped=not use_vision)
            rendered = perf_counter()
            stats = await self.layout_annotator.annotate_page(
                page_blocks, config=config, use_llm=True,
                image_path=image_path if use_vision and self.settings.layout_annotate_images else None,
                only_uncertain=self.settings.layout_only_uncertain,
            )
            apply_terms(page_blocks, set(meta.selected_pages or range(1,meta.page_count+1)), meta.protected_terms)
            annotated = perf_counter()
            reusable = {}
            if retry_cache:
                rebound = rebind_cached_translations(page_blocks,
                    [LayoutBlock.model_validate(x) for x in retry_cache['layout'] if x['page'] == page_number],
                    [TranslatedBlock.model_validate(x) for x in retry_cache['blocks'] if x['page'] == page_number])
                checked = validate_page(page_blocks, rebound, req.target_lang)
                reusable = {t.source_id: t for t in checked
                            if t.qa.get('translation_status') in {'translated', 'protected'}}
                for t in checked:
                    if t.qa.get('translation_status') == 'merged' and t.qa.get('merged_into') in reusable:
                        reusable[t.source_id] = t
            reusable_page = [reusable[b.source_id] for b in page_blocks if b.source_id in reusable]
            pending_page = [b for b in page_blocks if b.source_id not in reusable]
            total = max(sum(1 for b in page_blocks if b.translate and (b.text or "").strip()), 1)

            cached_results = list(reusable_page)
            pending_blocks = []
            for block in pending_page:
                key = (normalized(block.text), req.target_lang)
                cached = chrome_cache.get(key) if block.meta.get('chrome') in {'header', 'footer'} else None
                if cached is not None:
                    cached_results.append(cached.model_copy(deep=True, update={
                        'source_id': block.source_id, 'page': block.page, 'source_text': block.text,
                        'qa': {**cached.qa, 'cached_translation': True},
                    }))
                elif block.translate and is_literal(block.text):
                    cached_results.append(TranslatedBlock(source_id=block.source_id, page=block.page,
                        type=block.type, source_text=block.text, translated_text=block.text,
                        translate=True, qa={'translation_status': 'protected'}))
                else:
                    pending_blocks.append(block)

            if use_vision:
                image_path = render_dir / f"page-{page_number}.png"
                if not image_path.exists():
                    await asyncio.to_thread(
                        self.renderer.render_page, pdf_path, page_number, image_path, scale=scale,
                    )
                page_results = await self.vision.translate_page(
                    pending_blocks,
                    image_path,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                    config=config,
                )
                page_results = validate_page(page_blocks, page_results + cached_results, req.target_lang)
                vision_ok = sum(
                    1 for tb in page_results
                    if tb.translate and tb.qa.get("vision") is True
                )
                aggregate.setdefault("vision_blocks", 0)
                aggregate["vision_blocks"] += vision_ok
                failed_before = sum(
                    1 for tb in page_results if tb.translated_text.startswith("[翻译失败:")
                )
                if failed_before:
                    page_results = await _fallback_failed(page_blocks, page_results)
                    aggregate.setdefault("text_fallbacks", 0)
                    aggregate["text_fallbacks"] += failed_before
                # Merge √ / continuation scraps so Composer does not drop the
                # complete Chinese translation as a "smaller overlapping block".
                page_results = apply_semantic_absorbs(page_blocks, page_results)
            else:
                aggregate["translation_mode"] = "text"
                page_results = await self.structured.translate_page_units(
                    pending_blocks,
                    source_lang=req.source_lang,
                    target_lang=req.target_lang,
                    config=config,
                    translate_block_fn=_classic_one,
                )
                page_results.extend(cached_results)

            page_results = validate_page(page_blocks, page_results, req.target_lang)
            if not use_vision:
                page_results = await _fallback_failed(page_blocks, page_results)
            failed = sum(
                1 for tb in page_results
                if tb.translated_text.startswith('[翻译失败:')
            )
            if failed:
                prev_blocks, next_blocks = await repair_context(page_number)
                page_results, repaired = await self.page_repair.repair_page(
                    page_blocks, page_results,
                    source_lang=req.source_lang, target_lang=req.target_lang,
                    config=config, prev_blocks=prev_blocks, next_blocks=next_blocks,
                )
                page_results = validate_page(page_blocks, page_results, req.target_lang)
                failed = sum(1 for tb in page_results if tb.translated_text.startswith('[翻译失败:'))
                if repaired:
                    aggregate.setdefault('page_repairs', 0)
                    aggregate['page_repairs'] += repaired
            layout_by_id = {b.source_id: b for b in page_blocks}
            for tb in page_results:
                block = layout_by_id[tb.source_id]
                if block.meta.get('chrome') in {'header', 'footer'} and tb.qa.get('translation_status') == 'translated':
                    chrome_cache[(normalized(block.text), req.target_lang)] = tb.model_copy(deep=True)
            absorbed = sum(1 for tb in page_results if tb.translated_text.startswith('[MERGED_INTO:'))
            if absorbed:
                aggregate.setdefault('semantic_merges', 0)
                aggregate['semantic_merges'] += absorbed
            timings = dict(render=round(rendered-started, 3),
                           annotate=round(annotated-rendered, 3),
                           translate=round(perf_counter()-annotated, 3))
            logger.info("page preparation doc=%s run=%s page=%s timings=%s", doc_id,
                        meta.translation_run_id, page_number, timings)
            emit("page_validation", page=page_number, results=page_results, failed=failed, total=total)
            return page_blocks, page_results, aggregate, stats, timings, total, failed

        meta.status = "translating"
        selected_pages = tuple(meta.selected_pages or range(1, meta.page_count + 1))
        async def prepare_selected(index):
            return await prepare_page(selected_pages[index - 1])

        meta.current_page = selected_pages[0]
        meta.message = "正在识别并翻译页面…"
        self._save_index()
        # Per-page QA summaries: rechecking every accumulated block on each page
        # is O(pages × blocks); check once per changed page and fold instead.
        page_qa: dict[int, QASummary] = {}
        prior_blocks: dict[int, list[TranslatedBlock]] = {}
        for tb in result.blocks:
            prior_blocks.setdefault(tb.page, []).append(tb)
        for page, items in prior_blocks.items():
            page_qa[page] = self.qa.check(items, target_lang=req.target_lang)
        async with ordered_pages(prepare_selected, len(selected_pages), self.settings.page_concurrency, self.settings.page_prefetch) as prepared:
            async for selected_index, values in prepared:
                page_number = selected_pages[selected_index - 1]
                page_blocks, page_results, counts, stats, timings, total, failed = values
                if page_number not in meta.selected_pages:
                    emit("page_preserved", page=page_number, translated=page_number in meta.translated_pages)
                    if page_number not in meta.translated_pages:
                        await asyncio.to_thread(self.composer.copy_page, pdf_path,
                                                self.page_pdf_path(doc_id, page_number), page_number)
                    continue
                meta.current_page = page_number
                for key, value in counts.items():
                    if isinstance(value, (int, float)):
                        aggregate[key] = aggregate.get(key, 0) + value
                    else:
                        aggregate[key] = value
                annotate_stats['pages'] += 1
                for key in ('candidates', 'llm', 'heuristic', 'failed'):
                    annotate_stats[key] += stats.get(key, 0)
                compose_started = perf_counter()
                meta.progress = 5 + 90 * ((selected_index - 1) + .8) / len(selected_pages)
                meta.status = "composing"
                if failed:
                    meta.message = (
                        f"第 {page_number}/{meta.page_count} 页：已翻译 {total - failed}/{total} 段"
                        f"（{failed} 段仍失败，将保留原文），正在校验并排版"
                    )
                else:
                    meta.message = (
                        f"第 {page_number}/{meta.page_count} 页：已翻译 {total}/{total} 段，"
                        f"正在校验并排版（Anchor/Flow）"
                    )
                self._save_index()
                report = {}
                emit("compose_start", page=page_number, blocks=page_blocks, translations=page_results)
                try:
                    # Native PDF work must not block the event loop serving progress requests.
                    await asyncio.to_thread(self.composer.compose_page, pdf_path,
                                            self.page_pdf_path(doc_id, page_number), page_number,
                                            page_blocks, page_results, report=report)
                    # 排版穷尽的块先尝试无损精简译文再重排一次，而不是直接保留原文。
                    report, page_results, condensed_count = await self._condense_and_refit(
                        doc_id, pdf_path, page_number, page_blocks, page_results, report,
                        target_lang=req.target_lang, config=config)
                    if condensed_count:
                        aggregate.setdefault('layout_condensations', 0)
                        aggregate['layout_condensations'] += condensed_count
                    emit("compose_finish", page=page_number, report=report)
                except ValueError as exc:
                    # 单页排版/校验失败（如保护区像素差异超阈值）：跳过该页、保留
                    # 原文或既有译文，记录日志并继续其余页，而不是中断整个任务。
                    # CancelledError/ModelUnavailable 不是 ValueError，仍按原语义传播。
                    timings['compose'] = round(perf_counter() - compose_started, 3)
                    aggregate.setdefault('page_timings', []).append(dict(page=page_number, **timings))
                    reason = str(exc) or '排版校验未通过'
                    logger.error("page compose failed, skipping page doc=%s run=%s page=%s error=%s",
                                 doc_id, meta.translation_run_id, page_number, reason)
                    emit("page_skipped", page=page_number, error=reason)
                    aggregate['page_failures'] = [entry for entry in aggregate['page_failures']
                                                  if entry.get('page') != page_number]
                    aggregate['page_failures'].append({'page': page_number, 'reason': reason})
                    aggregate["details"] = [
                        f"第 {entry['page']} 页：{entry['reason']}"
                        for entry in aggregate["retained_blocks"]
                    ]
                    aggregate["details"].extend(
                        f"第 {entry['page']} 页：{entry['reason']}（整页排版失败，该页保留原文或既有译文）"
                        for entry in aggregate["page_failures"]
                    )
                    aggregate["status"] = "needs_review"
                    result.layout_report = dict(aggregate)
                    meta.progress = 5 + 90 * selected_index / len(selected_pages)
                    meta.message = (f"第 {page_number} 页排版校验未通过已跳过，"
                                    f"已完成 {selected_index}/{len(selected_pages)} 个所选页")
                    result.status = "translating"
                    result.progress = meta.progress
                    result.message = meta.message
                    await self._save_result_async(result)
                    self._save_index()
                    await asyncio.sleep(0)
                    continue
                for key in page_report_keys:
                    aggregate[key] = [entry for entry in aggregate[key] if entry.get('page') != page_number]
                timings['compose'] = round(perf_counter() - compose_started, 3)
                aggregate.setdefault('page_timings', []).append(dict(page=page_number, **timings))
                logger.info("page completed doc=%s run=%s page=%s timings=%s", doc_id,
                            meta.translation_run_id, page_number, timings)
                # Persist only fully prepared pages; other workers may be annotating.
                await asyncio.to_thread(self.store.save_layout, doc_id, [
                    b for b in blocks if b.page <= page_number
                    or (b.page in meta.translated_pages and b.page not in selected_pages)])
                result.blocks = [b for b in result.blocks if b.page != page_number] + page_results
                result.blocks.sort(key=lambda b: b.page)
                page_qa[page_number] = self.qa.check(page_results, target_lang=req.target_lang)
                result.qa = QAService.merge(page_qa.values())
                for key in ("translated_blocks", "protected_regions_checked"):
                    aggregate[key] += report.get(key, 0)
                if report.get('absorbed_blocks'):
                    aggregate.setdefault('absorbed_blocks', 0)
                    aggregate['absorbed_blocks'] += report['absorbed_blocks']
                for entry in report.get("retained_blocks", []):
                    if entry.get("reason") == "没有有效译文，已保留原文":
                        entry["reason"] = "块级/页级翻译失败，已保留原文（非解析漏块）"
                aggregate["retained_blocks"].extend(report.get("retained_blocks", []))
                aggregate.setdefault("layout_decisions", []).extend(report.get("layout_decisions", []))
                aggregate.setdefault("block_outcomes", []).extend(report.get("block_outcomes", []))
                counts = {}
                for item in aggregate["block_outcomes"]:
                    key = f"{item['translation_status']}/{item['layout_status']}"
                    counts[key] = counts.get(key, 0) + 1
                aggregate["coverage_counts"] = counts
                aggregate["details"] = [
                    f"第 {entry['page']} 页：{entry['reason']}"
                    for entry in aggregate["retained_blocks"]
                ]
                aggregate["details"].extend(
                    f"第 {entry['page']} 页：{entry['reason']}（整页排版失败，该页保留原文或既有译文）"
                    for entry in aggregate["page_failures"]
                )
                # Surface a short layout trail in details for TOC / failed fits (easy to scan in UI).
                for decision in report.get("layout_decisions", []):
                    if decision.get("element") == "toc" or str(decision.get("result", "")).startswith("保留原文"):
                        aggregate["details"].append(
                            f"第 {decision.get('page')} 页排版[{decision.get('element')}] "
                            f"{decision.get('text_preview')} | {decision.get('strategy')} | "
                            f"align={decision.get('align')} | {decision.get('result')}"
                        )
                aggregate.setdefault("pixel_warnings", []).extend(report.get("pixel_warnings", []))
                aggregate.setdefault("style_warnings", []).extend(report.get("style_warnings", []))
                if aggregate.get("pixel_warnings"):
                    aggregate["details"].extend(aggregate["pixel_warnings"])
                aggregate["page_count"] = selected_index
                aggregate["details"].extend(
                    f"第 {entry['page']} 页：{entry['reason']}" for entry in aggregate["style_warnings"]
                )
                aggregate["status"] = "needs_review" if (aggregate["retained_blocks"]
                                                         or aggregate["pixel_warnings"]
                                                         or aggregate["style_warnings"]
                                                         or aggregate["page_failures"]) else "in_progress"
                result.layout_report = dict(aggregate)
                meta.progress = 5 + 90 * selected_index / len(selected_pages)
                meta.message = f"已完成 {selected_index}/{len(selected_pages)} 个所选页，可查看已完成页面"
                result.status = "translating"
                result.progress = meta.progress
                result.message = meta.message
                await self._save_result_async(result)
                # Publish only after the checked PDF and its result are durably available.
                meta.completed_pages.append(page_number)
                meta.translated_pages = sorted(set(meta.translated_pages) | {page_number})
                meta.current_page = selected_pages[selected_index] if selected_index < len(selected_pages) else None
                meta.status = "translating"
                self._save_index()
                await asyncio.sleep(0)

        meta.status = "composing"
        meta.current_page = None
        meta.message = "所有页面已可阅读，正在合并全文 PDF..."
        self._save_index()
        emit("assemble_start", page_count=meta.page_count)
        await asyncio.to_thread(self.composer.assemble_pages, pdf_path, self.output_pdf_path(doc_id),
                                [self.page_pdf_path(doc_id, p) if p in meta.translated_pages else None
                                 for p in range(1, meta.page_count + 1)])
        emit("assemble_finish", output=str(self.output_pdf_path(doc_id)))
        skipped_pages = aggregate.get("page_failures") or []
        result.layout_report["status"] = "needs_review" if (aggregate["retained_blocks"]
                                                            or aggregate.get("pixel_warnings")
                                                            or aggregate.get("style_warnings")
                                                            or skipped_pages) else "passed"
        if result.layout_report["status"] == "needs_review":
            result.qa.overall_pass = False
            result.qa.details.append("排版检查存在保留原文或保护区差异，请查看排版检查")
        if skipped_pages:
            pages_note = '、'.join(f"第 {entry['page']} 页" for entry in skipped_pages)
            result.qa.overall_pass = False
            result.qa.details.append(f"{len(skipped_pages)} 页排版校验未通过已跳过：{pages_note}")
        result.status = "completed"
        result.progress = 100
        result.output_pdf = str(self.output_pdf_path(doc_id))
        if skipped_pages:
            result.message = f"翻译完成（{len(skipped_pages)} 页排版校验未通过，已保留原文或既有译文）"
        else:
            result.message = "翻译完成" if result.qa.overall_pass else "翻译完成（存在 QA 告警）"
        await self._publish_completed(result)
        meta.status = "completed"
        meta.output_ready = True
        meta.progress = 100
        meta.message = result.message
        self._save_index()
        return result

    async def _condense_and_refit(self, doc_id: str, pdf_path: Path, page_number: int,
                                  page_blocks: list[LayoutBlock], page_results: list[TranslatedBlock],
                                  report: dict, *, target_lang: str,
                                  config: LLMConfig) -> tuple[dict, list[TranslatedBlock], int]:
        """Second layout pass for blocks whose wording — not geometry — is the blocker.

        Blocks that exhausted every compression level keep the original language
        only because the translation itself is too long. Re-word them once
        (validated information-lossless), then re-compose the page. The retry
        report fully replaces the first one for this page; blocks that still do
        not fit keep their retention.
        """
        exhausted = {entry['source_id']: entry for entry in report.get('retained_blocks', [])
                     if str(entry.get('reason', '')).startswith('当前排版策略用尽')}
        if not exhausted:
            return report, page_results, 0
        decisions = {d.get('source_id'): d for d in report.get('layout_decisions', [])
                     if d.get('source_id') in exhausted}
        by_id = {tb.source_id: tb for tb in page_results}
        payload = []
        for sid, tb in by_id.items():
            if sid not in exhausted or tb.translated_text.startswith(('[翻译失败:', '[MERGED_INTO:')):
                continue
            decision = decisions.get(sid) or {}
            # TOC / glossary rows mirror reference lists: re-wording them is a
            # content risk with no layout payoff — leave them retained.
            if decision.get('strategy_id') in {'toc_table', 'terms_rows'}:
                continue
            budget = char_budget_from_decision(decision)
            if budget <= 0:
                continue
            payload.append({'source_id': sid, 'type': tb.type.value,
                            'source_text': tb.source_text, 'translation': tb.translated_text,
                            'budget': budget})
        if not payload:
            return report, page_results, 0
        meta = self._docs.get(doc_id)
        if meta is not None:
            meta.message = (f"第 {page_number}/{meta.page_count} 页：{len(payload)} 处译文超出版面，"
                            f"正在无损精简后重排…")
            self._save_index()
        logger.info('layout condense doc=%s page=%s blocks=%s', doc_id, page_number,
                    [b['source_id'] for b in payload])
        try:
            condensed = await self.condenser.condense(payload, target_lang=target_lang, config=config)
        except Exception:
            logger.exception('layout condense failed page=%s', page_number)
            return report, page_results, 0
        if not condensed:
            return report, page_results, 0
        for sid, text in condensed.items():
            tb = by_id[sid]
            tb.qa['layout_condensed'] = True
            tb.qa['pre_condense_translation'] = tb.translated_text
            tb.translated_text = text
        retry: dict = {}
        await asyncio.to_thread(self.composer.compose_page, pdf_path,
                                self.page_pdf_path(doc_id, page_number), page_number,
                                page_blocks, page_results, report=retry)
        return retry, page_results, len(condensed)

    def rebuild_layout(self, doc_id: str) -> TranslateResult:
        self._start_maintenance(doc_id, 'composing')
        meta = self._docs[doc_id]
        try:
            result = self._rebuild_layout(doc_id)
            if self.object_files.enabled or self.settings.upload_translated_to_oss:
                self.upload_translated(doc_id, Path(result.output_pdf), required=self.object_files.enabled)
            meta.status = 'completed'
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
        from app.services.personal_terms import apply_terms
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
        self.store.save_layout(doc_id, fresh)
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
        before = self._start_maintenance(doc_id, 'translating')
        meta = self._docs[doc_id]
        try:
            value = await self._retranslate_block(doc_id, source_id, **kwargs)
            if value is None:
                for key, previous in before:
                    setattr(meta, key, previous)
            else:
                meta.status = 'completed' if meta.output_ready else 'failed'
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
            source = await asyncio.to_thread(self.source_pdf_path, doc_id)
            await asyncio.to_thread(self.composer.compose, source, self.output_pdf_path(doc_id), layout, new_blocks, report=report)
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


# Singleton used by API
document_agent = DocumentAgent()
