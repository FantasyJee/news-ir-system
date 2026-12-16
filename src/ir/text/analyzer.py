"""中文文本预处理与分词分析器。

流程：NFKC 归一化 -> 英文小写 -> HTML 与控制字符清洗 -> jieba3 精确分词 ->
精简停用词过滤 -> 标题/正文域词项与位置提取。
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import jieba3

_STOPWORDS_PATH = Path(__file__).with_name("stopwords.txt")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TOKEN_CLEAN_RE = re.compile(r"^[^\w\u4e00-\u9fff]+|[^\w\u4e00-\u9fff]+$")
_VALID_TOKEN_RE = re.compile(r"^[\w\u4e00-\u9fff][\w\u4e00-\u9fff\-]*$")
_PUNCT_BOUNDARY_RE = re.compile(r"[，。！？；：、,.!?;:\s]")


@lru_cache(maxsize=1)
def load_stopwords() -> frozenset[str]:
    if not _STOPWORDS_PATH.exists():
        return frozenset()
    words = set()
    for line in _STOPWORDS_PATH.read_text(encoding="utf-8").splitlines():
        w = line.strip()
        if w:
            words.add(w)
    return frozenset(words)


def normalize_text(text: str) -> str:
    """NFKC 归一化、HTML 反转义、英文小写与空白压缩。"""

    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = html.unescape(text)
    text = text.replace("\u3000", " ")
    text = _CONTROL_RE.sub(" ", text)
    text = text.lower()
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def normalize_for_phrase(text: str) -> str:
    """短语二次核对用：归一化并去除全部空白与常见标点。"""

    t = normalize_text(text)
    return re.sub(r"[\s，。！？；：、,.!?;:\"'“”‘’（）()【】\[\]《》<>—\-]", "", t)


def _clean_token(token: str) -> str | None:
    tok = unicodedata.normalize("NFKC", token).strip()
    tok = _TOKEN_CLEAN_RE.sub("", tok)
    if not tok:
        return None
    if not _VALID_TOKEN_RE.match(tok):
        return None
    tok = tok.lower()
    if tok.isdigit():
        return None
    if len(tok) == 1 and tok.isascii() and tok.isalpha():
        return None
    return tok


@lru_cache(maxsize=1)
def _segmenter() -> "jieba3.jieba3":
    return jieba3.jieba3(model="base", use_hmm=True)


def raw_tokens(text: str, drop_stopwords: bool = True) -> list[str]:
    """分词并过滤，保留词项顺序。"""

    normalized = normalize_text(text)
    if not normalized:
        return []
    stopwords = load_stopwords()
    out: list[str] = []
    for token in _segmenter().cut_text(normalized):
        tok = _clean_token(token)
        if tok is None:
            continue
        if drop_stopwords and tok in stopwords:
            continue
        out.append(tok)
    return out


def tokenize(text: str, drop_stopwords: bool = True) -> list[str]:
    return raw_tokens(text, drop_stopwords=drop_stopwords)


def term_positions(text: str) -> dict[str, list[int]]:
    """返回词项 -> 在过滤后词序列中的位置列表。"""

    toks = raw_tokens(text, drop_stopwords=True)
    pos: dict[str, list[int]] = {}
    for i, t in enumerate(toks):
        pos.setdefault(t, []).append(i)
    return pos


@dataclass
class DocumentAnalysis:
    title_terms: list[str] = field(default_factory=list)
    body_terms: list[str] = field(default_factory=list)
    title_positions: dict[str, list[int]] = field(default_factory=dict)
    body_positions: dict[str, list[int]] = field(default_factory=dict)

    @property
    def title_len(self) -> int:
        return len(self.title_terms)

    @property
    def body_len(self) -> int:
        return len(self.body_terms)


def analyze_document(title: str, body: str) -> DocumentAnalysis:
    title_terms = raw_tokens(title, drop_stopwords=True)
    body_terms = raw_tokens(body, drop_stopwords=True)
    tp: dict[str, list[int]] = {}
    for i, t in enumerate(title_terms):
        tp.setdefault(t, []).append(i)
    bp: dict[str, list[int]] = {}
    for i, t in enumerate(body_terms):
        bp.setdefault(t, []).append(i)
    return DocumentAnalysis(
        title_terms=title_terms,
        body_terms=body_terms,
        title_positions=tp,
        body_positions=bp,
    )


def split_sentences(text: str) -> list[str]:
    """按中文句末标点切分句子，保留标点。"""

    if not text:
        return []
    parts = re.split(r"(?<=[。！？；!?;])\s*", text)
    return [p.strip() for p in parts if p and p.strip()]


def is_punctuation_only(text: str) -> bool:
    return bool(text) and all(_PUNCT_BOUNDARY_RE.match(ch) or not ch.strip() for ch in text)


def contains_phrase(haystack: str, phrase: str) -> bool:
    """在原文（去空白与标点）中做短语二次核对。"""

    h = normalize_for_phrase(haystack)
    p = normalize_for_phrase(phrase)
    if not p:
        return False
    return p in h


def char_bigrams(text: str) -> set[str]:
    t = normalize_for_phrase(text)
    if len(t) < 2:
        return {t} if t else set()
    return {t[i : i + 2] for i in range(len(t) - 1)}
