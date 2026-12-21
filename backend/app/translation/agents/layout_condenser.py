from __future__ import annotations

import json
import re
import unicodedata

from app.translation.services.translation_prompt import translation_system
from app.translation.services.translation_trace import traced
from app.system.model.schema import LLMConfig
from app.system.model.client import LLMService
from app.translation.services.translation_validation import translation_issue
from app.translation.services.protection import (
    compare_protected_tokens,
    compare_scientific_symbols,
    merge_adjacent_script_tags,
    missing_figure_table_refs,
)

CONDENSE_SYSTEM = """你是论文译文的版面精简助手。给定原文、现有译文和字符预算，在预算内改写现有译文使其更紧凑。
硬性要求（任何一条无法满足就对该块返回 give_up=true，绝不勉强压缩）：
1. 信息零丢失：原文中的每个数字、单位、百分比、变量与公式符号、缩写、专名、图表与文献引用（如 Fig. 2、式(6)、[7]）都必须原样保留；
2. 只允许压缩表达：删除冗余修饰（如“进行了”“方面的”“的过程”）、合并重复表述、使用更短的同义说法；
3. 不得删除限定条件、否定词或对比关系，不得改写命令、代码和路径；
4. 与现有译文保持相同的目标语言和术语译法，不添加解释或注释。
字符预算按“一个汉字/全角符号计 1，一个英文字母/数字计 0.5”折算。
只输出 JSON 数组，不要 Markdown 围栏，不要解释。每项格式：{"source_id":"...","translated_text":"...","give_up":false}"""

CONDENSE_USER = """目标语言：{target_lang}

请精简下列排版放不下的译文（必须使用相同 source_id，预算内确实无法无损压缩就返回 give_up=true）：
{blocks}
"""


def compact_units(text: str) -> float:
    """Approximate rendered width in font-size units: CJK glyph ≈ 1, Latin ≈ 0.5."""
    return sum(
        1.0 if unicodedata.east_asian_width(ch) in 'WF' else 0.5
        for ch in (text or '') if not ch.isspace()
    )


def char_budget_from_decision(decision: dict) -> int:
    """Capacity (in compact units) of the block's final rect at its most compressed size."""
    if not isinstance(decision, dict):
        return 0
    try:
        rect = decision.get('bbox') or []
        size = float(decision.get('min_font_size_tried') or 0)
        if len(rect) < 4 or size <= 0:
            return 0
        lines = max(1.0, (float(rect[3]) - float(rect[1])) / (size * 1.08))
        per_line = max(1.0, (float(rect[2]) - float(rect[0])) / size)
        return max(2, int(lines * per_line * 0.9))
    except (TypeError, ValueError):
        return 0


def _parse_condense_json(raw: str) -> list[dict]:
    text = raw.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
    start, end = text.find('['), text.rfind(']')
    if start >= 0 and end > start:
        text = text[start: end + 1]
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError('版面精简返回值不是 JSON 数组')
    return [item for item in data if isinstance(item, dict)]


class LayoutCondenser:
    """Re-word translations that exhausted every layout compression level.

    Layout owns geometry; this agent owns wording. Information preservation is
    enforced programmatically (numbers, units, symbols, citations, icons) — any
    drift rejects the condensed text so the block keeps its original retention.
    """

    def __init__(self, llm: LLMService | None = None) -> None:
        from app.system.model.provider import create_model_service
        self.llm = llm or create_model_service()

    @traced("layout_condense")
    async def condense(
        self,
        blocks: list[dict],
        *,
        target_lang: str,
        config: LLMConfig | None = None,
    ) -> dict[str, str]:
        """blocks: [{'source_id','type','source_text','translation','budget'}] → accepted {id: text}."""
        if not blocks:
            return {}
        payload = [
            {
                'source_id': b['source_id'],
                'type': b.get('type'),
                'source_text': b['source_text'],
                'current_translation': b['translation'],
                'current_units': round(compact_units(b['translation']), 1),
                'char_budget': b['budget'],
            }
            for b in blocks
        ]
        prompt = CONDENSE_USER.format(
            target_lang=target_lang,
            blocks=json.dumps(payload, ensure_ascii=False, indent=2),
        )
        cfg = config or self.llm.load_config()
        try:
            raw = await self.llm.chat(prompt, config=cfg,
                                      system_prompt=translation_system(CONDENSE_SYSTEM, cfg.system_prompt))
            items = _parse_condense_json(raw)
        except Exception:
            return {}

        by_id = {b['source_id']: b for b in blocks}
        accepted: dict[str, str] = {}
        for item in items:
            sid = str(item.get('source_id', '')).strip()
            text = str(item.get('translated_text', '') or '').strip()
            if not sid or sid not in by_id or item.get('give_up') or not text:
                continue
            if text.startswith(('[翻译失败:', '[MERGED_INTO:')):
                continue
            entry = by_id[sid]
            source = merge_adjacent_script_tags(entry['source_text'])
            candidate = re.sub(r'\[\[KEEP_[^\]]+\]\]', '', text)
            tokens_ok, _missing = compare_protected_tokens(source, candidate)
            symbols_ok, _added, _removed = compare_scientific_symbols(source, candidate)
            if (not tokens_ok or not symbols_ok
                    or missing_figure_table_refs(source, candidate)
                    or translation_issue(source, candidate, target_lang)):
                continue
            units = compact_units(candidate)
            # Must actually save space and plausibly fit the measured budget.
            if units >= compact_units(entry['translation']) or units > entry['budget'] * 1.08:
                continue
            accepted[sid] = candidate
        return accepted
