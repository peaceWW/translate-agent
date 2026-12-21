from __future__ import annotations

import logging
import asyncio
from time import perf_counter
from app.translation.services.translation_trace import emit


from app.translation.schemas import LayoutBlock, TranslatedBlock
from app.system.model.client import ModelUnavailable
from app.translation.services.layout_absorb import apply_semantic_absorbs
from app.translation.services.layout_rebuild import rebind_cached_translations
from app.translation.services.translation_validation import validate_page, validate_result, normalized, is_literal

logger = logging.getLogger(__name__)


from app.translation.services.personal_terms import apply_terms
from app.translation.services.pdf_runtime import run_pdf

from app.translation.application.contracts import PreparedPage


class PagePreparation:
    """Run-local preparation. It receives service capabilities, never task storage."""
    def __init__(self, *, settings, renderer, translator, vision, layout_annotator, structured, page_repair):
        self.settings = settings
        self.renderer = renderer
        self.translator = translator
        self.vision = vision
        self.layout_annotator = layout_annotator
        self.structured = structured
        self.page_repair = page_repair

    async def _annotate(self, blocks, config, image_path):
        return await self.layout_annotator.annotate_page(
            blocks, config=config, use_llm=self.settings.layout_llm_enabled,
            image_path=image_path if self.settings.layout_annotate_images else None,
            only_uncertain=self.settings.layout_only_uncertain,
        )

    def build(self, *, doc_id, meta, req, config, pdf_path, blocks, render_dir, scale, retry_cache, repair_context):
        use_vision = config.has_vision_model()
        _translate_sem = asyncio.Semaphore(max(6, self.settings.llm_concurrency))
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


        chrome_cache = {}  # Per-run: model configuration and target language are frozen.
        async def prepare_page(page_number):
            started = perf_counter()
            aggregate = {}
            page_blocks = [b.model_copy(deep=True) for b in blocks if b.page == page_number]
            image_path = render_dir / f"page-{page_number}.png"
            if meta.selected_pages and page_number not in meta.selected_pages:
                return PreparedPage(page_blocks, [], {}, {}, dict(render=0, annotate=0, translate=0), 0, 0)
            if use_vision:
                emit("render_start", page=page_number)
                await run_pdf(self.renderer.render_page, pdf_path, page_number,
                                        image_path, scale=scale)
            emit("render_finish", page=page_number, skipped=not use_vision)
            rendered = perf_counter()
            stats = await self._annotate(page_blocks, config, image_path if use_vision else None)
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
                    await run_pdf(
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
            validated = perf_counter()
            if not use_vision:
                page_results = await _fallback_failed(page_blocks, page_results)
            failed = sum(
                1 for tb in page_results
                if tb.translated_text.startswith('[翻译失败:')
            )
            fallback_done = perf_counter()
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
            logger.info("page preparation doc=%s run=%s page=%s model=%s layout_llm=%s "
                        "timings=%s translation_and_validation=%.3f text_fallback=%.3f repair_and_finalize=%.3f",
                        doc_id, meta.translation_run_id, page_number, config.model,
                        self.settings.layout_llm_enabled, timings, validated - annotated,
                        fallback_done - validated, perf_counter() - fallback_done)
            emit("page_validation", page=page_number, results=page_results, failed=failed, total=total)
            return PreparedPage(page_blocks, page_results, aggregate, stats, timings, total, failed)

        return prepare_page
