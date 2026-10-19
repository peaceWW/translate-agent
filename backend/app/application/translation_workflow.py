from __future__ import annotations
from app.agents.layout_condenser import char_budget_from_decision
from app.application.page_preparation import PagePreparation
from app.application.page_publication import merge_page_report
from app.models.schemas import (
    LayoutBlock,
    LLMConfig,
    QASummary,
    TranslateRequest,
    TranslateResult,
    TranslatedBlock,
)
from app.services.blocking import run_blocking
from app.services.page_pipeline import ordered_pages
from app.services.pdf_composer import LAYOUT_VERSION
from app.services.translation_trace import emit
from pathlib import Path
from time import perf_counter
import asyncio
import json
import logging

logger = logging.getLogger(__name__)


class TranslationWorkflow:
    """Ordered translation control; lifecycle and I/O stay behind the agent facade."""
    def __init__(self, agent):
        self.agent = agent

    async def _translate_pages(self, doc_id: str, req: TranslateRequest, config: LLMConfig) -> TranslateResult:
        agent = self.agent
        meta = agent._docs[doc_id]
        result = agent.get_result(doc_id)
        assert result is not None
        result = result.model_copy(deep=True)
        agent.lifecycle.transition(meta, "parsing")
        meta.progress = 5
        meta.message = f"正在解析本次选中的 {len(meta.selected_pages)} 页版面..."
        await run_blocking(agent._save_index)
        pdf_path = await run_blocking(agent.source_pdf_path, doc_id)
        emit("parse_start", input=str(pdf_path), pages=meta.selected_pages)
        blocks = await run_blocking(agent.parser.parse, pdf_path, asset_dir=agent._doc_dir(doc_id) / "assets",
                                         pages=meta.selected_pages)
        emit("parse_finish", blocks=blocks)
        for block in blocks:
            block.meta["body_font"] = config.body_font
        from app.services.personal_terms import apply_terms
        apply_terms(blocks, set(meta.selected_pages or range(1,meta.page_count+1)), meta.protected_terms)
        old_layout = agent.get_layout(doc_id)
        blocks = [b for b in blocks if b.page not in meta.translated_pages or b.page in meta.selected_pages] + [
            b.model_copy(deep=True) for b in old_layout if b.page in meta.translated_pages and b.page not in meta.selected_pages]
        blocks.sort(key=lambda b: b.page)
        if not any(b.text.strip() for b in blocks):
            raise ValueError("未识别到可翻译文本，暂不支持扫描版 PDF")

        agent.lifecycle.transition(meta, "annotating")
        meta.progress = 8
        meta.message = "正在标注版面策略（角色 / strategy_id）…"
        await run_blocking(agent._save_index)
        run_dir = agent._doc_dir(doc_id) / "runs" / (meta.translation_run_id or "default")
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
                    extra = await run_blocking(agent.parser.parse, pdf_path,
                        asset_dir=agent._doc_dir(doc_id) / "assets", pages=missing)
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
        # Prefer vision whenever a VL model is configured / detected; else text pipeline.

        preparation = PagePreparation(settings=agent.settings, renderer=agent.renderer,
            translator=agent.translator, vision=agent.vision, layout_annotator=agent.layout_annotator,
            structured=agent.structured, page_repair=agent.page_repair)
        prepare_page = preparation.build(doc_id=doc_id, meta=meta.model_copy(deep=True),
            req=req.model_copy(deep=True), config=config.model_copy(deep=True), pdf_path=pdf_path, blocks=blocks,
            render_dir=render_dir, scale=scale, retry_cache=retry_cache, repair_context=repair_context)

        agent.lifecycle.transition(meta, "translating")
        selected_pages = tuple(meta.selected_pages or range(1, meta.page_count + 1))
        async def prepare_selected(index):
            return await prepare_page(selected_pages[index - 1])

        meta.current_page = selected_pages[0]
        meta.message = "正在识别并翻译页面…"
        await run_blocking(agent._save_index)
        # Per-page QA summaries: rechecking every accumulated block on each page
        # is O(pages × blocks); check once per changed page and fold instead.
        page_qa: dict[int, QASummary] = {}
        prior_blocks: dict[int, list[TranslatedBlock]] = {}
        for tb in result.blocks:
            prior_blocks.setdefault(tb.page, []).append(tb)
        for page, items in prior_blocks.items():
            page_qa[page] = agent.qa.check(items, target_lang=req.target_lang)
        async with ordered_pages(prepare_selected, len(selected_pages), agent.settings.page_concurrency, agent.settings.page_prefetch) as prepared:
            async for selected_index, values in prepared:
                page_number = selected_pages[selected_index - 1]
                page_blocks, page_results = values.blocks, values.translations
                counts, stats, timings = values.counters, values.annotations, values.timings
                total, failed = values.total, values.failed
                prepared_by_id = {b.source_id: b for b in page_blocks}
                blocks = [prepared_by_id.get(b.source_id, b) for b in blocks]
                if page_number not in meta.selected_pages:
                    emit("page_preserved", page=page_number, translated=page_number in meta.translated_pages)
                    if page_number not in meta.translated_pages:
                        await run_blocking(agent.composer.copy_page, pdf_path,
                                                agent.page_pdf_path(doc_id, page_number), page_number)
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
                agent.lifecycle.transition(meta, "composing")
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
                await run_blocking(agent._save_index)
                report = {}
                emit("compose_start", page=page_number, blocks=page_blocks, translations=page_results)
                try:
                    # Native PDF work must not block the event loop serving progress requests.
                    await run_blocking(agent.composer.compose_page, pdf_path,
                                            agent.page_pdf_path(doc_id, page_number), page_number,
                                            page_blocks, page_results, report=report)
                    # 排版穷尽的块先尝试无损精简译文再重排一次，而不是直接保留原文。
                    report, page_results, condensed_count = await agent._condense_and_refit(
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
                    await agent._save_result_async(result)
                    await run_blocking(agent._save_index)
                    await asyncio.sleep(0)
                    continue
                merge_page_report(aggregate=aggregate, page_report_keys=page_report_keys,
                    page_number=page_number, selected_index=selected_index, timings=timings,
                    compose_started=compose_started, report=report, result=result,
                    page_results=page_results, page_qa=page_qa, qa=agent.qa, target_lang=req.target_lang)
                meta.progress = 5 + 90 * selected_index / len(selected_pages)
                meta.message = f"已完成 {selected_index}/{len(selected_pages)} 个所选页，可查看已完成页面"
                result.status = "translating"
                result.progress = meta.progress
                result.message = meta.message
                await agent.pages.commit_page(result, meta, page_number=page_number,
                    next_page=selected_pages[selected_index] if selected_index < len(selected_pages) else None,
                    layout=[b for b in blocks if b.page <= page_number
                            or (b.page in meta.translated_pages and b.page not in selected_pages)])
                await asyncio.sleep(0)

        agent.lifecycle.transition(meta, "composing")
        meta.current_page = None
        meta.message = "所有页面已可阅读，正在合并全文 PDF..."
        await run_blocking(agent._save_index)
        emit("assemble_start", page_count=meta.page_count)
        await run_blocking(agent.composer.assemble_pages, pdf_path, agent.output_pdf_path(doc_id),
                                [agent.page_pdf_path(doc_id, p) if p in meta.translated_pages else None
                                 for p in range(1, meta.page_count + 1)])
        emit("assemble_finish", output=str(agent.output_pdf_path(doc_id)))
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
        result.output_pdf = str(agent.output_pdf_path(doc_id))
        if skipped_pages:
            result.message = f"翻译完成（{len(skipped_pages)} 页排版校验未通过，已保留原文或既有译文）"
        else:
            result.message = "翻译完成" if result.qa.overall_pass else "翻译完成（存在 QA 告警）"
        await agent.pages.finish(result, meta)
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
        agent = self.agent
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
        meta = agent._docs.get(doc_id)
        if meta is not None:
            meta.message = (f"第 {page_number}/{meta.page_count} 页：{len(payload)} 处译文超出版面，"
                            f"正在无损精简后重排…")
            await run_blocking(agent._save_index)
        logger.info('layout condense doc=%s page=%s blocks=%s', doc_id, page_number,
                    [b['source_id'] for b in payload])
        try:
            condensed = await agent.condenser.condense(payload, target_lang=target_lang, config=config)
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
        await run_blocking(agent.composer.compose_page, pdf_path,
                                agent.page_pdf_path(doc_id, page_number), page_number,
                                page_blocks, page_results, report=retry)
        return retry, page_results, len(condensed)
