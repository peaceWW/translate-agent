"""Page report reduction and publication checkpoints, separate from model preparation."""
from app.translation.services.qa import QAService
from app.translation.application.contracts import RunToken
from app.system.blocking import drain_on_cancel, run_blocking
from app.translation.services.pdf_runtime import run_pdf


def merge_page_report(*, aggregate, page_report_keys, page_number, selected_index,
                      timings, compose_started, report, result, page_results,
                      page_qa, qa, target_lang):
    from time import perf_counter
    for key in page_report_keys:
        aggregate[key] = [entry for entry in aggregate[key] if entry.get('page') != page_number]
    timings['compose'] = round(perf_counter() - compose_started, 3)
    aggregate.setdefault('page_timings', []).append(dict(page=page_number, **timings))
    result.blocks = [b for b in result.blocks if b.page != page_number] + page_results
    result.blocks.sort(key=lambda b: b.page)
    page_qa[page_number] = qa.check(page_results, target_lang=target_lang)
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


class PagePublication:
    def __init__(self, agent):
        self.agent = agent

    async def commit_page(self, result, meta, *, page_number, next_page, layout):
        """Persist artifacts before publishing their page in the index.

        The final index checkpoint stays synchronous under the state lock. This
        short compatibility boundary prevents snapshots from other synchronous
        maintenance callers from overtaking the confirmed global index.
        """
        async def commit():
            agent = self.agent
            token = RunToken(meta.doc_id, meta.translation_run_id)
            agent.assert_current_run(token.doc_id, token.run_id)
            if result.doc_id != token.doc_id or result.translation_run_id != token.run_id:
                raise ValueError('拒绝发布旧运行的页面结果')
            valid = await run_pdf(agent.store.valid_published_pages,
                                       meta.model_copy(deep=True), [page_number])
            if page_number not in valid:
                raise ValueError('页面 PDF 未完成校验，拒绝发布')
            await agent.writer.submit(agent.store.save_layout, meta.doc_id, layout)
            snapshot = result.model_copy(deep=True)
            await agent.writer.submit(agent.store.save_result, snapshot)
            agent.assert_current_run(token.doc_id, token.run_id)
            with agent._state_lock:
                before = meta.model_copy(deep=True)
                meta.completed_pages = sorted(set(meta.completed_pages) | {page_number})
                meta.translated_pages = sorted(set(meta.translated_pages) | {page_number})
                meta.current_page = next_page
                agent.lifecycle.transition(meta, 'translating')
                try:
                    agent._save_index()
                except Exception:
                    for key, value in before:
                        setattr(meta, key, value)
                    raise
                agent._results[meta.doc_id] = snapshot
                agent._layouts[meta.doc_id] = [b.model_copy(deep=True) for b in layout]
        await drain_on_cancel(commit())

    async def finish(self, result, meta):
        async def commit():
            agent = self.agent
            agent.assert_current_run(meta.doc_id, result.translation_run_id)
            await agent._publish_completed(result, publish_cache=False)
            with agent._state_lock:
                before = meta.model_copy(deep=True)
                agent.lifecycle.transition(meta, 'completed')
                meta.output_ready = True
                meta.progress = 100
                meta.message = result.message
                try:
                    agent._save_index()
                except Exception:
                    for key, value in before:
                        setattr(meta, key, value)
                    raise
                agent._results[meta.doc_id] = result.model_copy(deep=True)
        await drain_on_cancel(commit())
