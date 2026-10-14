"""Literal case-sensitive, longest-first term matching; never regex from users."""
import re
from collections import Counter

def term_matches(text, terms):
    if not terms: return []
    alternatives = []
    for term in sorted(set(terms), key=len, reverse=True):
        left = r'(?<![A-Za-z0-9_])' if term[0].isascii() and (term[0].isalnum() or term[0]=='_') else ''
        right = r'(?![A-Za-z0-9_])' if term[-1].isascii() and (term[-1].isalnum() or term[-1]=='_') else ''
        alternatives.append(left+re.escape(term)+right)
    return re.findall('|'.join(alternatives),text)

def term_issue(source, target, terms):
    missing = Counter(term_matches(source,terms))-Counter(term_matches(target,terms))
    return '个人术语未原样保留：'+', '.join(missing) if missing else None

def apply_terms(blocks, selected, terms):
    for block in blocks:
        block.meta['personal_terms'] = list(terms)
        remaining = block.text
        hits = term_matches(block.text, terms)
        for hit in hits:
            remaining = remaining.replace(hit, '', 1)
        term_only = bool(hits) and not re.search(r'\w', remaining)
        if block.page not in selected or term_only:
            block.translate = False
            block.protected = True
            block.meta['personal_preserved'] = True
