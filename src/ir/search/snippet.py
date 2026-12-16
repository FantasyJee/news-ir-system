"""按匹配词覆盖率或语义选句抽取摘要，安全高亮原文。"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from collections import Counter, deque
from functools import lru_cache
from typing import Callable, Sequence

from ..text.analyzer import tokenize

MIN_LEN = 120
MAX_LEN = 180
SEMANTIC_MAX_SENTENCES = 2
_SEMANTIC_TEXT_LEN = 128
_BOUNDARY = re.compile(r"[。！？；!?;\n]")
_SENTENCE = re.compile(r"[^。！？；!?;\n]+[。！？；!?;]?")
_TRAILING = tuple("。，、；：,.;:！？!?")
# 两端各预留一个省略号，裁剪必须保留命中的原文。
_WIDTH = MAX_LEN - 2


@lru_cache(maxsize=256)
def _pattern(terms: tuple[str, ...]) -> re.Pattern[str] | None:
    """索引用 NFKC 归一化，原文全角英文与数字也应命中，保留其原始字形和偏移。"""
    words = {unicodedata.normalize("NFKC", t).strip().lower() for t in terms if t}
    words.discard("")
    if not words:
        return None

    def literal(word: str) -> str:
        return "".join(
            f"[{ch}{chr(ord(ch) + 0xFEE0)}]"
            if ch.isascii() and ch.isalnum() else re.escape(ch)
            for ch in word
        )

    return re.compile("|".join(literal(w) for w in sorted(words, key=lambda s: (-len(s), s))), re.I)


def title_highlight(title: str, terms: Sequence[str]) -> str:
    # 在原文定位，逐段转义后再拼入固定标记，避免对转义产生的 &amp; 等实体二次匹配。
    text = title or ""
    pattern = _pattern(tuple(terms))
    if pattern is None:
        return html.escape(text, quote=True)
    out: list[str] = []
    pos = 0
    for match in pattern.finditer(text):
        out.append(html.escape(text[pos:match.start()], quote=True))
        out.append("<mark>" + html.escape(match[0], quote=True) + "</mark>")
        pos = match.end()
    out.append(html.escape(text[pos:], quote=True))
    return "".join(out)


def _best_match(text: str, pattern: re.Pattern[str] | None, width: int) -> tuple[int, int, int]:
    """滑动窗口最大化不同命中词数；覆盖相同时选择更紧凑、位置更靠前的片段。"""
    if pattern is None:
        return 0, 0, 0
    if "|" not in pattern.pattern:
        match = pattern.search(text)
        if match is None:
            return 0, 0, 0
        return match.start(), min(match.end(), match.start() + width), 1
    hits: deque[tuple[int, str]] = deque()
    counts: Counter[str] = Counter()
    best = (0, 0, 0)
    best_score = (0, 0, 0)
    chars = 0
    for match in pattern.finditer(text):
        word = unicodedata.normalize("NFKC", match[0]).lower()
        hits.append((match.start(), word))
        if not counts[word]:
            chars += len(word)
        counts[word] += 1
        end = match.end()
        while len(hits) > 1 and (end - hits[0][0] > width or counts[hits[0][1]] > 1):
            _, old = hits.popleft()
            counts[old] -= 1
            if not counts[old]:
                chars -= len(old)
                del counts[old]
        start = hits[0][0]
        score = (len(counts), chars, start - end)
        if score > best_score:
            best_score = score
            best = start, min(end, start + width), len(counts)
    return best


def _extract(body: str, first: int, last: int) -> str:
    """先确保锚点 [first,last) 完整可见，再就近对齐句界。"""
    if len(body) <= MAX_LEN:
        return body
    left = max(0, last - _WIDTH)
    right = min(first, len(body) - _WIDTH)
    target = max(left, min(right, (first + last - _WIDTH) // 2))
    starts = [m.end() for m in _BOUNDARY.finditer(body, max(0, left - 1), right)]
    if not left:
        starts.append(0)
    start = min(starts, key=lambda x: abs(x - target), default=target)
    end = start + _WIDTH
    if end < len(body):
        boundaries = _BOUNDARY.finditer(body, max(start + MIN_LEN, last) - 1, end)
        end = max((m.end() for m in boundaries), default=end)
    excerpt = body[start:end].strip()
    if start > 0:
        excerpt = "…" + excerpt
    if end < len(body) and not excerpt.endswith("…"):
        if len(excerpt) > MIN_LEN and excerpt.endswith(_TRAILING):
            excerpt = excerpt[:-1]
        excerpt += "…"
    return excerpt


def _semantic_spans(body: str, terms: Sequence[str]) -> list[tuple[int, int]]:
    """保留原始偏移，按词项覆盖和信息量预选；无字面命中时保留导语和主题句。"""
    pattern = _pattern(tuple(terms))
    ranked = []
    for sentence in _SENTENCE.finditer(body):
        text = sentence[0].strip()
        if not text:
            continue
        offset = sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
        first, last, count = _best_match(text, pattern, _SEMANTIC_TEXT_LEN)
        start = max(0, min(len(text) - _SEMANTIC_TEXT_LEN, (first + last - _SEMANTIC_TEXT_LEN) // 2))
        end = min(start + _SEMANTIC_TEXT_LEN, len(text))
        # 信息量适度饱和，避免总是选择很长的列表句。
        richness = min(40, len(set(text[start:end])))
        ranked.append((count, richness, offset + start, offset + end))
    if not ranked:
        return []
    ranked.sort(key=lambda s: (-s[0], -s[1], s[2]))
    spans = ranked[:SEMANTIC_MAX_SENTENCES]
    if ranked[0][0] == 0 and len(ranked) > 1:
        lead = min(ranked, key=lambda s: s[2])
        if lead not in spans:
            spans[-1] = lead
    return sorted((start, end) for _, _, start, end in spans)


def semantic_candidates(body: str, terms: Sequence[str]) -> list[str]:
    """服务层可一次编码多个结果的候选句，与 make_snippet 使用同一组原文偏移。"""
    if len(body) <= MAX_LEN:
        return []
    return [body[a:b] for a, b in _semantic_spans(body, terms)]


def make_snippet(
    title: str,
    body: str,
    terms: Sequence[str],
    *,
    mode: str = "keyword",
    title_hit: bool = True,
    semantic_scorer: Callable[[list[str]], Sequence[float]] | None = None,
) -> str:
    """优先覆盖多个命中词，只有标题命中或无法定位时使用首段。"""
    body = body or ""
    if not body.strip():
        return ""
    if len(body) <= MAX_LEN:
        return title_highlight(body.strip(), terms)

    anchor = None
    if mode == "semantic" and semantic_scorer is not None:
        spans = _semantic_spans(body, terms)
        if spans:
            try:
                scores = [float(v) for v in semantic_scorer([body[a:b] for a, b in spans])]
                if len(scores) == len(spans) and all(map(math.isfinite, scores)):
                    anchor = spans[max(range(len(scores)), key=scores.__getitem__)]
            except Exception:  # noqa: BLE001 - 编码失败时按原文命中位置抽取
                pass
    if anchor is None:
        first, last, _ = _best_match(body, _pattern(tuple(terms)), _WIDTH)
        anchor = first, last
    return title_highlight(_extract(body, *anchor), terms)


def matched_terms_in_text(text: str, terms: Sequence[str]) -> bool:
    pattern = _pattern(tuple(terms))
    return pattern is not None and pattern.search(text or "") is not None


def keyword_terms_for_snippet(query: str) -> list[str]:
    return tokenize(query)
