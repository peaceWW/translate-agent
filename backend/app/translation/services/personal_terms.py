"""Literal case-sensitive, longest-first term matching; never regex from users."""
import re
from collections import Counter

from app.system.model.terms import term_matches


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
