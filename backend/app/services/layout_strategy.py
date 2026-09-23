"""Whitelist layout strategies: LLM picks an id; composer only executes it."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from html import escape
import re
from app.services.document_structure import field_rows, is_script_symbol

from app.models.schemas import BBox, BlockType, LayoutBlock
from app.services.math_layout import (
    is_short_label,
    is_toc_text,
    keeps_line_breaks,
)


class StrategyId(str, Enum):
    TOC_TABLE = "toc_table"
    TERMS_ROWS = "terms_rows"
    KEEP_BREAKS = "keep_breaks"
    SHORT_NOWRAP = "short_nowrap"
    HEADING = "heading"
    BODY_FLOW = "body_flow"


class LayoutRole(str, Enum):
    TOC = "toc"
    TERMS = "terms"
    COVER_FIELDS = "cover_fields"
    TITLE = "title"
    SECTION = "section"
    SHORT_LABEL = "short_label"
    PARAGRAPH = "paragraph"
    CAPTION = "caption"
    OTHER = "other"


STRATEGY_IDS = {s.value for s in StrategyId}
LAYOUT_ROLES = {r.value for r in LayoutRole}

# Default strategy for each role (LLM may override within whitelist).
ROLE_DEFAULT_STRATEGY: dict[str, str] = {
    LayoutRole.TOC.value: StrategyId.TOC_TABLE.value,
    LayoutRole.TERMS.value: StrategyId.TERMS_ROWS.value,
    LayoutRole.COVER_FIELDS.value: StrategyId.KEEP_BREAKS.value,
    LayoutRole.TITLE.value: StrategyId.HEADING.value,
    LayoutRole.SECTION.value: StrategyId.HEADING.value,
    LayoutRole.SHORT_LABEL.value: StrategyId.SHORT_NOWRAP.value,
    LayoutRole.PARAGRAPH.value: StrategyId.BODY_FLOW.value,
    LayoutRole.CAPTION.value: StrategyId.BODY_FLOW.value,
    LayoutRole.OTHER.value: StrategyId.BODY_FLOW.value,
}

_STRATEGY_LABELS = {
    StrategyId.TOC_TABLE.value: "TOC三列表格(标题|点线|页码)+满宽固定表",
    StrategyId.TERMS_ROWS.value: "术语表逐条换行(缩写|释义)",
    StrategyId.KEEP_BREAKS.value: "语义换行保留<br/>+逐行nowrap",
    StrategyId.SHORT_NOWRAP.value: "短标签nowrap+横向加宽",
    StrategyId.HEADING.value: "标题/小节左对齐流式回填",
    StrategyId.BODY_FLOW.value: "正文压缩适配(字号/行距)",
}

_ABBREV_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9/+_-]{0,11}$")
_LEADING_ABBREV_DEF = re.compile(
    r"^([A-Z][A-Za-z0-9/+_-]{0,11})\s+(\S.*)$"
)
_FLAT_ABBREV_SPLIT = re.compile(
    r"(?<![A-Za-z0-9])([A-Z][A-Za-z0-9/+_-]{1,11})(?=\s*[\u4e00-\u9fff(A-Za-z])"
)
_TERMS_HEADING = re.compile(
    r"^(?:Terms|Terminology|Glossary|缩略语|术语表?|名词解释)$",
    re.I,
)
_CONFIDENCE_FLOOR = 0.45


@dataclass(frozen=True)
class ComposePlan:
    strategy_id: str
    element: str
    strategy_label: str
    toc: bool = False
    terms: bool = False
    keep_breaks: bool = False
    short_label: bool = False
    prefer_left: bool = False
    widen: bool = False


def normalize_strategy_id(raw: str | None) -> str | None:
    if not raw:
        return None
    key = str(raw).strip().lower().replace("-", "_")
    return key if key in STRATEGY_IDS else None


def normalize_layout_role(raw: str | None) -> str | None:
    if not raw:
        return None
    key = str(raw).strip().lower().replace("-", "_")
    aliases = {"heading": LayoutRole.TITLE.value, "body": LayoutRole.PARAGRAPH.value}
    key = aliases.get(key, key)
    return key if key in LAYOUT_ROLES else None


def strategy_label(strategy_id: str) -> str:
    return _STRATEGY_LABELS.get(strategy_id, strategy_id)


def plan_from_strategy_id(strategy_id: str) -> ComposePlan:
    sid = normalize_strategy_id(strategy_id) or StrategyId.BODY_FLOW.value
    label = strategy_label(sid)
    if sid == StrategyId.TOC_TABLE.value:
        return ComposePlan(
            strategy_id=sid, element="toc", strategy_label=label,
            toc=True, prefer_left=True,
        )
    if sid == StrategyId.TERMS_ROWS.value:
        return ComposePlan(
            strategy_id=sid, element="terms", strategy_label=label,
            terms=True, prefer_left=True,
        )
    if sid == StrategyId.KEEP_BREAKS.value:
        return ComposePlan(
            strategy_id=sid, element="keep_breaks", strategy_label=label,
            keep_breaks=True, prefer_left=True, widen=True,
        )
    if sid == StrategyId.SHORT_NOWRAP.value:
        return ComposePlan(
            strategy_id=sid, element="short_label", strategy_label=label,
            short_label=True, prefer_left=True, widen=True,
        )
    if sid == StrategyId.HEADING.value:
        return ComposePlan(
            strategy_id=sid, element="heading", strategy_label=label,
            prefer_left=True,
        )
    return ComposePlan(
        strategy_id=StrategyId.BODY_FLOW.value,
        element="paragraph",
        strategy_label=strategy_label(StrategyId.BODY_FLOW.value),
    )


def _is_abbrev_token(line: str) -> bool:
    token = (line or "").strip()
    if not _ABBREV_TOKEN.match(token):
        return False
    if token.lower() in {
        "a", "an", "the", "or", "and", "to", "of", "in", "on", "for", "as",
    }:
        return False
    letters = [c for c in token if c.isalpha()]
    if not letters:
        return False
    # Glossary keys are ALL-CAPS or short mixed (QoR), not Title Case (Normal/Routing).
    upper = sum(1 for c in letters if c.isupper())
    lower = sum(1 for c in letters if c.islower())
    if lower > upper:
        return False
    if len(token) > 6 and lower > 0:
        return False
    return True


def is_terms_abbrev_key(text: str) -> bool:
    """Standalone glossary key (AB / RMB / QoR) — not a formula scrap."""
    return _is_abbrev_token((text or "").strip())


def is_terms_heading(text: str) -> bool:
    return bool(_TERMS_HEADING.match((text or "").strip()))


def _definition_looks_prose(val: str) -> bool:
    """True if the right-hand side is a real definition, not another key."""
    text = (val or "").strip()
    if not text or _is_abbrev_token(text):
        return False
    if any("\u4e00" <= c <= "\u9fff" for c in text):
        return True
    if " " in text and len(text) >= 4:
        return True
    if any(c.islower() for c in text) and len(text) >= 4:
        return True
    return len(text) >= 8


def is_page_chrome(block: LayoutBlock) -> bool:
    """Running header / footer / page number — never a glossary row."""
    if block.type in {BlockType.HEADER, BlockType.FOOTER, BlockType.PAGE_NUMBER}:
        return True
    return str(block.meta.get("chrome") or "") in {"header", "footer", "page_number"}


def tag_page_chrome(blocks: list[LayoutBlock]) -> int:
    """Mark running headers/footers before any terms decision.

    Cover display titles stay titles (large face). A short line in the top
    band, such as ``Virtuoso APR- ... : RAK``, is a header even if it starts
    with an acronym.
    """
    n = 0
    for block in blocks:
        if block.type == BlockType.FORMULA or is_script_symbol(block.text):
            block.translate = False
            block.protected = True
            block.meta.pop('chrome', None)
            continue
        if block.type == BlockType.CAPTION:
            continue
        if block.type in {BlockType.HEADER, BlockType.FOOTER, BlockType.PAGE_NUMBER}:
            block.meta["chrome"] = block.type.value
            _enable_chrome_translation(block)
            n += 1
            continue
        try:
            page_h = float(block.meta.get("page_height") or 0)
            font = float(block.meta.get("font_size_hint") or 10)
        except (TypeError, ValueError):
            continue
        if page_h < 100:
            continue
        text = (block.text or "").strip()
        if not text:
            continue
        lines = [ln for ln in text.splitlines() if ln.strip()]
        # Running header sits in the top band. Cover display titles are larger
        # (≥16pt) and are left alone. A bold 11–14pt line such as
        # "Virtuoso APR- ... : RAK" must not fall through to the glossary rules.
        if (
            block.bbox.y0 <= 52
            and block.bbox.y1 <= 90
            and len(lines) <= 2
            and len(text) <= 240
            and font < 16
            and not text.rstrip().endswith((".", "。"))
        ):
            block.meta["chrome"] = "header"
            _enable_chrome_translation(block)
            n += 1
        elif block.bbox.y0 >= page_h * 0.90 and len(text) <= 140 and font < 13:
            block.meta["chrome"] = "footer"
            _enable_chrome_translation(block)
            n += 1
    return n


def _enable_chrome_translation(block: LayoutBlock) -> None:
    """Running titles are translated; bare page numbers stay as-is."""
    kind = str(block.meta.get("chrome") or "")
    text = (block.text or "").strip()
    if block.type == BlockType.FORMULA or is_script_symbol(text) or kind not in {"header", "footer"} or not text or text.isdigit():
        return
    block.translate = True
    block.protected = False


def enforce_chrome_strategy(block: LayoutBlock) -> None:
    if not is_page_chrome(block) or not block.translate:
        return
    kind = str(block.meta.get("chrome") or block.type.value)
    apply_annotation(
        block,
        layout_role=LayoutRole.TITLE.value if kind == "header" else LayoutRole.OTHER.value,
        strategy_id=StrategyId.HEADING.value,
        confidence=0.95,
        layout_source="heuristic",
    )
    block.meta["chrome"] = kind
    block.meta.pop("terms", None)
    block.meta["font_locked"] = True


def merge_chrome_runs(page_blocks: list[LayoutBlock]) -> int:
    """Join same-band header fragments so APR- and the rest share one face."""
    headers = [
        b for b in page_blocks
        if b.meta.get("chrome") == "header" and b.translate and not b.meta.get("merge_into")
    ]
    headers.sort(key=lambda b: (b.bbox.y0, b.bbox.x0))
    used: set[str] = set()
    merged = 0
    for index, host in enumerate(headers):
        if host.source_id in used:
            continue
        cluster = [host]
        for other in headers[index + 1:]:
            if other.source_id in used or other.page != host.page:
                continue
            overlap = min(host.bbox.y1, other.bbox.y1) - max(host.bbox.y0, other.bbox.y0)
            band = max(6.0, min(host.bbox.y1 - host.bbox.y0, other.bbox.y1 - other.bbox.y0) * 0.4)
            if overlap >= band or abs(host.bbox.y0 - other.bbox.y0) <= 4:
                cluster.append(other)
        if len(cluster) < 2:
            continue
        cluster.sort(key=lambda b: b.bbox.x0)
        primary = cluster[0]
        primary.text = " ".join((b.text or "").strip() for b in cluster if (b.text or "").strip())
        primary.bbox.x0 = min(b.bbox.x0 for b in cluster)
        primary.bbox.x1 = max(b.bbox.x1 for b in cluster)
        primary.bbox.y0 = min(b.bbox.y0 for b in cluster)
        primary.bbox.y1 = max(b.bbox.y1 for b in cluster)
        hints = []
        rects = []
        for block in cluster:
            try:
                hints.append(float(block.meta.get("font_size_hint") or 10))
            except (TypeError, ValueError):
                pass
            rects.extend(block.meta.get("line_rects") or [[
                block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1,
            ]])
        if hints:
            hints.sort()
            primary.meta["font_size_hint"] = hints[0]
        primary.meta["line_rects"] = rects
        enforce_chrome_strategy(primary)
        for block in cluster[1:]:
            block.translate = False
            block.meta["merge_into"] = primary.source_id
            used.add(block.source_id)
        used.add(primary.source_id)
        merged += len(cluster) - 1
    return merged


_PART_ID = re.compile(r"^(b_\d+_\d+)p\d+_")


def _split_paragraph_key(block: LayoutBlock) -> str | None:
    """Shared id for parser splits of one paragraph (b_1_3p1_… / b_1_3p2_…)."""
    match = _PART_ID.match(block.source_id or "")
    return match.group(1) if match else None


def unify_paragraph_font_sizes(page_blocks: list[LayoutBlock]) -> int:
    """One font size for fragments of the same paragraph (e.g. split by an icon)."""
    bodies = [
        b for b in page_blocks
        if b.translate and not b.meta.get("merge_into") and not is_page_chrome(b)
        and b.type in {BlockType.PARAGRAPH, BlockType.CAPTION, BlockType.ABSTRACT}
        and not b.meta.get("terms")
        and b.meta.get("strategy_id") not in {StrategyId.TERMS_ROWS.value, StrategyId.TOC_TABLE.value}
    ]
    bodies.sort(key=lambda b: (b.page, b.bbox.y0, b.bbox.x0))
    clusters: list[list[LayoutBlock]] = []
    for block in bodies:
        placed = False
        for group in clusters:
            prev = group[-1]
            if prev.page != block.page:
                continue
            gap = block.bbox.y0 - prev.bbox.y1
            x_overlap = min(block.bbox.x1, prev.bbox.x1) - max(block.bbox.x0, prev.bbox.x0)
            key = _split_paragraph_key(block)
            same_para = bool(key and key == _split_paragraph_key(prev))
            if same_para or (0 <= gap <= 16 and x_overlap > 30):
                group.append(block)
                placed = True
                break
        if not placed:
            clusters.append([block])
    changed = 0
    for group in clusters:
        if len(group) < 2:
            continue
        hints = []
        for block in group:
            try:
                hints.append(float(block.meta.get("font_size_hint") or 10))
            except (TypeError, ValueError):
                hints.append(10.0)
        hints.sort()
        # Match the smaller body face so a stray large span cannot inflate one line.
        chosen = hints[0] if hints[-1] - hints[0] >= 1.5 else hints[len(hints) // 2]
        for block in group:
            block.meta["font_size_hint"] = round(chosen, 1)
            block.meta["font_locked"] = True
            changed += 1
    return changed


_SENTENCE_END = (".", "。", "!", "！", "?", "？")


def merge_soft_wrapped_paragraphs(page_blocks: list[LayoutBlock]) -> int:
    """Join soft-wrapped lines of one body paragraph.

    An icon or a MuPDF split otherwise translates each line on its own, so the
    model repeats the sentence and each fragment picks a different font size.
    """
    bodies = [
        b for b in page_blocks
        if b.translate and not b.meta.get("merge_into") and not is_page_chrome(b)
        and b.type in {BlockType.PARAGRAPH, BlockType.ABSTRACT}
        and not b.meta.get("terms")
        and b.meta.get("strategy_id") in {None, "", StrategyId.BODY_FLOW.value}
    ]
    bodies.sort(key=lambda b: (b.page, b.bbox.y0, b.bbox.x0))
    used: set[str] = set()
    merged = 0
    for index, host in enumerate(bodies):
        if host.source_id in used:
            continue
        cluster = [host]
        tail = host
        for other in bodies[index + 1:]:
            if other.source_id in used or other.page != host.page:
                continue
            if other.meta.get('paragraph_break_before') == 'indent':
                break
            gap = other.bbox.y0 - tail.bbox.y1
            overlap = min(other.bbox.x1, tail.bbox.x1) - max(other.bbox.x0, tail.bbox.x0)
            prev = (tail.text or "").rstrip()
            if gap > 10 or overlap < 40:
                break
            if gap < -2 or prev.endswith(_SENTENCE_END):
                break
            cluster.append(other)
            tail = other
        if len(cluster) < 2:
            continue
        primary = cluster[0]
        pieces: list[str] = []
        icons: list[dict] = []
        rects: list = []
        hints: list[float] = []
        for block in cluster:
            text = (block.text or "").strip()
            local = list(block.meta.get("inline_icons") or [])
            if local and text:
                offset = len(icons)

                def _renumber(match: re.Match, shift: int = offset) -> str:
                    return f"[[ICON:{int(match.group(1)) + shift}]]"

                text = re.sub(r"\[\[ICON:(\d+)\]\]", _renumber, text)
                for icon in local:
                    item = dict(icon)
                    item["id"] = len(icons)
                    icons.append(item)
            if text:
                pieces.append(text)
            try:
                hints.append(float(block.meta.get("font_size_hint") or 10))
            except (TypeError, ValueError):
                pass
            rects.extend(block.meta.get("line_rects") or [[
                block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1,
            ]])
        primary.text = "\n".join(pieces)
        primary.bbox.x0 = min(b.bbox.x0 for b in cluster)
        primary.bbox.x1 = max(b.bbox.x1 for b in cluster)
        primary.bbox.y0 = min(b.bbox.y0 for b in cluster)
        primary.bbox.y1 = max(b.bbox.y1 for b in cluster)
        if hints:
            hints.sort()
            primary.meta["font_size_hint"] = hints[0]
        primary.meta["font_locked"] = True
        primary.meta["line_rects"] = rects
        if icons:
            primary.meta["inline_icons"] = icons
        apply_annotation(
            primary,
            layout_role=LayoutRole.PARAGRAPH.value,
            strategy_id=StrategyId.BODY_FLOW.value,
            confidence=0.9,
            layout_source="heuristic",
        )
        for block in cluster[1:]:
            block.translate = False
            block.meta["merge_into"] = primary.source_id
            used.add(block.source_id)
        used.add(primary.source_id)
        merged += len(cluster) - 1
    return merged


def looks_like_terms_text(text: str) -> bool:
    """Abbrev + definition (one line, two lines, or multi-entry glossary)."""
    raw = (text or "").strip()
    if not raw or is_terms_heading(raw) or '[[ICON:' in raw or re.match(r'^(?:Action|操作|步骤)\s*\d+\s*[:：]', raw, re.I):
        return False
    entries = parse_terms_entries(raw)
    if len(entries) >= 2:
        return True
    if len(entries) == 1:
        return _definition_looks_prose(entries[0][1])
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 2 and _is_abbrev_token(lines[0]) and _definition_looks_prose(lines[1]):
        return True
    return False


def heuristic_strategy(
    block: LayoutBlock,
    *,
    text: str | None = None,
    source_text: str | None = None,
) -> ComposePlan:
    """Deterministic fallback used when LLM is absent / low-confidence / failed."""
    if is_page_chrome(block):
        return plan_from_strategy_id(StrategyId.HEADING.value)
    sample = (text or block.text or "").strip()
    source = (source_text or block.text or "").strip()
    if bool(block.meta.get("toc")) or is_toc_text(sample) or is_toc_text(source):
        return plan_from_strategy_id(StrategyId.TOC_TABLE.value)
    if is_terms_heading(source):
        return plan_from_strategy_id(StrategyId.HEADING.value)
    # Glossary pair BEFORE keep_breaks — "RCM\\nRouting Constraint Manager"
    # must not become cover-style nowrap stacks.
    if looks_like_terms_text(sample) or looks_like_terms_text(source):
        return plan_from_strategy_id(StrategyId.TERMS_ROWS.value)
    # Page-promoted glossary cells (abbrev key or definition-only sibling).
    if (
        block.meta.get("layout_source") == "heuristic"
        and (
            block.meta.get("layout_role") == LayoutRole.TERMS.value
            or bool(block.meta.get("terms"))
        )
    ):
        if is_terms_abbrev_key(sample) and not looks_like_terms_text(sample):
            return plan_from_strategy_id(StrategyId.SHORT_NOWRAP.value)
        return plan_from_strategy_id(StrategyId.TERMS_ROWS.value)
    # Titles/sections before short_label — "Overview" is a heading, not a badge.
    # Multi-line cover titles still need keep_breaks (CJK nowrap lines).
    if block.type in {BlockType.TITLE, BlockType.SECTION}:
        if keeps_line_breaks(sample) or keeps_line_breaks(source):
            return plan_from_strategy_id(StrategyId.KEEP_BREAKS.value)
        return plan_from_strategy_id(StrategyId.HEADING.value)
    if is_terms_abbrev_key(sample):
        return plan_from_strategy_id(StrategyId.SHORT_NOWRAP.value)
    if is_short_label(sample):
        return plan_from_strategy_id(StrategyId.SHORT_NOWRAP.value)
    if keeps_line_breaks(sample) or keeps_line_breaks(source):
        return plan_from_strategy_id(StrategyId.KEEP_BREAKS.value)
    return plan_from_strategy_id(StrategyId.BODY_FLOW.value)


def is_wrapped_prose(block: LayoutBlock) -> bool:
    """Printed paragraph wraps are not semantic cover/field line breaks."""
    return (block.type == BlockType.PARAGRAPH and not field_rows(block.text)
            and not block.meta.get('toc') and not block.meta.get('terms')
            and ('\n' in block.text or bool(block.meta.get('paragraph_part')))
            and len(re.findall(r'[A-Za-z]{2,}', block.text)) >= 12
            and block.text.rstrip().endswith(('.', ')', '。')))


def resolve_compose_plan(
    block: LayoutBlock,
    *,
    text: str | None = None,
    source_text: str | None = None,
) -> ComposePlan:
    """Use the bound style, with source-based safeguards for prose."""
    if is_wrapped_prose(block):
        return plan_from_strategy_id(StrategyId.BODY_FLOW.value)
    if field_rows(block.text):
        return plan_from_strategy_id(StrategyId.KEEP_BREAKS.value)
    sid = normalize_strategy_id(block.meta.get("strategy_id"))
    source = str(block.meta.get("layout_source") or "")
    try:
        conf = float(block.meta.get("layout_confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    style = block.meta.get("style")
    if isinstance(style, dict) and style.get("locked"):
        bound = normalize_strategy_id(str(style.get("strategy_id") or "")) or sid
        return plan_from_strategy_id(bound or StrategyId.BODY_FLOW.value)
    if is_page_chrome(block):
        return plan_from_strategy_id(StrategyId.HEADING.value)
    # Glossary pairs always win over a stale keep_breaks annotation.
    sample = (text or block.text or "").strip()
    src_text = (source_text or block.text or "").strip()
    if looks_like_terms_text(sample) or looks_like_terms_text(src_text):
        return plan_from_strategy_id(StrategyId.TERMS_ROWS.value)
    if sid and source == "heuristic":
        return plan_from_strategy_id(sid)
    if sid and source == "llm" and conf >= _CONFIDENCE_FLOOR:
        return plan_from_strategy_id(sid)
    return heuristic_strategy(block, text=text, source_text=source_text)


_STYLE_TRANSLATE = {
    "header": "整句翻译页眉。保留产品名与缩写，不要拆成术语键和释义，不要删掉句首或句尾。",
    "footer": "整句翻译页脚，页码数字原样保留。",
    "heading": "只翻译标题本身，不要在前后添加「术语」「章节」等标签。",
    "body": "按正文翻译。不要把上一行已经译过的半句再说一遍。[[ICON:n]] 原样保留。",
    "terms": "术语表的一行，不是标题。缩写键保留英文，只翻译释义。禁止在行首输出「术语」。",
    "toc": "目录行：翻译条目标题，保留引导点和页码。",
    "label": "短标签，保持单行，不要展开。",
    "cover": "按原有换行翻译，每行一条，不要合并成一段。",
}

_BODY_STYLE_DELTA_PT = 2.0


def _style_family(block: LayoutBlock) -> str:
    if is_wrapped_prose(block):
        return "body"
    if block.meta.get("chrome") == "header" or block.type == BlockType.HEADER:
        return "header"
    if block.meta.get("chrome") == "footer" or block.type == BlockType.FOOTER:
        return "footer"
    if field_rows(block.text):
        return "cover"
    if block.meta.get('inline_icons') or re.match(r'^(?:Action|操作|步骤)\s*\d+\s*[:：]', block.text.strip(), re.I):
        return "body"
    sid = str(block.meta.get("strategy_id") or "")
    role = str(block.meta.get("layout_role") or "")
    if sid == StrategyId.TOC_TABLE.value or role == LayoutRole.TOC.value or block.meta.get("toc"):
        return "toc"
    if sid == StrategyId.TERMS_ROWS.value or role == LayoutRole.TERMS.value or block.meta.get("terms"):
        return "terms"
    if sid == StrategyId.SHORT_NOWRAP.value or role == LayoutRole.SHORT_LABEL.value:
        return "label"
    if sid == StrategyId.KEEP_BREAKS.value:
        return "cover"
    if sid == StrategyId.HEADING.value or block.type in {BlockType.TITLE, BlockType.SECTION}:
        return "heading"
    return "body"


def _hint_pt(block: LayoutBlock) -> float:
    try:
        return float(block.meta.get("font_size_hint") or 10)
    except (TypeError, ValueError):
        return 10.0


def _median(values: list[float]) -> float:
    if not values:
        return 10.0
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def bind_style_library(page_blocks: list[LayoutBlock]) -> list[dict]:
    """Bind an idempotent style from immutable source measurements.

    Semantic roles choose a renderer; they do not erase distinct source faces.
    Only glossary column geometry is shared across rows.
    """
    active = [b for b in page_blocks if b.translate and not b.meta.get("merge_into")
              and (b.text or "").strip()]
    terms = [b for b in active if _style_family(b) == "terms"]
    offsets = []
    for block in terms:
        # Original line rectangles retain the actual tab stop after row merging.
        right = [float(r[0]) - block.bbox.x0 for r in block.meta.get("line_rects", [])
                 if float(r[0]) > block.bbox.x0 + 16]
        if right:
            offsets.append(min(right))
    key_width = _median(offsets) if offsets else 48.0
    catalog = {}
    for block in active:
        if (block.meta.get("layout_source") == "llm"
                and float(block.meta.get("layout_confidence") or 0) < _CONFIDENCE_FLOOR):
            block.meta.pop("terms", None)
            block.meta.pop("toc", None)
            annotate_block_heuristic(block)
        code = _style_family(block)
        source_font = float(block.meta.setdefault("source_font_size", _hint_pt(block)))
        font = round(max(7.0, min(source_font, 28.0)), 2)
        align = str(block.meta.get("align") or "left")
        if align not in {"left", "center", "right", "justify"}:
            align = "left"
        single_line = (code in {"header", "footer", "label"} and "\n" not in block.text) or (
            code == "heading" and "\n" not in block.text
            and block.bbox.y1 - block.bbox.y0 <= 32)
        spec = {
            "code": code,
            "strategy_id": {
                "header": "heading", "footer": "heading", "heading": "heading",
                "body": "body_flow", "terms": "terms_rows", "toc": "toc_table",
                "label": "short_nowrap", "cover": "keep_breaks",
            }[code],
            "font_size": font, "bold": bool(block.meta.get("bold")),
            "align": align, "single_line": single_line,
            "key_width": round(key_width, 2) if code == "terms" else None,
            "translate": _STYLE_TRANSLATE[code], "locked": True,
            "font_profile": block.meta.get("body_font", "yahei") if code in {"body", "toc", "terms"} else "yahei",
            "min_font_size": round(max(7.0, font * (0.85 if code in {"body", "toc", "terms"} else 0.70)), 2),
        }
        block.meta["style_code"] = code
        block.meta["style"] = spec
        block.meta["font_size_hint"] = source_font
        block.meta["font_locked"] = True
        block.meta["strategy_id"] = spec["strategy_id"]
        catalog[(code, font, spec["bold"], align)] = spec
    return list(catalog.values())


def apply_annotation(
    block: LayoutBlock,
    *,
    layout_role: str | None,
    strategy_id: str | None,
    confidence: float,
    layout_source: str,
) -> None:
    role = normalize_layout_role(layout_role) or LayoutRole.OTHER.value
    sid = normalize_strategy_id(strategy_id)
    if not sid:
        sid = ROLE_DEFAULT_STRATEGY.get(role, StrategyId.BODY_FLOW.value)
    # Role/strategy consistency: terms/toc must keep their dedicated strategies.
    if role == LayoutRole.TOC.value:
        sid = StrategyId.TOC_TABLE.value
    elif role == LayoutRole.TERMS.value:
        # Bare abbrev keys keep short_nowrap for left-column badges.
        if is_terms_abbrev_key(block.text or "") and not looks_like_terms_text(block.text or ""):
            sid = StrategyId.SHORT_NOWRAP.value
        else:
            sid = StrategyId.TERMS_ROWS.value
    block.meta.pop("terms", None)
    block.meta.pop("toc", None)
    block.meta.pop("style", None)
    block.meta["layout_role"] = role
    block.meta["strategy_id"] = sid
    block.meta["layout_confidence"] = max(0.0, min(1.0, float(confidence)))
    block.meta["layout_source"] = layout_source
    if sid == StrategyId.TOC_TABLE.value:
        block.meta["toc"] = True
    if role == LayoutRole.TERMS.value or sid == StrategyId.TERMS_ROWS.value:
        block.meta["terms"] = True


def annotate_block_heuristic(block: LayoutBlock) -> None:
    if not block.translate or not (block.text or "").strip():
        return
    plan = heuristic_strategy(block)
    role = LayoutRole.PARAGRAPH.value
    if plan.toc:
        role = LayoutRole.TOC.value
    elif plan.terms or plan.strategy_id == StrategyId.TERMS_ROWS.value:
        role = LayoutRole.TERMS.value
    elif plan.strategy_id == StrategyId.HEADING.value:
        role = (
            LayoutRole.SECTION.value
            if block.type == BlockType.SECTION
            else LayoutRole.TITLE.value
        )
    elif plan.short_label:
        role = (
            LayoutRole.SHORT_LABEL.value
            if not is_terms_abbrev_key(block.text or "")
            else LayoutRole.TERMS.value
        )
    elif plan.keep_breaks:
        role = LayoutRole.COVER_FIELDS.value
    apply_annotation(
        block,
        layout_role=role,
        strategy_id=plan.strategy_id,
        confidence=0.7,
        layout_source="heuristic",
    )


# Types that never join a Terms glossary column — defined early for zone helpers.
_SKIP_TYPES_FOR_TERMS = {
    BlockType.FORMULA,
    BlockType.FIGURE,
    BlockType.TABLE,
    BlockType.HEADER,
    BlockType.FOOTER,
    BlockType.PAGE_NUMBER,
}

_Y_ALIGN_PT = 10.0


def promote_terms_section(page_blocks: list[LayoutBlock]) -> int:
    """After per-block heuristics, mark Terms-section rows as glossary entries.

    Cadence-style pages: heading ``Terms`` then ``AB`` | ``Annotation Browser``
    columns (separate blocks) or ``RCM\\nRouting Constraint Manager`` pairs.
    """
    ordered = sorted(
        page_blocks,
        key=lambda b: (b.bbox.y0, b.bbox.x0, b.source_id or ""),
    )
    in_terms = False
    prev_key = False
    promoted = 0
    for block in ordered:
        text = (block.text or "").strip()
        if not text:
            continue
        if is_terms_heading(text):
            in_terms = True
            prev_key = False
            continue
        if is_page_chrome(block):
            continue
        if not in_terms:
            continue
        if block.type in _SKIP_TYPES_FOR_TERMS:
            continue
        # Leave the Terms section on the next real heading / long prose.
        if block.type in {BlockType.TITLE, BlockType.SECTION} and not looks_like_terms_text(text):
            if not is_terms_abbrev_key(text) and len(text) > 20:
                in_terms = False
                prev_key = False
                continue
        if not block.translate and not block.meta.get("merge_into"):
            prev_key = False
            continue
        if block.meta.get("merge_into"):
            continue
        is_key = is_terms_abbrev_key(text) and not looks_like_terms_text(text)
        is_pair = looks_like_terms_text(text)
        is_def = (
            prev_key
            and not is_key
            and not is_pair
            and len(text) <= 160
            and not text.rstrip().endswith((".", "。", ":", "："))
        )
        if is_key or is_pair or is_def:
            apply_annotation(
                block,
                layout_role=LayoutRole.TERMS.value,
                strategy_id=(
                    StrategyId.SHORT_NOWRAP.value if is_key else StrategyId.TERMS_ROWS.value
                ),
                confidence=0.85,
                layout_source="heuristic",
            )
            promoted += 1
            prev_key = is_key
        else:
            # Long body after Terms ends the glossary zone.
            if len(text) > 160 or (text.count(" ") > 18 and not is_pair):
                in_terms = False
            prev_key = False
    return promoted


def _terms_zone_blocks(page_blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    """Blocks that fall under a Terms/Glossary heading on this page."""
    ordered = sorted(
        page_blocks,
        key=lambda b: (b.bbox.y0, b.bbox.x0, b.source_id or ""),
    )
    in_terms = False
    zone: list[LayoutBlock] = []
    for block in ordered:
        text = (block.text or "").strip()
        if not text:
            continue
        if is_terms_heading(text):
            in_terms = True
            continue
        if is_page_chrome(block):
            continue
        if not in_terms:
            continue
        if block.type in _SKIP_TYPES_FOR_TERMS:
            continue
        if block.type in {BlockType.TITLE, BlockType.SECTION} and not looks_like_terms_text(text):
            if not is_terms_abbrev_key(text) and len(text) > 20:
                break
        if len(text) > 160 and not looks_like_terms_text(text) and not is_terms_abbrev_key(text):
            break
        zone.append(block)
    return zone


def merge_terms_column_pairs(page_blocks: list[LayoutBlock]) -> int:
    """Merge left abbrev + right definition into one ``terms_rows`` block.

    Produces figure-2 style two-column glossary rows: one HTML table row per
    entry, shared column edges across the Terms section.
    """
    zone = _terms_zone_blocks(page_blocks)
    if not zone:
        return 0

    keys = [
        b for b in zone
        if b.translate
        and not b.meta.get("merge_into")
        and is_terms_abbrev_key(b.text or "")
        and not looks_like_terms_text(b.text or "")
    ]
    defs = [
        b for b in zone
        if b.translate
        and not b.meta.get("merge_into")
        and b.source_id not in {k.source_id for k in keys}
        and not is_terms_heading(b.text or "")
        and (
            looks_like_terms_text(b.text or "")
            or (
                len((b.text or "").strip()) <= 160
                and not (b.text or "").rstrip().endswith((".", "。"))
                and any(c.isalpha() for c in (b.text or ""))
            )
        )
    ]

    used: set[str] = set()
    merged = 0

    def _y_close(a: LayoutBlock, b: LayoutBlock) -> bool:
        ay = (a.bbox.y0 + a.bbox.y1) / 2
        by = (b.bbox.y0 + b.bbox.y1) / 2
        return abs(ay - by) <= _Y_ALIGN_PT or abs(a.bbox.y0 - b.bbox.y0) <= _Y_ALIGN_PT

    for key_block in keys:
        if key_block.source_id in used:
            continue
        best: LayoutBlock | None = None
        best_score = 1e18
        for def_block in defs:
            if def_block.source_id in used:
                continue
            if def_block.bbox.x0 < key_block.bbox.x1 - 4:
                continue
            if not _y_close(key_block, def_block):
                continue
            # Prefer closest right-hand neighbor.
            score = (def_block.bbox.x0 - key_block.bbox.x1) + abs(
                ((key_block.bbox.y0 + key_block.bbox.y1) / 2)
                - ((def_block.bbox.y0 + def_block.bbox.y1) / 2)
            ) * 2
            if score < best_score:
                best_score = score
                best = def_block
        if best is None:
            continue

        key_text = (key_block.text or "").strip()
        def_text = (best.text or "").strip()
        # If def already is "KEY rest", strip duplicate key.
        if looks_like_terms_text(def_text):
            entries = parse_terms_entries(def_text)
            if entries and entries[0][0].upper() == key_text.upper():
                def_text = entries[0][1]
        key_w = (key_block.bbox.x1 - key_block.bbox.x0) + 12
        key_block.meta["terms_key_width"] = round(max(32.0, min(72.0, key_w)), 1)
        key_block.text = f"{key_text}\n{def_text}"
        key_block.bbox = BBox(
            x0=min(key_block.bbox.x0, best.bbox.x0),
            y0=min(key_block.bbox.y0, best.bbox.y0),
            x1=max(key_block.bbox.x1, best.bbox.x1),
            y1=max(key_block.bbox.y1, best.bbox.y1),
        )
        line_rects = list(key_block.meta.get("line_rects") or [])
        if not line_rects:
            line_rects = [[
                key_block.bbox.x0, key_block.bbox.y0,
                key_block.bbox.x1, key_block.bbox.y1,
            ]]
        other_lines = best.meta.get("line_rects") or [[
            best.bbox.x0, best.bbox.y0, best.bbox.x1, best.bbox.y1,
        ]]
        line_rects.extend(other_lines)
        key_block.meta["line_rects"] = line_rects
        key_block.meta["terms_merged_from"] = best.source_id
        # Prefer the definition's body size over a bold key face.
        def_hint = best.meta.get("font_size_hint")
        key_hint = key_block.meta.get("font_size_hint")
        try:
            sizes = [float(x) for x in (def_hint, key_hint) if x is not None]
            if sizes:
                key_block.meta["font_size_hint"] = min(sizes)
        except (TypeError, ValueError):
            pass
        apply_annotation(
            key_block,
            layout_role=LayoutRole.TERMS.value,
            strategy_id=StrategyId.TERMS_ROWS.value,
            confidence=0.95,
            layout_source="heuristic",
        )

        best.translate = False
        best.protected = False
        best.meta["merge_into"] = key_block.source_id
        best.meta["layout_absorb"] = True
        used.add(key_block.source_id)
        used.add(best.source_id)
        merged += 1

    # Standalone pair blocks (already KEY + def in one) → terms_rows.
    for block in zone:
        if block.meta.get("merge_into") or not block.translate:
            continue
        if looks_like_terms_text(block.text or ""):
            apply_annotation(
                block,
                layout_role=LayoutRole.TERMS.value,
                strategy_id=StrategyId.TERMS_ROWS.value,
                confidence=0.9,
                layout_source="heuristic",
            )

    # Unify column edges so every glossary row shares the same two-column frame.
    rows = [
        b for b in page_blocks
        if b.translate
        and not b.meta.get("merge_into")
        and (
            b.meta.get("strategy_id") == StrategyId.TERMS_ROWS.value
            or looks_like_terms_text(b.text or "")
        )
        and b.page == (zone[0].page if zone else b.page)
    ]
    # Limit unify to this page's zone y-range.
    if zone and rows:
        z_y0 = min(b.bbox.y0 for b in zone)
        z_y1 = max(b.bbox.y1 for b in zone)
        rows = [b for b in rows if b.bbox.y0 >= z_y0 - 2 and b.bbox.y1 <= z_y1 + 2]
    if len(rows) >= 2:
        x0 = min(b.bbox.x0 for b in rows)
        x1 = max(b.bbox.x1 for b in rows)
        for b in rows:
            b.bbox.x0 = x0
            b.bbox.x1 = x1

    return merged


# ── Terms HTML (only when strategy_id == terms_rows) ─────────────────────────

def parse_terms_entries(text: str) -> list[tuple[str, str]]:
    """Parse abbrev/definition pairs — one or many glossary rows."""
    raw = (text or "").strip()
    if not raw:
        return []
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    # Single line: prefer multi-abbrev flat lists; else one "KEY definition" pair.
    if len(lines) == 1:
        flat_keys = _FLAT_ABBREV_SPLIT.findall(raw)
        # Keep only keys that pass abbrev rules (drop Title-Case false hits).
        flat_keys = [k for k in flat_keys if _is_abbrev_token(k)]
        if len(flat_keys) >= 2:
            pieces = _FLAT_ABBREV_SPLIT.split(raw)
            if pieces[0].strip():
                # Never discard a sentence prefix just because it contains acronyms.
                return []
            rebuilt: list[str] = []
            i = 1
            while i < len(pieces):
                key = pieces[i].strip()
                val = pieces[i + 1].strip() if i + 1 < len(pieces) else ""
                if key and _is_abbrev_token(key):
                    rebuilt.append(key)
                    if val:
                        rebuilt.append(val)
                elif rebuilt and val:
                    # Continuation of previous definition (Title-Case word).
                    rebuilt[-1] = f"{rebuilt[-1]} {key} {val}".strip() if key else f"{rebuilt[-1]} {val}".strip()
                i += 2
            lines = rebuilt
        else:
            match = _LEADING_ABBREV_DEF.match(lines[0])
            if (
                match
                and _is_abbrev_token(match.group(1))
                and _definition_looks_prose(match.group(2))
            ):
                return [(match.group(1), match.group(2).strip())]
            return []

    entries: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        if _is_abbrev_token(lines[i]):
            key = lines[i]
            i += 1
            parts: list[str] = []
            while i < len(lines) and not _is_abbrev_token(lines[i]):
                parts.append(lines[i])
                i += 1
            if parts:
                entries.append((key, " ".join(parts)))
        else:
            i += 1
    return entries


def format_terms_html(text: str) -> tuple[str, str]:
    raw = text or ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if lines and (is_terms_heading(lines[0]) or lines[0] in {"术语", "术语表", "缩略语", "名词解释"}):
        lines = lines[1:]
        raw = "\n".join(lines)
    entries = parse_terms_entries(raw)
    # One glossary row is enough for a two-column table (Cadence per-entry blocks).
    if len(entries) >= 1:
        rows: list[str] = []
        prose_parts: list[str] = []
        for key, val in entries:
            prose_parts.append(key)
            prose_parts.append(val)
            rows.append(
                "<tr>"
                f'<td class="terms-key">{escape(key)}</td>'
                f'<td class="terms-val">{escape(val)}</td>'
                "</tr>"
            )
        html = '<table class="terms-table">' + "".join(rows) + "</table>"
        return html, "".join(prose_parts)
    # Definition-only cell inside a Terms section (abbrev is a sibling block).
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) >= 2:
        html = "<br/>".join(escape(ln) for ln in lines)
        return html, "".join(lines)
    return escape(raw), raw


TERMS_CSS_RULES = (
    "table.terms-table{width:100%;table-layout:fixed;border-collapse:collapse;"
    "margin:0;padding:0}"
    # Fixed key column (~figure-2 tab stop): abbrev left, definition in a shared column.
    "td.terms-key{text-align:left;vertical-align:top;white-space:nowrap;"
    "padding:0 8pt 1pt 0;width:48pt;font-weight:bold}"
    "td.terms-val{text-align:left;vertical-align:top;padding:0;"
    "font-weight:normal;white-space:normal}"
)
