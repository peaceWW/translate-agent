"""Page-level LLM layout annotation: assign layout_role + strategy_id before translate."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

from app.translation.services.translation_trace import traced
from app.system.model.schema import LLMConfig
from app.translation.schemas import BlockType, LayoutBlock
from app.translation.services.layout_strategy import (
    STRATEGY_IDS,
    annotate_block_heuristic,
    apply_annotation,
    bind_style_library,
    enforce_chrome_strategy,
    merge_chrome_runs,
    merge_soft_wrapped_paragraphs,
    merge_terms_column_pairs,
    is_terms_heading,
    normalize_layout_role,
    normalize_strategy_id,
    promote_terms_section,
    tag_page_chrome,
    unify_paragraph_font_sizes,
)
from app.system.model.client import LLMService

logger = logging.getLogger(__name__)

_SKIP_TYPES = {
    BlockType.FORMULA,
    BlockType.FIGURE,
    BlockType.TABLE,
    BlockType.HEADER,
    BlockType.FOOTER,
    BlockType.PAGE_NUMBER,
}

ANNOTATOR_SYSTEM = """你是 PDF 学术/技术文档的版面策略标注器。
结合页图与每个文本区块的原文、bbox、原始字号、粗体和对齐，为其选择唯一的 layout_role 与 strategy_id。
同一视觉层级的标题应保持一致；Terms/Glossary 本身是章节标题，不是术语条目或短标签。
字体数值与坐标以 PDF 测量数据为准，不要从截图猜测或输出替代数值。
只输出 JSON，不要 Markdown 围栏，不要解释。
格式：
{"annotations":[{"source_id":"...","layout_role":"...","strategy_id":"...","confidence":0.0}]}

允许的 layout_role：
toc, terms, cover_fields, title, section, short_label, paragraph, caption, other

允许的 strategy_id（必须从下列白名单选择）：
- toc_table：目录（标题 + 点线 + 页码）
- terms_rows：术语/缩写表（如 AB / Annotation Browser 交替或「AB 释义 RMB 释义」）
- keep_breaks：封面字段栈、多行短标签，必须保留换行
- short_nowrap：单行短标签（日期、版本号等），禁止中部分词
- heading：章节/小节标题
- body_flow：普通正文段落

硬性要求：
1. 必须为输入中每个 source_id 产出一条；不要合并、不要新增 id。
2. 目录样文本用 toc + toc_table；术语缩写表用 terms + terms_rows。
   典型形态：「AB Annotation Browser」、两行「RCM / Routing Constraint Manager」、
   或左列缩写右列释义的拆分块——一律 terms_rows，禁止标成 keep_breaks。
   页眉、页脚、页码不是术语。即使以缩写开头（如 Virtuoso APR- ... : RAK），
   也用 title/heading 整句翻译，禁止拆成缩写键 + 释义。
