"""Language coverage and icon identity checks, independent of model transport."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from app.translation.schemas import LayoutBlock, TranslatedBlock
from app.translation.services.protection import UNIT, RASTER_QUANTITY
from app.translation.services.document_structure import is_shell_block, restore_toc_numbers, is_script_symbol

ICON = re.compile(r'\[\[ICON:([^\]]+)\]\]')
HAN = re.compile(r'[\u3400-\u9fff]')


def normalized(text: str) -> str:
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '')).casefold()


def is_literal(text: str) -> bool:
    """Only explicit non-prose forms are exempt; ordinary short headings are not."""
    value = text.strip()
    if not value:
        return True
    if is_shell_block(value) or is_script_symbol(value):
        return True
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    def literal(line):
        return bool(
            re.fullmatch(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]+', line)
            or re.match(r'^(?:[%$]\s|CIW\s*>>|(?:\./|\.\./|\.[\w-]+/|[A-Za-z]:[\\/]))', line)
            or re.fullmatch(r'(?:[\w.-]+/)+[\w.<>:-]+', line)
            or re.fullmatch(r'[A-Z]{1,4}|(?=[A-Z\d_+./-]*[\d_+./-])[A-Z\d_+./-]{1,16}|(?:Page\s+)?\d+', line)
            or re.fullmatch(r'Library:\s*\S+,\s*Cell:\s*\S+,\s*View:\s*\S+', line, re.I)
            or line in {'Virtuoso', 'Cadence', 'QoR', 'dBm', 'GHz', 'MHz'}
        )
    return bool(lines) and all(literal(line) for line in lines)


_NEGATIVE_QUANTITY = re.compile(r'[−-]\s*(\d+(?:\.\d+)?(?:[eE][+−-]?\d+)?)\s*(' + UNIT + r')(?![A-Za-z0-9])')


def translation_issue(source: str, target: str, target_lang: str = 'zh') -> str | None:
    if not target.strip():
        return '译文为空'
    expected, actual = Counter(ICON.findall(source)), Counter(ICON.findall(target))
    if any(not key.isdigit() for key in actual) or expected != actual:
        return '图标占位符缺失、重复或编号无效'
    if expected and Counter(RASTER_QUANTITY.findall(source)) - Counter(RASTER_QUANTITY.findall(target)):
        return '图片单位与数值未保持对应'
    if '−' in source and Counter(_NEGATIVE_QUANTITY.findall(source)) - Counter(_NEGATIVE_QUANTITY.findall(target)):
        return '负数物理量的符号、数值或单位缺失'
    if is_literal(source):
        if is_shell_block(source):
            return None if source.strip() == target.strip() else '操作命令被改写'
        return None if normalized(source) == normalized(target) else '代码、命令或专名被改写'
    try:
        restore_toc_numbers(source, target)
    except ValueError as exc:
        return str(exc)
    # Coverage anchors must survive even when a model returns fluent Chinese.
    # Percentages are language independent; normalize width and whitespace.
    percent = re.compile(r'(?<![\d.])[+−-]?\d+(?:\.\d+)?\s*%')
    percentages = lambda text: Counter(re.sub(r'\s+', '', m.group()) for m in percent.finditer(unicodedata.normalize('NFKC', text)))
    missing = percentages(source) - percentages(target)
    if missing:
        return '疑似漏译：缺少关键百分比 ' + ', '.join(missing)
    language = target_lang.strip().lower()
    if language in {'zh', 'zh-cn', 'zh-tw', 'chinese', '中文', '简体中文', '繁体中文'}:
        if re.search(r'[A-Za-z]{2,}', source) and not HAN.search(source) and not HAN.search(target):
            return '疑似漏译：应译自然语言未包含中文'
    elif language in {'en', 'english', '英语', '英文'} and HAN.search(source):
        if not re.search(r'[A-Za-z]{2,}', target):
            return '疑似漏译：应译自然语言未包含英文'
    return None


def validate_result(block: LayoutBlock, result: TranslatedBlock, target_lang: str) -> TranslatedBlock:
    result = result.model_copy(deep=True)
    result.source_text = block.text
    result.translate = block.translate
    result.qa['target_lang'] = target_lang
    if is_shell_block(block.text):
        result.translated_text = block.text
        result.qa.update(translation_status='protected', translation_reason=None, literal_restored=True)
        return result
    if not result.translated_text.startswith(('[翻译失败:', '[MERGED_INTO:')):
        try:
            result.translated_text = restore_toc_numbers(block.text, result.translated_text)
        except ValueError:
            pass  # The normal validation below reports the exact structural failure.
    if result.translated_text.startswith('[MERGED_INTO:'):
        status, issue = 'merged', None
        result.translate = True
    elif not block.translate:
        status, issue = 'protected', None
    elif result.translated_text.startswith('[翻译失败:'):
        status = result.qa.get('translation_status', 'failed')
        if status not in {'failed', 'unchanged_suspected'}:
            status = 'failed'
        issue = result.qa.get('translation_reason', result.translated_text)
    else:
        from app.translation.services.personal_terms import term_issue
        issue = (term_issue(result.source_text, result.translated_text, block.meta.get('personal_terms', []))
                 or translation_issue(result.source_text, result.translated_text, target_lang))
        status = ('unchanged_suspected' if issue and '疑似漏译' in issue else
                  'failed' if issue else 'protected' if is_literal(result.source_text) else 'translated')
        if issue:
            result.qa['rejected_translation'] = result.translated_text
            result.translated_text = f'[翻译失败: {issue}]'
    result.qa.update(translation_status=status, translation_reason=issue)
    return result


def validate_page(blocks: list[LayoutBlock], results: list[TranslatedBlock], target_lang: str):
    by_id = {r.source_id: r for r in results}
    # A structured host represents the complete sentence, including its members.
    # Reconstruct that source from layout rather than trusting response metadata.
    from app.translation.services.semantic_builder import build_semantic_units
    units = {}
    if any(r.qa.get('absorb') for r in results):
        for page in sorted({b.page for b in blocks}):
            units.update({u.primary_source_id: u for u in build_semantic_units([b for b in blocks if b.page == page])})
    checked = []
    for block in blocks:
        result = by_id.get(block.source_id)
        if result is None:
            result = TranslatedBlock(source_id=block.source_id, page=block.page, type=block.type,
                source_text=block.text, translate=block.translate,
                translated_text='[翻译失败: 缺少区块结果]' if block.translate else block.text)
        unit = units.get(block.source_id)
        measured = block
        if unit and result.qa.get('absorb') and set(result.qa['absorb']) == set(unit.absorb_source_ids):
            measured = block.model_copy(update={'text': unit.source_text})
        checked.append(validate_result(measured, result, target_lang))
    return checked
