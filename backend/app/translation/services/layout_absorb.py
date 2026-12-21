"""Apply layout absorb markers after per-block / vision translation.

Vision and classic block paths may translate continuation scraps independently.
Semantic units already know which fragments belong together; this module promotes
the best translation onto the primary and marks members as MERGED_INTO so the
composer redacts scraps without placing a second overlapping box.
"""
from __future__ import annotations

import re
import unicodedata

from app.translation.schemas import LayoutBlock, TranslatedBlock
from app.translation.services.semantic_builder import build_semantic_units

ABSORB_MARKER = "[MERGED_INTO:{primary}]"


def _usable_translation(tb: TranslatedBlock | None) -> str:
    if not tb or not tb.translate:
        return ""
    text = (tb.translated_text or "").strip()
    if not text or text.startswith("[翻译失败:") or text.startswith("[MERGED_INTO:"):
        return ""
    return text


def apply_semantic_absorbs(
    page_blocks: list[LayoutBlock],
    page_results: list[TranslatedBlock],
) -> list[TranslatedBlock]:
    """Mark semantic continuation scraps as absorbed; keep the best primary text."""
    units = build_semantic_units(page_blocks)
    by_id = {tb.source_id: tb for tb in page_results}
    for unit in units:
        if not unit.absorb_source_ids:
            continue
        member_ids = [unit.primary_source_id, *unit.absorb_source_ids]
        candidates: list[TranslatedBlock] = []
        for mid in member_ids:
            tb = by_id.get(mid)
            if _usable_translation(tb):
                candidates.append(tb)  # type: ignore[arg-type]
        required = [b for b in page_blocks if b.source_id in member_ids and b.translate]
        if not candidates or any(not _usable_translation(by_id.get(b.source_id)) for b in required):
            # No successful host means no source member may be erased.
            continue
        else:
            best = max(candidates, key=lambda t: len(_usable_translation(t)))
            def compact(text):
                return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
            longest = compact(best.translated_text)
            if all(compact(t.translated_text) in longest for t in candidates):
                merged_text = best.translated_text
            else:
                # Independently translated halves are complementary, not
                # alternatives. Preserve every part unless containment proves it redundant.
                ordered = sorted(candidates, key=lambda t: member_ids.index(t.source_id))
                merged_text = "\n".join(t.translated_text for t in ordered)
            scraps = [b for b in page_blocks if b.source_id in member_ids and not b.translate]
            if any(compact(b.text) not in compact(merged_text) for b in scraps if b.text.strip()):
                # An untranslated math scrap may only disappear when its content
                # is demonstrably present in the combined translation.
                continue
            primary_block = next(b for b in page_blocks if b.source_id == unit.primary_source_id)
            prev = by_id.get(unit.primary_source_id)
            by_id[unit.primary_source_id] = TranslatedBlock(
                source_id=unit.primary_source_id,
                page=primary_block.page,
                type=primary_block.type,
                source_text=unit.source_text or (prev.source_text if prev else primary_block.text),
                translated_text=merged_text,
                translate=True,
                protected_hits=list(dict.fromkeys(hit for t in candidates for hit in t.protected_hits)),
                qa={
                    **(best.qa or {}),
                    "semantic_unit": unit.unit_id,
                    "absorb": list(unit.absorb_source_ids),
                    "promoted_from": best.source_id,
                },
            )

        for aid in unit.absorb_source_ids:
            absorbed = next((b for b in page_blocks if b.source_id == aid), None)
            if not absorbed:
                continue
            by_id[aid] = TranslatedBlock(
                source_id=aid,
                page=absorbed.page,
                type=absorbed.type,
                source_text=absorbed.text,
                translated_text=ABSORB_MARKER.format(primary=unit.primary_source_id),
                translate=True,
                protected_hits=[],
                qa={"merged_into": unit.primary_source_id},
            )

    order = {b.source_id: i for i, b in enumerate(page_blocks)}
    # Keep any result ids not in page_blocks (should not happen) at the end.
    return sorted(by_id.values(), key=lambda t: order.get(t.source_id, 10_000))