3. 普通两段正文用 paragraph + body_flow，不要标成 terms。
4. confidence 为 0~1；不确定时仍选最可能项并给较低 confidence。
"""

ANNOTATOR_USER = """页码：{page}
待标注区块：
{blocks_json}
"""

# Same contract without the page image: measurement payload only. Sending the
# 360KB page PNG roughly tripled annotate latency for little classification
# gain on blocks that survived the only_uncertain filter.
ANNOTATOR_SYSTEM_TEXT_ONLY = ANNOTATOR_SYSTEM.replace(
    "结合页图与每个文本区块的原文、bbox、原始字号、粗体和对齐，为其选择唯一的 layout_role 与 strategy_id。",
    "根据每个文本区块的原文、bbox、原始字号、粗体和对齐的测量数据，为其选择唯一的 layout_role 与 strategy_id。",
).replace(
    "字体数值与坐标以 PDF 测量数据为准，不要从截图猜测或输出替代数值。",
    "字体数值与坐标以输入的 PDF 测量数据为准。",
)


def _parse_annotations(raw: str) -> dict[str, dict]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start: end + 1]
    data = json.loads(text)
    items = data.get("annotations", data if isinstance(data, list) else [])
    mapping: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("source_id") or "").strip()
        if not sid:
            continue
        mapping[sid] = item
    return mapping


def _block_payload(block: LayoutBlock) -> dict:
    return {
        "source_id": block.source_id,
        "type": block.type.value if hasattr(block.type, "value") else str(block.type),
        "bbox": [
            round(block.bbox.x0, 1),
            round(block.bbox.y0, 1),
            round(block.bbox.x1, 1),
            round(block.bbox.y1, 1),
        ],
        "text_hint": (block.text or "")[:600],
        "font_size": block.meta.get("source_font_size", block.meta.get("font_size_hint")),
        "bold": bool(block.meta.get("bold")),
        "align": block.meta.get("align"),
        "page_size": [block.meta.get("page_width"), block.meta.get("page_height")],
        "line_count": len([ln for ln in (block.text or "").splitlines() if ln.strip()]),
    }


class LayoutAnnotator:
    """Annotate translateable blocks with layout_role + strategy_id."""

    def __init__(self, llm: LLMService | None = None) -> None:
        from app.system.model.provider import create_model_service
        self.llm = llm or create_model_service()

    def annotate_page_heuristic(self, page_blocks: list[LayoutBlock]) -> int:
        for block in page_blocks:
            block.meta.setdefault("source_font_size", block.meta.get("font_size_hint") or 10)
        tag_page_chrome(page_blocks)
        merge_chrome_runs(page_blocks)
        n = 0
        for block in page_blocks:
            if block.source_id and block.translate and (block.text or "").strip():
                if block.type in _SKIP_TYPES and not block.meta.get("chrome"):
                    continue
                if block.meta.get("chrome"):
                    enforce_chrome_strategy(block)
                    n += 1
                    continue
                annotate_block_heuristic(block)
                n += 1
        # Second pass: Cadence-style Terms heading → glossary keys / defs.
        n += promote_terms_section(page_blocks)
        # Third pass: merge left-key + right-def into one terms_rows row (figure-2).
        n += merge_terms_column_pairs(page_blocks)
        n += merge_soft_wrapped_paragraphs(page_blocks)
        unify_paragraph_font_sizes(page_blocks)
        for block in page_blocks:
            enforce_chrome_strategy(block)
        bind_style_library(page_blocks)
        return n

    @traced("layout_annotation")
    async def annotate_page(
        self,
        page_blocks: list[LayoutBlock],
        *,
        config: LLMConfig | None = None,
        use_llm: bool = True,
        image_path: Path | None = None,
        only_uncertain: bool = False,
    ) -> dict:
        """Annotate one page. Returns stats dict."""
        # Measure and bind styles before the model sees the page, so a header
        # that the parser marked non-translatable still enters the catalog.
        self.annotate_page_heuristic(page_blocks)
        candidates = [
            b for b in page_blocks
            if b.translate and (b.text or "").strip()
            and (b.type not in _SKIP_TYPES or b.meta.get("chrome"))
            and not b.meta.get("merge_into")
        ]
        stats = {"candidates": len(candidates), "llm": 0, "heuristic": 0, "failed": 0}
        if not candidates:
            return stats

        if not use_llm:
            stats["heuristic"] = len(candidates)
            return stats

        page = candidates[0].page
        # Recompute candidates after terms merge (absorbed defs drop out).
        candidates = [
            b for b in page_blocks
            if b.translate and (b.text or "").strip()
            and (b.type not in _SKIP_TYPES or b.meta.get("chrome"))
            and not b.meta.get("merge_into")
        ]
        if only_uncertain:
            uncertain = [b for b in candidates if not self._measured_style_is_clear(b)]
            stats['heuristic'] = len(candidates) - len(uncertain)
            candidates = uncertain
            if not candidates:
                return stats
        payload = [_block_payload(b) for b in candidates]
        prompt = ANNOTATOR_USER.format(
            page=page,
            blocks_json=json.dumps(payload, ensure_ascii=False, indent=2),
        )
        base = config or self.llm.load_config()
        cfg = base.model_copy(update={"max_tokens": max(base.max_tokens, 4096)})
        try:
            if image_path is not None and base.has_vision_model():
                cfg = base.effective_vision_config()
                cfg = cfg.model_copy(update={"max_tokens": max(cfg.max_tokens, 4096)})
                raw = await self.llm.chat_with_images(
                    prompt, [image_path], system_prompt=ANNOTATOR_SYSTEM, config=cfg,
                )
            else:
                raw = await self.llm.chat(
                    prompt, system_prompt=ANNOTATOR_SYSTEM_TEXT_ONLY, temperature=0, config=cfg,
                )
            mapping = _parse_annotations(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("layout annotate page=%s failed: %s", page, exc)
            stats["failed"] = 1
            stats["heuristic"] += len(candidates)
            # Keep heuristic terms merge even when LLM fails.
            promote_terms_section(page_blocks)
            merge_terms_column_pairs(page_blocks)
            bind_style_library(page_blocks)
            return stats

        for block in candidates:
            item = mapping.get(block.source_id)
            if not item:
                stats["heuristic"] += 1
                continue
            # Never let LLM demote an already-merged glossary row.
            if (
                block.meta.get("strategy_id") == "terms_rows"
                and block.meta.get("layout_source") == "heuristic"
                and block.meta.get("terms_merged_from")
            ):
                stats["heuristic"] += 1
                continue
            role = normalize_layout_role(item.get("layout_role"))
            sid = normalize_strategy_id(item.get("strategy_id"))
            if sid and sid not in STRATEGY_IDS:
                sid = None
            try:
                conf = float(item.get("confidence", 0.75))
            except (TypeError, ValueError):
                conf = 0.75
            if conf < 0.45 or (not role and not sid):
                stats["heuristic"] += 1
                continue
            if is_terms_heading(block.text or ""):
                role, sid = "section", "heading"
            apply_annotation(
                block,
                layout_role=role,
                strategy_id=sid,
                confidence=conf,
                layout_source="llm",
            )
            stats["llm"] += 1
        # Tag headers before glossary repair so a running title is never a term.
        tag_page_chrome(page_blocks)
        merge_chrome_runs(page_blocks)
        promote_terms_section(page_blocks)
        merge_terms_column_pairs(page_blocks)
        merge_soft_wrapped_paragraphs(page_blocks)
        for block in page_blocks:
            enforce_chrome_strategy(block)
        unify_paragraph_font_sizes(page_blocks)
        bind_style_library(page_blocks)
        return stats

    @staticmethod
    def _measured_style_is_clear(block: LayoutBlock) -> bool:
        """Skip model classification only for measured chrome or ordinary prose."""
        if block.meta.get('chrome') in {'header', 'footer'}:
            return bool(block.meta.get('source_font_size'))
        return (
            block.type == BlockType.PARAGRAPH
            and block.meta.get('layout_role') == 'paragraph'
            and block.meta.get('strategy_id') == 'body_flow'
            and len(block.meta.get('line_rects') or []) >= 3
            and bool(block.meta.get('source_font_size'))
            and not block.meta.get('inline_math')
            and not block.meta.get('inline_icons')
            and not block.meta.get('inline_styles')
            and not block.meta.get('bold')
            and block.meta.get('align', 'left') in {'left', 'justify'}
            and not any(token in block.text for token in ('[ICON', '[MATH', 'Action ', '•', '\t'))
        )

    async def annotate_document(
        self,
        blocks: list[LayoutBlock],
        *,
        config: LLMConfig | None = None,
        use_llm: bool = True,
        page_images: dict[int, Path] | None = None,
    ) -> dict:
        pages = sorted({b.page for b in blocks})
        aggregate = {"pages": 0, "candidates": 0, "llm": 0, "heuristic": 0, "failed": 0}
        for page in pages:
            page_blocks = [b for b in blocks if b.page == page]
            stats = await self.annotate_page(page_blocks, config=config, use_llm=use_llm,
                                             image_path=(page_images or {}).get(page))
            aggregate["pages"] += 1
            for key in ("candidates", "llm", "heuristic", "failed"):
                aggregate[key] += stats.get(key, 0)
        return aggregate
