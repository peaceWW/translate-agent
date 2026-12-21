from __future__ import annotations

import re
from typing import Iterable

from app.translation.schemas import QASummary, TranslatedBlock
from app.translation.services.translation_validation import translation_issue
from app.translation.services.protection import (
    compare_protected_tokens,
    compare_scientific_symbols,
    extract_protected_tokens,
    format_symbol_diff,
    merge_adjacent_script_tags,
    missing_figure_table_refs,
)


class QAService:
    """Three-layer fidelity checks: programmatic → cross-reference → (optional) semantic flags.

    Scientific-symbol counts are soft under vision translation: flattened PDF source text
    often disagrees with visually-correct translations (subscripts, √, etc.). Hard failures
    remain for missing paragraphs, Fig/Table refs, and critical quantities/citations.
    """

    def check(self, blocks: list[TranslatedBlock], target_lang: str = "zh") -> QASummary:
        details: list[str] = []
        numeric_ok = True
        unit_ok = True
        formula_ok = True
        citation_ok = True
        missing_paragraphs = 0

        for b in blocks:
            if not b.translate:
                if b.type.value == "formula" and b.source_text.strip() != b.translated_text.strip():
                    formula_ok = False
                    details.append(f"公式被改写: {b.source_id}")
                continue

            if not b.translated_text.strip() or b.translated_text.startswith("[翻译失败:"):
                missing_paragraphs += 1
                details.append(f"漏译段落: {b.source_id}")
                continue
            if b.translated_text.startswith("[MERGED_INTO:"):
                continue

            coverage_issue = translation_issue(b.source_text, b.translated_text, b.qa.get('target_lang', target_lang))
            if coverage_issue:
                missing_paragraphs += 1
                details.append(f'{coverage_issue}: {b.source_id}')
            source = merge_adjacent_script_tags(b.source_text)
            target = merge_adjacent_script_tags(b.translated_text)
            ok, missing = compare_protected_tokens(source, target)
            sym_ok, added, removed = compare_scientific_symbols(source, target)
            vision_ok = b.qa.get("vision") is True
            if not sym_ok:
                # Vision path: treat symbol count drift as soft warning (source is flattened).
                # Text path: still hard-fail so KEEP/mask regressions stay visible.
                msg = f'科学符号增删或改写 [{b.source_id}]: {format_symbol_diff(added, removed)}'
                if vision_ok:
                    details.append(f"软告警: {msg}")
                else:
                    formula_ok = False
                    details.append(msg)
            if not ok:
                for token in missing:
                    if re.search(r"\[\d+|Fig\.|Table|Eq\.", token, re.I):
                        citation_ok = False
                        details.append(f"引用/编号丢失 [{b.source_id}]: {token}")
                    elif re.search(r"(dB|mW|nm|Gb/s|%|mm)", token, re.I):
                        unit_ok = False
                        details.append(f"单位/数值丢失 [{b.source_id}]: {token}")
                    else:
                        numeric_ok = False
                        details.append(f"数值丢失 [{b.source_id}]: {token}")

            # Cross-reference consistency: Fig/Table refs must survive (allow 图 N(a))
            missing_refs = missing_figure_table_refs(b.source_text, b.translated_text)
            if missing_refs:
                citation_ok = False
                for ref in sorted(missing_refs):
                    details.append(f"图表引用丢失 [{b.source_id}]: {ref}")

        overall = all(
            [
                numeric_ok,
                unit_ok,
                formula_ok,
                citation_ok,
                missing_paragraphs == 0,
            ]
        )

        return QASummary(
            numeric_fidelity=numeric_ok,
            unit_fidelity=unit_ok,
            formula_fidelity=formula_ok,
            citation_fidelity=citation_ok,
            missing_paragraphs=missing_paragraphs,
            overall_pass=overall,
            details=details[:50],
        )

    @staticmethod
    def merge(summaries: Iterable[QASummary]) -> QASummary:
        """Fold per-page summaries so long runs avoid rechecking every block each page."""
        details: list[str] = []
        numeric_ok = unit_ok = formula_ok = citation_ok = True
        missing_paragraphs = 0
        for summary in summaries:
            numeric_ok = numeric_ok and summary.numeric_fidelity
            unit_ok = unit_ok and summary.unit_fidelity
            formula_ok = formula_ok and summary.formula_fidelity
            citation_ok = citation_ok and summary.citation_fidelity
            missing_paragraphs += summary.missing_paragraphs
            details.extend(summary.details)
        return QASummary(
            numeric_fidelity=numeric_ok,
            unit_fidelity=unit_ok,
            formula_fidelity=formula_ok,
            citation_fidelity=citation_ok,
            missing_paragraphs=missing_paragraphs,
            overall_pass=all([numeric_ok, unit_ok, formula_ok, citation_ok, missing_paragraphs == 0]),
            details=details[:50],
        )

    def protected_preview(self, text: str) -> list[str]:
        return extract_protected_tokens(text)
