"""统一检索门面：协调三种模式、三维排序、筛选、摘要、相关搜索与日志。"""

from __future__ import annotations

import time
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any

from ..config import Settings
from ..index.snapshot import EngineManager
from ..models import HotnessBreakdown, SearchFilters, SearchResultItem
from ..hotness.scorer import hotness_breakdown_from_row
from ..storage.repository import Repository
from ..text.analyzer import tokenize
from ..text.channel import CATEGORY_NAMES, SOURCE_NAMES
from .keyword import KeywordEngine
from .related import related_queries
from .semantic_search import SemanticEngine
from .runtime import Candidates, RecallCache, SentenceCache
from .scoring import SearchHit
from .snippet import make_snippet, semantic_candidates, title_highlight
from .spellcheck import suggest_spelling
from .wildcard_search import WildcardEngine

UTC8_OFFSET = "+08:00"
# 语义模式仅对首屏前若干条结果做逐句向量打分，避免整页编码拖慢响应
SEMANTIC_SNIPPET_ITEMS = 3


class SearchError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _parse_date(value: str, field_name: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise SearchError("INVALID_DATE_FORMAT", f"{field_name} 日期格式应为 YYYY-MM-DD") from exc


class SearchService:
    def __init__(self, repo: Repository, manager: EngineManager, settings: Settings, embedder: Any | None = None):
        self.repo = repo
        self.manager = manager
        self.settings = settings
        self.embedder = embedder
        self._recall = RecallCache()
        self._sentences = SentenceCache()

    # ------------------------------------------------------------------
    @property
    def snapshot(self):
        return self.manager.snapshot

    def _hotness_baseline_ts(self) -> int | None:
        value = self.repo.get_meta("hotness_time_baseline_at")
        if not value:
            return None
        try:
            return int(datetime.fromisoformat(value).timestamp())
        except ValueError:
            return None

    def _hotness_window_days(self) -> int:
        try:
            return max(1, int(self.repo.get_meta("hotness_window_days", "7") or 7))
        except (TypeError, ValueError):
            return 7

    def _filters(
        self,
        snapshot,
        *,
        source: str | None,
        date_from: str | None,
        date_to: str | None,
        category: str | None,
        social_only: bool,
    ) -> tuple[SearchFilters, set[int] | None]:
        filters = SearchFilters(
            sources=[s.strip() for s in source.split(",") if s.strip()] if source else None,
            date_from=date_from,
            date_to=date_to,
            category=category or None,
            social_only=bool(social_only),
        )
        # 日期合法性校验不依赖索引是否就绪，须无条件执行并稳定返回 400
        min_ts = max_ts = None
        tz = timezone(timedelta(hours=8))
        if filters.date_from:
            d = _parse_date(filters.date_from, "date_from")
            min_ts = int(datetime.combine(d.date(), dt_time.min, tzinfo=tz).timestamp())
        if filters.date_to:
            d = _parse_date(filters.date_to, "date_to")
            max_ts = int(datetime.combine(d.date(), dt_time(23, 59, 59), tzinfo=tz).timestamp())
        if min_ts is not None and max_ts is not None and min_ts > max_ts:
            raise SearchError("INVALID_DATE_RANGE", "起始日期不能晚于截止日期")

        if snapshot is None:
            return filters, set()
        source_indices: set[int] | None = None
        if filters.sources:
            source_indices = {
                i for i, sid in enumerate(SOURCE_NAMES) if sid in set(filters.sources or [])
            }
            if not source_indices:
                return filters, set()
        category_index = None
        if filters.category:
            if filters.category not in CATEGORY_NAMES:
                return filters, set()
            category_index = CATEGORY_NAMES.index(filters.category)
        filters_active = bool(
            filters.sources
            or filters.date_from
            or filters.date_to
            or filters.category
            or filters.social_only
        )
        if not filters_active:
            return filters, None
        mask = snapshot.inverted.doc_stats.filter_mask(
            source_indices=source_indices,
            category_index=category_index,
            social_only=filters.social_only,
            min_ts=min_ts,
            max_ts=max_ts,
        )
        allowed = set(snapshot.inverted.doc_stats.doc_ids[mask].tolist())
        return filters, allowed

    # ------------------------------------------------------------------
    def _retrieve(self, snapshot, q, mode, scorer, filters, allowed_docs) -> Candidates:
        key = (q, mode, scorer, tuple(sorted(filters.sources or [])),
               filters.date_from, filters.date_to, filters.category, filters.social_only,
               self.settings.semantic_min_score, self.settings.semantic_max_candidates)
        cached = self._recall.get(snapshot, key)
        if cached is not None:
            return cached
        if mode == "keyword":
            engine = KeywordEngine(snapshot.inverted, self.repo)
            result = engine.search(q, scorer=scorer, allowed_docs=allowed_docs, ranked=False)
        elif mode == "wildcard":
            engine = WildcardEngine(snapshot.inverted, snapshot.wildcard, self.repo)
            result = engine.search(q, allowed_docs=allowed_docs, ranked=False)
        else:
            engine = SemanticEngine(snapshot, self.repo, self.settings, self.embedder)
            result = engine.search(q, allowed_docs=allowed_docs)
            result["hits"] = [SearchHit(h["doc_id"], h["score"]) for h in result["hits"]]
        recall = Candidates(result["hits"], result["notices"], result.get("expanded_terms", []),
                            result.get("query_vector"))
        self._recall.put(snapshot, key, recall)
        return recall

    def _cluster_counts(self, rows):
        ids = {int(r["cluster_id"]) for r in rows.values() if r["cluster_id"] is not None}
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        return {int(r["cluster_id"]): int(r["source_count"]) for r in self.repo.db.query_all(
            f"SELECT cluster_id, source_count FROM event_clusters WHERE cluster_id IN ({placeholders})",
            tuple(ids),
        )}

    def search(
        self,
        query: str,
        *,
        mode: str = "keyword",
        sort: str = "relevance",
        scorer: str = "bm25f",
        page: int = 1,
        page_size: int = 10,
        source: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        category: str | None = None,
        social_only: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        q = (query or "").strip()
        if not q:
            raise SearchError("EMPTY_QUERY", "请输入检索关键词")
        if len(q) > self.settings.query_max_chars:
            raise SearchError(
                "QUERY_TOO_LONG", f"查询长度不能超过 {self.settings.query_max_chars} 个字符"
            )
        if mode not in {"keyword", "wildcard", "semantic"}:
            raise SearchError("INVALID_MODE", "检索模式必须为 keyword、wildcard 或 semantic")
        if sort not in {"relevance", "time", "hotness"}:
            raise SearchError("INVALID_SORT", "排序方式必须为 relevance、time 或 hotness")
        if scorer not in {"bm25f", "vsm"}:
            raise SearchError("INVALID_SCORER", "评分器必须为 bm25f 或 vsm")
        if page < 1:
            raise SearchError("INVALID_PAGE", "页码必须从 1 开始")
        if page_size < 1 or page_size > 50:
            raise SearchError("INVALID_PAGE_SIZE", "每页数量必须在 1–50 之间")
        if (page - 1) * page_size >= self.settings.page_max_hits:
            raise SearchError(
                "PAGE_DEPTH_EXCEEDED",
                f"最多只能翻阅前 {self.settings.page_max_hits} 条结果",
            )
        # 通配符语法校验须在空索引/空筛选短路径之前完成，保证稳定返回 400
        if mode == "wildcard":
            q = q.translate(str.maketrans("＊？", "*?"))
            if "*" not in q and "?" not in q:
                raise SearchError("INVALID_WILDCARD", "通配符查询必须包含 * 或 ? 通配符")
            from ..index.wildcard import has_valid_literal

            if not has_valid_literal(q):
                raise SearchError(
                    "INVALID_WILDCARD", "通配符查询必须至少包含 1 个有效非通配字符"
                )

        # 一个请求只捕获一次快照，热重载时筛选、召回和排序仍指向同一版本。
        snapshot = self.snapshot
        filters, allowed_docs = self._filters(
            snapshot,
            source=source,
            date_from=date_from,
            date_to=date_to,
            category=category,
            social_only=social_only,
        )
        notices: list[str] = []
        expanded_terms: list[str] = []
        hits: list[Any] = []
        semantic_query_vector: Any | None = None

        if snapshot is None:
            notices.append("索引尚未构建，请先运行 uv run ir build-index。")
            total = 0
        else:
            if allowed_docs is not None and not allowed_docs:
                notices.append("当前筛选条件下没有匹配结果。")
                total = 0
            else:
                recall = self._retrieve(snapshot, q, mode, scorer, filters, allowed_docs)
                notices.extend(recall.notices)
                expanded_terms = list(recall.expanded)
                total = len(recall.hits)
                semantic_query_vector = recall.vector
                hits = recall.ordered(snapshot.inverted, sort, self.settings.page_max_hits)
            if (
                total == 0
                and allowed_docs is not None
                and not any("筛选条件" in n for n in notices)
            ):
                notices.append("当前筛选条件下没有匹配结果。")
            if (
                total == 0
                and mode != "wildcard"
                and not any("停用词" in n for n in notices)
                and not any("未找到" in n for n in notices)
            ):
                notices.append("未找到匹配的新闻，请尝试更换关键词。")

        max_accessible = min(total, self.settings.page_max_hits)
        start = (page - 1) * page_size
        end = min(start + page_size, max_accessible)
        page_hits = hits[start:end] if start < max_accessible else []

        # ---- 组装结果条目 ----
        page_ids = [h.doc_id for h in page_hits]
        rows = {int(r["doc_id"]): r for r in self.repo.get_articles_by_ids(page_ids)} if page_ids else {}
        cluster_info = self._cluster_counts(rows)
        semantic_mode = mode == "semantic"
        query_terms = list(dict.fromkeys(tokenize(q))) if semantic_mode else []
        semantic_scorer = None
        if semantic_mode and semantic_query_vector is not None and self.embedder is not None:
            sentences = [
                sentence for doc_id in page_ids[:SEMANTIC_SNIPPET_ITEMS] if doc_id in rows
                for sentence in semantic_candidates(rows[doc_id]["body"] or "", query_terms)
            ]
            if sentences:
                try:
                    semantic_scorer = self._sentences.scorer(
                        self.embedder, semantic_query_vector, sentences
                    )
                except Exception:  # 摘要选句失败仍保留语义召回，按词项抽取片段
                    pass

        items: list[SearchResultItem] = []
        for rank, h in enumerate(page_hits):
            row = rows.get(h.doc_id)
            if row is None:
                continue
            # 纯否定查询没有正向命中，不应把 NOT 和排除词重新用于高亮。
            highlight_terms = h.matched_terms or query_terms
            title_hit = any(t.lower() in row["title"].lower() for t in highlight_terms)
            snippet = make_snippet(
                row["title"],
                row["body"],
                highlight_terms,
                mode="semantic" if semantic_mode else "keyword",
                title_hit=title_hit,
                # 语义选句需要逐句编码，仅对首屏前几条启用以控制响应延迟
                semantic_scorer=semantic_scorer if rank < SEMANTIC_SNIPPET_ITEMS else None,
            )
            items.append(
                SearchResultItem(
                    doc_id=int(row["doc_id"]),
                    title=row["title"],
                    title_highlight=title_highlight(row["title"], highlight_terms),
                    snippet=snippet,
                    source_id=row["source_id"],
                    source_name=row["source_name"],
                    category=row["category"] or "综合",
                    is_social=bool(row["is_social"]),
                    published_at=row["published_at"],
                    published_at_estimated=bool(row["published_at_estimated"]),
                    hotness_score=float(row["hotness_score"]),
                    relevance_score=float(getattr(h, "score", 0.0)),
                    url=row["url"],
                    cluster_source_count=(
                        cluster_info.get(int(row["cluster_id"]), 1)
                        if row["cluster_id"] is not None
                        else 1
                    ),
                    matched_terms=list(getattr(h, "matched_terms", []))[:10],
                ).model_dump()
            )

        # ---- 相关搜索与拼写建议 ----
        related: list[str] = []
        did_you_mean: list[str] = []
        if snapshot is not None:
            def _lazy_query_vector() -> Any | None:
                if snapshot.vectors is None or len(snapshot.vectors) == 0 or self.embedder is None:
                    return None
                try:
                    return self.embedder.encode([q], is_query=True)[0]
                except Exception:  # noqa: BLE001
                    return None

            related = related_queries(
                snapshot.inverted,
                self.repo,
                q,
                [h.doc_id for h in hits[:15]] if total > 0 else [],
                query_vector=semantic_query_vector,
                # 语义模式复用已编码的查询向量，其余模式仅在需要兜底时才懒编码
                query_vector_factory=None if semantic_mode else _lazy_query_vector,
                phrase_store=snapshot.phrases,
                prefetched_rows=rows,
                baseline_ts=self._hotness_baseline_ts(),
                window_days=self._hotness_window_days(),
            )
            if total > 0:
                self.repo.log_query(q.lower(), total)
                hot_word = q.lower()
                if len(hot_word) <= 20 and snapshot.trie is not None:
                    try:
                        snapshot.trie.add_hot_word(hot_word, 1.0)
                    except Exception:  # noqa: BLE001
                        pass
            elif mode == "keyword":
                did_you_mean = suggest_spelling(
                    q, snapshot.inverted, wildcard=snapshot.wildcard
                )

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "query": q,
            "mode": mode,
            "sort": sort,
            "total": total,
            "max_accessible": max_accessible,
            "page": page,
            "page_size": page_size,
            "elapsed_ms": elapsed_ms,
            "notices": notices,
            "expanded_terms": expanded_terms,
            "did_you_mean": did_you_mean,
            "related_queries": related,
            "items": items,
            "filters": filters,
        }

    # ------------------------------------------------------------------
    def suggest(self, prefix: str, limit: int = 8) -> dict[str, Any]:
        started = time.perf_counter()
        prefix = (prefix or "").strip()
        suggestions: list[dict[str, str]] = []
        snapshot = self.snapshot
        if prefix and snapshot is not None:
            if snapshot.trie is not None:
                for text, source in snapshot.trie.suggest(prefix, limit=limit):
                    suggestions.append({"text": text, "source": source})
            else:
                for term in snapshot.inverted.match_prefix(prefix, limit=limit):
                    suggestions.append({"text": term, "source": "corpus_term"})
        return {
            "query": prefix,
            "suggestions": suggestions[:10],
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    def similar(self, doc_id: int, limit: int = 5) -> dict[str, Any]:
        started = time.perf_counter()
        snapshot = self.snapshot
        if snapshot is None:
            return {
                "doc_id": doc_id,
                "min_similarity": self.settings.similar_min_score,
                "notice": "索引尚未构建，无法查找相似新闻。",
                "items": [],
                "elapsed_ms": 0.0,
            }
        engine = SemanticEngine(snapshot, self.repo, self.settings, self.embedder)
        result = engine.similar(doc_id, limit=limit)
        candidates = result.pop("candidates", [])
        rows = {int(r["doc_id"]): r for r in self.repo.get_articles_by_ids([c["doc_id"] for c in candidates])} if candidates else {}
        cluster_info = self._cluster_counts(rows)
        base_row = self.repo.get_article(doc_id)
        base_terms = set(tokenize(base_row["title"])) if base_row is not None else set()
        items: list[SearchResultItem] = []
        for c in candidates:
            row = rows.get(c["doc_id"])
            if row is None:
                continue
            # 仅高亮与基准新闻共有的标题词，无共有词时退化为纯文本标题
            terms = [t for t in tokenize(row["title"]) if t in base_terms]
            items.append(
                SearchResultItem(
                    doc_id=int(row["doc_id"]),
                    title=row["title"],
                    title_highlight=title_highlight(row["title"], terms),
                    snippet=make_snippet(row["title"], row["body"], terms, title_hit=True),
                    source_id=row["source_id"],
                    source_name=row["source_name"],
                    category=row["category"] or "综合",
                    is_social=bool(row["is_social"]),
                    published_at=row["published_at"],
                    published_at_estimated=bool(row["published_at_estimated"]),
                    hotness_score=float(row["hotness_score"]),
                    relevance_score=float(c["score"]),
                    url=row["url"],
                    cluster_source_count=cluster_info.get(row["cluster_id"], 1),
                    matched_terms=[],
                ).model_dump()
            )
        return {
            "doc_id": doc_id,
            "min_similarity": result["min_similarity"],
            "notice": result.get("notice"),
            "items": items,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    # ------------------------------------------------------------------
    def article_detail(self, doc_id: int) -> dict[str, Any] | None:
        row = self.repo.get_article(doc_id)
        if row is None:
            return None
        self.repo.increment_clicks(doc_id)
        cluster = self.repo.get_cluster_for_doc(doc_id)
        return {
            "doc_id": int(row["doc_id"]),
            "title": row["title"],
            "body": row["body"],
            "source_id": row["source_id"],
            "source_name": row["source_name"],
            "category": row["category"] or "综合",
            "is_social": bool(row["is_social"]),
            "published_at": row["published_at"],
            "published_at_estimated": bool(row["published_at_estimated"]),
            "url": row["url"],
            "hotness_score": float(row["hotness_score"]),
            "hotness_breakdown": HotnessBreakdown(**hotness_breakdown_from_row(row)).model_dump(),
            "cluster_source_count": int(cluster["source_count"]) if cluster else 1,
            "llm_configured": self.settings.llm_configured,
            "quick_questions": [
                "这篇新闻的主要事实是什么？",
                "请用三句话概括这篇新闻的要点。",
                "新闻中提到了哪些关键人物或机构？",
                "这篇新闻发生的时间和地点是什么？",
            ],
        }
