"""Rebind cached translations to freshly measured geometry without LLM calls."""
from __future__ import annotations

import re

from app.translation.schemas import LayoutBlock, TranslatedBlock


def rebind_cached_translations(
    fresh: list[LayoutBlock], old: list[LayoutBlock], translated: list[TranslatedBlock],
) -> list[TranslatedBlock]:
    by_id = {t.source_id: t for t in translated}
    used = set()
    result = []
    id_map = {}

    def normalized(text):
        return re.sub(r"\s+", " ", text or "").strip()

    for block in fresh:
        source = normalized(block.text)
        matches = []
        for prev in old:
            if prev.source_id in used or prev.page != block.page:
                continue
            if abs(prev.bbox.x0 - block.bbox.x0) > 3 or abs(prev.bbox.y0 - block.bbox.y0) > 3:
                continue
            previous = normalized(prev.text)
            exact = previous == source
            footer_split = block.meta.get("chrome") == "footer" and re.fullmatch(
                re.escape(source) + r"\s+(?:Page\s+)?\d+", previous, re.I,
            )
            if exact or footer_split:
                matches.append((not exact, prev))
        if not matches:
            # Unmatched content remains original and the composer reports it.
            continue
        prev = min(matches, key=lambda item: item[0])[1]
        used.add(prev.source_id)
        id_map[prev.source_id] = block.source_id
        cached = by_id.get(prev.source_id)
        if not cached:
            continue
        value = cached.translated_text
        if normalized(prev.text) != source and block.meta.get("chrome") == "footer":
            suffix = normalized(prev.text)[len(source):].strip()
            value = re.sub(r"\s*" + re.escape(suffix) + r"\s*$", "", value, flags=re.I)
        result.append(cached.model_copy(update={
            "source_id": block.source_id, "page": block.page, "type": block.type,
            "source_text": block.text, "translated_text": value,
            "translate": block.translate,
        }))
    for item in result:
        if item.qa.get('absorb'):
            item.qa = {**item.qa, 'absorb': [id_map.get(sid, sid) for sid in item.qa['absorb']]}
        marker = re.fullmatch(r"\[MERGED_INTO:([^\]]+)\]", item.translated_text)
        if marker:
            target = id_map.get(marker.group(1))
            if target:
                item.translated_text = f'[MERGED_INTO:{target}]'
                item.qa = {**item.qa, 'merged_into': target}
            else:
                item.translated_text = '[翻译失败: 无法匹配缓存合并目标，保留原文]'
    return result
