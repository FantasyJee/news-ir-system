"""本地离线语义检索与跨源优先相似新闻查找（课程第 7 讲）。"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Any, Callable

import numpy as np

from ..config import Settings
from ..index.snapshot import SearchEngineSnapshot
from ..text.analyzer import char_bigrams, tokenize


@lru_cache(maxsize=8192)
def _title_terms(title: str) -> frozenset[str]:
    # 相同标题常同时出现在多篇相似新闻的候选池中。仅缓存不可变词集，不持有索引。
    return frozenset(tokenize(title))


def title_overlap(a: str, b: str) -> float:
    ta, tb = _title_terms(a), _title_terms(b)
    if not ta or not tb:
        return 0.0
    common = len(ta & tb)
    return common / (len(ta) + len(tb) - common)


class SemanticEngine:
    def __init__(
        self,
        snapshot: SearchEngineSnapshot,
        repo: Any,
        settings: Settings,
        embedder: Any | None = None,
        query_encoder: Callable[[str], np.ndarray] | None = None,
    ):
        self.snapshot = snapshot
        self.repo = repo
        self.settings = settings
        self.embedder = embedder
        self.query_encoder = query_encoder

    @property
    def available(self) -> bool:
        return self.snapshot.vectors is not None and len(self.snapshot.vectors) > 0

    def _encode_query(self, query: str) -> np.ndarray | None:
        if self.query_encoder is not None:
            return self.query_encoder(query)
        if self.embedder is None:
            return None
        try:
            return self.embedder.encode([query], is_query=True)[0]
        except Exception:  # noqa: BLE001
            return None

    def _allowed_rows(self, allowed_docs: set[int] | None) -> np.ndarray | None:
        if allowed_docs is None or self.snapshot.vectors is None:
            return None
        ids = np.fromiter(allowed_docs, dtype=np.int64, count=len(allowed_docs))
        return np.isin(self.snapshot.vectors.doc_ids, ids)

    def _rerank(self, query: str, results: list[tuple[int, float]]) -> list[tuple[int, float]]:
        """语义阈值、召回数量不变。对前十条按标题与导语的字面证据做轻量重排。"""
        if len(results) < 2:
            return results
        grams = char_bigrams(query)
        if not grams:
            return results
        head = results[:10]
        rows = self.repo.get_article_texts([doc_id for doc_id, _ in head])
        evidence = {}
        for row in rows:
            # 字符二元组能跨越中文分词边界。各字段计算覆盖率，重复堆词不加分。
            title = char_bigrams(row["title"])
            lead = char_bigrams((row["body"] or "")[:256])
            evidence[row["doc_id"]] = (
                0.4 * len(grams & title) + 0.6 * len(grams & lead)
            ) / len(grams)
        revised = [(d, s + 0.1 * max(0.0, 1 - s) * evidence.get(d, 0.0)) for d, s in head]
        revised.sort(key=lambda x: -x[1])
        return revised + results[len(head):]

    def search(self, query: str, *, allowed_docs: set[int] | None = None) -> dict[str, Any]:
        notices: list[str] = []
        if not self.available:
            notices.append("语义索引暂不可用，请先构建含本地句向量的索引。")
            return {"hits": [], "notices": notices, "total": 0, "scores": {}, "query_vector": None}
        q = self._encode_query(query)
        if q is None:
            notices.append("本地语义模型不可用，暂时无法执行语义检索。")
            return {"hits": [], "notices": notices, "total": 0, "scores": {}, "query_vector": None}
        results = self.snapshot.vectors.search(
            q,
            top_k=self.settings.semantic_max_candidates,
            min_score=self.settings.semantic_min_score,
            allowed_rows=self._allowed_rows(allowed_docs),
        )
        if not results:
            notices.append("未找到达到最低语义相似度阈值的新闻，请尝试换一种说法。")
        results = self._rerank(query, results)
        hits = [{"doc_id": d, "score": s} for d, s in results]
        return {
            "hits": hits,
            "notices": notices,
            "total": len(hits),
            "scores": {d: s for d, s in results},
            # 复用给相关搜索与语义摘要选句，避免重复编码
            "query_vector": q,
        }

    # ------------------------------------------------------------------
    # 相似新闻
    # ------------------------------------------------------------------
    def similar(self, doc_id: int, limit: int = 5) -> dict[str, Any]:
        started = time.perf_counter()
        notices: list[str] = []
        min_score = self.settings.similar_min_score
        base = self.repo.get_article(doc_id)
        if base is None:
            return {
                "doc_id": doc_id,
                "min_similarity": min_score,
                "notice": "基准新闻不存在",
                "items": [],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        if not self.available or self.snapshot.vectors is None:
            notices.append("语义索引暂不可用，无法查找相似新闻。")
            return {
                "doc_id": doc_id,
                "min_similarity": min_score,
                "notice": notices[0],
                "items": [],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        base_vec = self.snapshot.vectors.vector_of(doc_id)
        if base_vec is None:
            notices.append("该新闻尚未生成句向量，无法查找相似新闻。")
            return {
                "doc_id": doc_id,
                "min_similarity": min_score,
                "notice": notices[0],
                "items": [],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }

        # Jaccard 至多为 1。即使标题完全相同也达不到阈值的候选无需取标题。
        neighbors = self.snapshot.vectors.search(
            base_vec,
            top_k=max(50, self.settings.semantic_max_candidates),
            min_score=(min_score - 0.2) / 0.8 - 1e-7,
        )
        cosine_by_doc = {d: cos for d, cos in neighbors if d != doc_id}
        candidates: list[dict[str, Any]] = []
        if cosine_by_doc:
            # 仅最后入选的几篇新闻需要加载完整正文，留给服务层统一读取。
            for row in self.repo.get_title_sources(list(cosine_by_doc)):
                d = int(row["doc_id"])
                cos = cosine_by_doc[d]
                overlap = title_overlap(base["title"], row["title"])
                combined = 0.8 * cos + 0.2 * overlap
                # 阈值作用于 0.8*余弦 + 0.2*标题重叠 的综合得分
                if combined < min_score:
                    continue
                candidates.append(
                    {
                        "doc_id": d,
                        "cosine": cos,
                        "score": combined,
                        "source_id": row["source_id"],
                    }
                )

        candidates.sort(key=lambda c: (-c["score"], c["doc_id"]))
        selected: list[dict[str, Any]] = []
        used_sources = {base["source_id"]}
        pool = candidates
        while pool and len(selected) < limit:
            top_score = pool[0]["score"]
            pick_index = 0
            for i, c in enumerate(pool):
                if top_score - c["score"] >= 0.05:
                    break
                if c["source_id"] not in used_sources:
                    pick_index = i
                    break
            pick = pool.pop(pick_index)
            selected.append(pick)
            used_sources.add(pick["source_id"])

        if len(selected) < 3:
            notice = "暂无更多高度相似报道"
        else:
            notice = None
        return {
            "doc_id": doc_id,
            "min_similarity": min_score,
            "notice": notice,
            "candidates": selected,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }
