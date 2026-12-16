"""相关搜索推荐：标题加权伪相关反馈 + 语义近邻短语 / 近期热点词兜底。"""

from __future__ import annotations

import heapq
import math
import time
import unicodedata
from collections import Counter
from functools import lru_cache
from threading import Lock
from typing import Any, Mapping, Sequence
from weakref import WeakKeyDictionary

from ..index.inverted import InvertedIndex
from ..text.analyzer import tokenize
from .scoring import idf

# 每个只读索引只保存最近一次窗口统计，切换快照后旧索引可自然释放。
_hot_cache: WeakKeyDictionary[InvertedIndex, tuple[int, int, tuple[str, ...]]] = WeakKeyDictionary()
_hot_lock = Lock()


def _normalize_query(q: str) -> str:
    return "".join(unicodedata.normalize("NFKC", q).lower().split())


@lru_cache(maxsize=2048)
def _feedback_terms(title: str, lead: str) -> tuple[tuple[str, float], ...]:
    """按内容复用分词结果，不缓存依赖索引版本的 DF 和查询排序。"""
    title_terms = set(tokenize(title))
    counts = Counter(tokenize(lead))
    counts.update(title_terms)
    # 标题突出主题；正文内重复词权重饱和，避免单篇高频词淹没多篇共现词。
    return tuple(
        (t, (2.0 if t in title_terms else 1.0) * (2.0 * tf / (1.0 + tf)))
        for t, tf in counts.items() if len(t) >= 2
    )


def _recent_hot_terms(
    index: InvertedIndex, repo: Any, baseline_ts: int, limit_days: int,
) -> tuple[str, ...]:
    with _hot_lock:
        cached = _hot_cache.get(index)
        if cached is not None and cached[:2] == (baseline_ts, limit_days):
            return cached[2]
        rows = repo.get_titles_since(baseline_ts - limit_days * 86400)
        counter: Counter[str] = Counter()
        for _, title in rows:
            counter.update(t for t in tokenize(title) if len(t) >= 2)
        top = tuple(heapq.nsmallest(40, counter, key=lambda t: (-counter[t], t)))
        _hot_cache[index] = baseline_ts, limit_days, top
        return top


def related_queries(
    index: InvertedIndex,
    repo: Any,
    query: str,
    top_doc_ids: Sequence[int],
    *,
    query_vector: Any | None = None,
    query_vector_factory: Any | None = None,
    phrase_store: Any | None = None,
    baseline_ts: int | None = None,
    window_days: int = 7,
    limit: int = 8,
    prefetched_rows: Mapping[int, Any] | None = None,
) -> list[str]:
    if limit <= 0:
        return []
    limit = min(8, limit)
    target = min(5, limit)
    excluded = set(tokenize(query)) | {_normalize_query(query)}
    candidates: list[str] = []

    def add(term: str) -> None:
        norm = _normalize_query(term)
        if len(norm) >= 2 and norm not in excluded and len(candidates) < limit:
            candidates.append(term.strip())
            excluded.add(norm)

    # 复用结果页取过的文档，仅获取 Top-15 缺失的正文，保留原始排名。
    ids = list(dict.fromkeys(top_doc_ids[:15]))
    rows = dict(prefetched_rows or {})
    missing = [doc_id for doc_id in ids if doc_id not in rows]
    if missing:
        rows.update((int(r["doc_id"]), r) for r in repo.get_article_texts(missing))
    scores: Counter[str] = Counter()
    for rank, doc_id in enumerate(ids):
        row = rows.get(doc_id)
        if row is None:
            continue
        rank_weight = 1.0 / math.log2(rank + 2)
        for term, weight in _feedback_terms(row["title"], row["body"][:400]):
            if term not in excluded:
                scores[term] += weight * rank_weight

    # 只推荐可检索的分词；截断的正文末尾常会产生词典外的残词。
    for term in list(scores):
        if not index.df(term):
            del scores[term]
        else:
            scores[term] *= math.log1p(idf(index, term))
    for term in heapq.nsmallest(limit, scores, key=lambda t: (-scores[t], t)):
        add(term)

    # 去重后仍然不足时才调用语义模型。
    if len(candidates) < target and phrase_store is not None:
        vector = query_vector
        if vector is None and query_vector_factory is not None:
            try:
                vector = query_vector_factory()
            except Exception:  # noqa: BLE001
                vector = None
        if vector is not None:
            try:
                for phrase, _ in phrase_store.nearest(vector, k=20):
                    add(phrase)
                    if len(candidates) == limit:
                        break
            except Exception:  # noqa: BLE001
                pass

    if len(candidates) < target:
        # 无热点基准时按分钟更新，避免每个未命中查询都重新对全库标题分词。
        baseline = int(baseline_ts) if baseline_ts is not None else int(time.time() // 60) * 60
        for term in _recent_hot_terms(index, repo, baseline, max(1, int(window_days))):
            add(term)
            if len(candidates) == limit:
                break
    return candidates
