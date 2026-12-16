"""域加权 BM25F 与经典 TF-IDF VSM 余弦相似度评分器（课程第 6、9 讲）。"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from ..index.inverted import InvertedIndex

K1 = 1.5
B_TITLE = 0.5
B_BODY = 0.75
W_TITLE = 3.0
W_BODY = 1.0


@dataclass(slots=True)
class SearchHit:
    doc_id: int
    score: float
    matched_terms: list[str] = field(default_factory=list)


def idf(index: InvertedIndex, term: str) -> float:
    n = index.total_docs
    df = index.df(term)
    if n <= 0:
        return 0.0
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def _avgdl(index: InvertedIndex) -> tuple[float, float]:
    return max(index.avgdl_title, 1e-6), max(index.avgdl_body, 1e-6)


def bm25f_scores(
    index: InvertedIndex,
    terms: Sequence[str],
    *,
    allowed_docs: set[int] | None = None,
    matched_out: dict[int, list[str]] | None = None,
) -> dict[int, float]:
    avg_t, avg_b = _avgdl(index)
    title_lengths, body_lengths = index.doc_stats.title_len, index.doc_stats.body_len
    index_of = index.doc_stats.index_of
    scores: dict[int, float] = {}
    matched: dict[int, list[str]] = {}
    for term in dict.fromkeys(terms):
        if index.df(term) == 0:
            continue
        term_idf = idf(index, term)
        for p in index.postings(term):
            if allowed_docs is not None and p.doc_id not in allowed_docs:
                continue
            i = index_of(p.doc_id)
            if i is None:
                continue
            t_norm = (1 - B_TITLE) + B_TITLE * (float(title_lengths[i]) / avg_t)
            b_norm = (1 - B_BODY) + B_BODY * (float(body_lengths[i]) / avg_b)
            tf_weighted = W_TITLE * p.title_tf / max(t_norm, 1e-6) + W_BODY * p.body_tf / max(
                b_norm, 1e-6
            )
            contribution = term_idf * (tf_weighted * (K1 + 1)) / (tf_weighted + K1)
            scores[p.doc_id] = scores.get(p.doc_id, 0.0) + contribution
            matched.setdefault(p.doc_id, []).append(term)
    if matched_out is not None:
        matched_out.update(matched)
    return scores


def vsm_scores(
    index: InvertedIndex,
    terms: Sequence[str],
    *,
    allowed_docs: set[int] | None = None,
    matched_out: dict[int, list[str]] | None = None,
) -> dict[int, float]:
    unique_terms = list(dict.fromkeys(terms))
    query_tf: dict[str, int] = {}
    for t in unique_terms:
        query_tf[t] = query_tf.get(t, 0) + 1
    query_weights: dict[str, float] = {}
    for t, tf in query_tf.items():
        query_weights[t] = idf(index, t) * (1.0 + math.log(tf))
    q_norm = math.sqrt(sum(w * w for w in query_weights.values()))
    if q_norm <= 0:
        return {}

    dots: dict[int, float] = {}
    matched: dict[int, list[str]] = {}
    for term, q_weight in query_weights.items():
        if index.df(term) == 0:
            continue
        term_idf = idf(index, term)
        for p in index.postings(term):
            if allowed_docs is not None and p.doc_id not in allowed_docs:
                continue
            doc_weight = term_idf * (
                W_TITLE * (1.0 + math.log(p.title_tf)) if p.title_tf > 0 else 0.0
            ) + term_idf * (W_BODY * (1.0 + math.log(p.body_tf)) if p.body_tf > 0 else 0.0)
            dots[p.doc_id] = dots.get(p.doc_id, 0.0) + q_weight * doc_weight
            matched.setdefault(p.doc_id, []).append(term)
    if matched_out is not None:
        matched_out.update(matched)

    scores: dict[int, float] = {}
    for doc_id, dot in dots.items():
        row = index.doc_stats.row(doc_id)
        if row is None:
            continue
        doc_norm = float(row["vsm_norm"])
        if doc_norm <= 0:
            continue
        scores[doc_id] = dot / (q_norm * doc_norm)
    return scores


def top_k(scores: dict[int, float], k: int) -> list[tuple[int, float]]:
    if k <= 0:
        return []
    return heapq.nlargest(k, scores.items(), key=lambda x: x[1])


def champion_candidates(
    index: InvertedIndex,
    terms: Sequence[str],
    *,
    top_k: int = 500,
    df_threshold: int = 500,
) -> list[int] | None:
    """基于胜者表的高频词 Top-K 候选加速（命中不遗漏时返回 None 表示需全量）。"""

    best: list[int] | None = None
    for term in terms:
        if index.df(term) > df_threshold:
            champs = index.champion_ids(term)
            if champs:
                if best is None or len(champs) > len(best):
                    best = champs[:top_k]
    return best


def rank_hits(
    scores: dict[int, float],
    matched_terms: dict[int, list[str]] | None = None,
    *,
    ranked: bool = True,
) -> list[SearchHit]:
    ordered = sorted(scores.items(), key=lambda x: (-x[1], -x[0])) if ranked else scores.items()
    return [
        SearchHit(doc_id=d, score=float(s), matched_terms=(matched_terms or {}).get(d, []))
        for d, s in ordered
    ]
