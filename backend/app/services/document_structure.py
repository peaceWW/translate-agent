"""Deterministic document structures that must survive model translation."""
import re


def is_shell_block(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    def command(line):
        return bool(
            re.fullmatch(r'tar\s+(?:-[A-Za-z]+|[ctxrvzjfJpO]+)\s+\S+(?:\s+\S+)*', line)
            or re.fullmatch(r'cd\s+(?:--\s+)?(?:[^\s]+|"[^"]+"|\'[^\']+\')', line)
            or re.fullmatch(r'(?:unzip|gunzip|gzip)\s+(?:-[A-Za-z]+\s+)*\S+\.(?:zip|gz|tgz)', line)
        )
    return bool(lines) and all(command(line) for line in lines)


_FIELDS = re.compile(r'(?<![A-Za-z0-9_])(?:Library|Cell|View|Application|库|单元|视图|应用)\s*[:：]', re.I)


def field_rows(text: str) -> list[str]:
    matches = list(_FIELDS.finditer(text))
    if len(matches) < 2 or text[:matches[0].start()].strip():
        return []
    return [re.sub(r'\s*\n\s*', ' ', text[item.start():matches[i+1].start() if i+1 < len(matches) else len(text)]).strip()
            for i, item in enumerate(matches)]


_TOC_ROW = re.compile(r'(.+?)(?:\s*[.．·…]{2,}\s*|\s+)(\d+)\s*')


def restore_toc_numbers(source: str, target: str) -> str:
    """Restore a missing page number only with a complete ordered row mapping."""
    originals = [line.strip() for line in source.splitlines() if line.strip()]
    # Require leaders: ordinary paragraphs ending in numbers are not directories.
    if not originals or not all(re.search(r'[.．·…]{2,}', line) for line in originals):
        return target
    parsed = [_TOC_ROW.fullmatch(line) for line in originals]
    if not all(parsed):
        return target
    rows = [line.strip() for line in target.splitlines() if line.strip()]
    if len(rows) != len(parsed):
        raise ValueError('目录条目数量与原文不一致')
    fixed = []
    for original, row in zip(parsed, rows):
        match = _TOC_ROW.fullmatch(row)
        if match:
            if match.group(2) != original.group(2):
                raise ValueError('目录页码或条目顺序与原文不一致')
            fixed.append(row)
        elif re.fullmatch(r'.+?\s*[.．·…]{2,}\s*', row):
            fixed.append(row + ' ' + original.group(2))
        else:
            raise ValueError('目录条目缺少完整标题或分隔符')
    return '\n'.join(fixed)


def is_script_symbol(text: str) -> bool:
    """Standalone mathematical variable, not prose containing a variable."""
    return bool(re.fullmatch(r'[A-Za-zΑ-ω]{1,3}(?:<(?:sub|sup)>[A-Za-zΑ-ω0-9+−-]{1,8}</(?:sub|sup)>){1,2}[.,;]?', text.strip()))
