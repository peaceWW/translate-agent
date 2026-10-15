"""Shared glossary parsing and HTML formatting; no strategy dependencies."""
import re
from collections import Counter
from html import escape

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
    # A flat list with adjacent keys can otherwise silently discard a prefix
    # ("TSMCN22 PDK 使用指南" -> only "PDK 使用指南"). Such text is prose.
    original = Counter(c for c in raw if c.isalnum())
    parsed = Counter(c for key, value in entries for c in key + value if c.isalnum())
    return [] if original - parsed else entries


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
