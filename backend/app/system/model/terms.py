"""Literal matching for terms passed to model prompts."""
import re


def term_matches(text, terms):
    if not terms: return []
    alternatives = []
    for term in sorted(set(terms), key=len, reverse=True):
        left = r'(?<![A-Za-z0-9_])' if term[0].isascii() and (term[0].isalnum() or term[0]=='_') else ''
        right = r'(?![A-Za-z0-9_])' if term[-1].isascii() and (term[-1].isalnum() or term[-1]=='_') else ''
        alternatives.append(left+re.escape(term)+right)
    return re.findall('|'.join(alternatives),text)
