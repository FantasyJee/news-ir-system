"""统一运行时业务模型与 HTTP 接口 Schema。

字段定义严格对应 specs/001-news-ir-system/data-model.md 与 contracts/http-api.yaml。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# 业务基础模型
# ---------------------------------------------------------------------------
class SearchFilters(BaseModel):
    """四维组合筛选条件（后端真实生效）。"""

    sources: list[str] | None = None
    date_from: str | None = None
    date_to: str | None = None
    category: str | None = None
    social_only: bool = False


class HotnessBreakdown(BaseModel):
    """五维自主热度解释。"""

    cross_source: float = 0.0
    freshness: float = 0.0
    burstiness: float = 0.0
    raw_interaction: float | None = None
    local_interaction: float = 0.0
    raw_interaction_applied: bool = False
    local_refresh_note: str = "本地点击与问答计数将在下次热度重算或增量更新后生效"


class SearchResultItem(BaseModel):
    """全模式与相似新闻统一新闻条目。"""

    doc_id: int
    title: str
    title_highlight: str
    snippet: str
    source_id: str
    source_name: str
    category: str
    is_social: bool
    published_at: str
    published_at_estimated: bool
    hotness_score: float
    relevance_score: float
    url: str
    cluster_source_count: int = 1
    matched_terms: list[str] = Field(default_factory=list)


class ReferenceDocument(BaseModel):
    """统一大模型问答参考文档。"""

    ref_index: int
    doc_id: int
    title: str
    source_name: str
    published_at: str
    url: str
    body: str


class SearchResponse(BaseModel):
    query: str
    mode: Literal["keyword", "wildcard", "semantic"]
    sort: Literal["relevance", "time", "hotness"]
    total: int
    max_accessible: int
    page: int
    page_size: int
    elapsed_ms: float
    notices: list[str] = Field(default_factory=list)
    expanded_terms: list[str] = Field(default_factory=list)
    did_you_mean: list[str] = Field(default_factory=list)
    related_queries: list[str] = Field(default_factory=list)
    items: list[SearchResultItem] = Field(default_factory=list)


class HotSocialItem(BaseModel):
    rank: int
    doc_id: int
    title: str
    summary: str
    source_id: str
    source_name: str
    published_at: str
    hotness_score: float
    hotness_breakdown: HotnessBreakdown
    cluster_source_count: int
    cluster_doc_count: int


class HotSocialResponse(BaseModel):
    updated_at: str
    time_baseline_mode: Literal["realtime", "corpus_latest"]
    time_baseline_at: str
    window_days: int
    items: list[HotSocialItem] = Field(default_factory=list)


class ArticleDetail(BaseModel):
    doc_id: int
    title: str
    body: str
    source_id: str
    source_name: str
    category: str
    is_social: bool
    published_at: str
    published_at_estimated: bool
    url: str
    hotness_score: float
    hotness_breakdown: HotnessBreakdown
    cluster_source_count: int = 1
    llm_configured: bool = False
    quick_questions: list[str] = Field(default_factory=list)


class QAHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class QARequest(BaseModel):
    session_id: str | None = None
    mode: Literal["single", "multi_rag"] = "single"
    reference_doc_ids: list[int] = Field(min_length=1, max_length=10)
    question: str = Field(min_length=1, max_length=500)
    history: list[QAHistoryMessage] | None = None
    stream: bool = True


class QAReference(BaseModel):
    ref_index: int
    doc_id: int
    title: str
    source_name: str
    url: str
    published_at: str = ""
    excerpt: str = ""


class QAResponse(BaseModel):
    session_id: str
    answer: str
    references: list[QAReference] = Field(default_factory=list)
    citations: list[int] = Field(default_factory=list)
    context_truncated: bool = False
    context_notice: str | None = None
    elapsed_ms: float = 0.0


class SuggestItem(BaseModel):
    text: str
    source: Literal["corpus_term", "title_phrase", "history", "memory_hot"]


class SuggestResponse(BaseModel):
    query: str
    suggestions: list[SuggestItem] = Field(default_factory=list)
    elapsed_ms: float = 0.0


class SimilarResponse(BaseModel):
    doc_id: int
    min_similarity: float
    notice: str | None = None
    items: list[SearchResultItem] = Field(default_factory=list)
    elapsed_ms: float = 0.0


class ErrorResponse(BaseModel):
    code: str
    message: str


class SiteCount(BaseModel):
    source_id: str
    source_name: str
    count: int
    last_crawled_at: str | None = None
    last_status: Literal["idle", "ok", "partial", "circuit_open", "failed"] = "idle"
    consecutive_failures: int = 0


class AcceptanceStatus(BaseModel):
    meets_min_sites: bool
    meets_min_articles: bool
    meets_time_valid_rate: bool
    all_passed: bool


class HotnessBaselineInfo(BaseModel):
    mode: Literal["realtime", "corpus_latest"] = "realtime"
    baseline_at: str | None = None
    window_days: int = 7
    updated_at: str | None = None


class IngestionRunSummary(BaseModel):
    run_id: int
    run_type: Literal["full_crawl", "incremental", "reindex"]
    status: Literal["running", "completed", "partial", "failed", "skipped_locked"]
    started_at: str
    finished_at: str | None = None
    duration_sec: float | None = None
    fetched_count: int = 0
    inserted_count: int = 0
    duplicate_count: int = 0
    failed_count: int = 0
    index_version: str | None = None
    notes: str | None = None


class SystemStatus(BaseModel):
    total_articles: int
    social_articles: int
    active_site_count: int
    site_counts: list[SiteCount] = Field(default_factory=list)
    published_time_valid_rate: float
    acceptance: AcceptanceStatus
    hotness_baseline: HotnessBaselineInfo
    active_index_version: str | None = None
    vocab_size: int = 0
    index_disk_bytes: int = 0
    index_compression_ratio: float = 0.0
    llm_configured: bool = False
    multi_rag_enabled: bool = False
    last_crawl_run: IngestionRunSummary | None = None
    recent_runs: list[IngestionRunSummary] = Field(default_factory=list)


class ReloadResponse(BaseModel):
    previous_version: str | None = None
    current_version: str
    total_docs: int
