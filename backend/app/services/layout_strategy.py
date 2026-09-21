"""Whitelist layout strategies: LLM picks an id; composer only executes it."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from html import escape
import re

from app.models.schemas import BlockType, LayoutBlock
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
_FLAT_ABBREV_SPLIT = re.compile(
    r"(?<![A-Za-z0-9])([A-Z][A-Za-z0-9/+_-]{1,11})(?=\s*[\u4e00-\u9fff(A-Za-z])"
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


def heuristic_strategy(
    block: LayoutBlock,
    *,
    text: str | None = None,
    source_text: str | None = None,
) -> ComposePlan:
    """Deterministic fallback used when LLM is absent / low-confidence / failed."""
    sample = (text or block.text or "").strip()
    source = (source_text or block.text or "").strip()
    if bool(block.meta.get("toc")) or is_toc_text(sample) or is_toc_text(source):
        return plan_from_strategy_id(StrategyId.TOC_TABLE.value)
    # Titles/sections before short_label — "Overview" is a heading, not a badge.
    # Multi-line cover titles still need keep_breaks (CJK nowrap lines).
    if block.type in {BlockType.TITLE, BlockType.SECTION}:
        if keeps_line_breaks(sample) or keeps_line_breaks(source):
            return plan_from_strategy_id(StrategyId.KEEP_BREAKS.value)
        return plan_from_strategy_id(StrategyId.HEADING.value)
    if is_short_label(sample):
        return plan_from_strategy_id(StrategyId.SHORT_NOWRAP.value)
    if keeps_line_breaks(sample) or keeps_line_breaks(source):
        return plan_from_strategy_id(StrategyId.KEEP_BREAKS.value)
    return plan_from_strategy_id(StrategyId.BODY_FLOW.value)


def resolve_compose_plan(
    block: LayoutBlock,
    *,
    text: str | None = None,
    source_text: str | None = None,
) -> ComposePlan:
    """Prefer meta.strategy_id from LLM/heuristic annotation; else live heuristics."""
    sid = normalize_strategy_id(block.meta.get("strategy_id"))
    source = str(block.meta.get("layout_source") or "")
    try:
        conf = float(block.meta.get("layout_confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    if sid and source == "heuristic":
        return plan_from_strategy_id(sid)
    if sid and source == "llm" and conf >= _CONFIDENCE_FLOOR:
        return plan_from_strategy_id(sid)
    return heuristic_strategy(block, text=text, source_text=source_text)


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
        sid = StrategyId.TERMS_ROWS.value
    block.meta["layout_role"] = role
    block.meta["strategy_id"] = sid
    block.meta["layout_confidence"] = max(0.0, min(1.0, float(confidence)))
    block.meta["layout_source"] = layout_source
    if sid == StrategyId.TOC_TABLE.value:
        block.meta["toc"] = True


def annotate_block_heuristic(block: LayoutBlock) -> None:
    if not block.translate or not (block.text or "").strip():
        return
    plan = heuristic_strategy(block)
    role = LayoutRole.PARAGRAPH.value
    if plan.toc:
        role = LayoutRole.TOC.value
    elif plan.strategy_id == StrategyId.HEADING.value:
        role = (
            LayoutRole.SECTION.value
            if block.type == BlockType.SECTION
            else LayoutRole.TITLE.value
        )
    elif plan.short_label:
        role = LayoutRole.SHORT_LABEL.value
    elif plan.keep_breaks:
        role = LayoutRole.COVER_FIELDS.value
    apply_annotation(
        block,
        layout_role=role,
        strategy_id=plan.strategy_id,
        confidence=0.7,
        layout_source="heuristic",
    )


# ── Terms HTML (only when strategy_id == terms_rows) ─────────────────────────

def _is_abbrev_token(line: str) -> bool:
    token = (line or "").strip()
    return bool(_ABBREV_TOKEN.match(token)) and token.lower() not in {
        "a", "an", "the", "or", "and", "to", "of", "in", "on", "for", "as",
    }


def parse_terms_entries(text: str) -> list[tuple[str, str]]:
    """Parse abbrev/definition pairs — only for explicitly labeled terms blocks."""
    raw = (text or "").strip()
    if not raw:
        return []
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) <= 1 and _FLAT_ABBREV_SPLIT.search(raw):
        pieces = _FLAT_ABBREV_SPLIT.split(raw)
        rebuilt: list[str] = []
        i = 1
        while i < len(pieces):
            key = pieces[i].strip()
            val = pieces[i + 1].strip() if i + 1 < len(pieces) else ""
            if key:
                rebuilt.append(key)
            if val:
                rebuilt.append(val)
            i += 2
        lines = rebuilt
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
    entries = parse_terms_entries(text)
    if len(entries) < 2:
        # Fall back to one-entry-per-line breaks so something still wraps.
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        if len(lines) >= 2:
            html = "<br/>".join(escape(ln) for ln in lines)
            return html, "".join(lines)
        return escape(text or ""), text or ""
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


TERMS_CSS_RULES = (
    "table.terms-table{width:100%;table-layout:fixed;border-collapse:collapse}"
    "td.terms-key{text-align:left;vertical-align:top;white-space:nowrap;"
    "padding:1pt 10pt 1pt 0;width:1%;font-weight:bold}"
    "td.terms-val{text-align:left;vertical-align:top;padding:1pt 0}"
)
