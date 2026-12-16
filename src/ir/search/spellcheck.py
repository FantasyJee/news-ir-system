"""基于 2-gram 重叠系数与 Levenshtein 编辑距离的零命中拼写校正建议（课程第 3 讲）。"""

from __future__ import annotations

from typing import Any

from ..index.inverted import InvertedIndex
from ..text.analyzer import normalize_for_phrase, tokenize

_WORD_BOUNDARY = "$"


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _padded_bigrams(text: str) -> set[str]:
    """带 ``$`` 词界的 2-gram 集合，与 2-gram 词典索引的建库口径一致。"""

    t = normalize_for_phrase(text)
    if not t:
        return set()
    padded = _WORD_BOUNDARY + t + _WORD_BOUNDARY
    return {padded[i : i + 2] for i in range(len(padded) - 1)}


def overlap_coefficient(a: str, b: str) -> float:
    ga, gb = _padded_bigrams(a), _padded_bigrams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def _recall_candidates(token: str, wildcard: Any) -> list[str]:
    """按带词界的 2-gram 倒排表召回候选词项，避免全词典线性扫描。"""

    if wildcard is None:
        return []
    ids: set[int] = set()
    for gram in _padded_bigrams(token):
        ids.update(wildcard.bigrams.get(gram, ()))
    terms = wildcard.terms
    return [terms[i] for i in ids if i < len(terms)]


def suggest_spelling(
    query: str,
    index: InvertedIndex,
    *,
    wildcard: Any | None = None,
    max_suggestions: int = 3,
) -> list[str]:
    tokens = tokenize(query)
    if not tokens:
        return []
    replacements: dict[str, str] = {}
    for token in tokens:
        if len(token) < 2 or index.df(token) > 0:
            continue
        short = len(token) <= 2
        min_overlap = 0.3 if short else 0.5
        max_dist = 1 if short else 2
        best: tuple[float, int, str] | None = None
        for candidate in _recall_candidates(token, wildcard):
            if abs(len(candidate) - len(token)) > 2:
                continue
            overlap = overlap_coefficient(token, candidate)
            if overlap < min_overlap:
                continue
            dist = levenshtein(token, candidate)
            if dist > max_dist:
                continue
            key = (overlap, -dist, candidate)
            if best is None or key > best:
                best = key
        if best is not None:
            replacements[token] = best[2]
    if not replacements:
        return []
    suggestions: list[str] = []
    for i, token in enumerate(tokens):
        if token in replacements:
            new_tokens = tokens[:i] + [replacements[token]] + tokens[i + 1 :]
            candidate = " ".join(new_tokens)
            if candidate not in suggestions:
                suggestions.append(candidate)
        if len(suggestions) >= max_suggestions:
            break
    return suggestions
