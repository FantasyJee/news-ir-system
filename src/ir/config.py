"""集中配置管理：基于 pydantic-settings 读取 .env 与环境变量。

所有相对路径均相对于项目仓库根目录解析，保证 Linux / macOS / Windows 行为一致。
"""

from __future__ import annotations

import functools
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """系统运行配置。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 数据目录与离线模型 ----
    ir_data_dir: Path = Path("data")
    hf_endpoint: str = "https://hf-mirror.com"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_dim: int = 512

    # ---- 检索阈值 ----
    semantic_min_score: float = Field(default=0.45, ge=0.0, le=1.0)
    similar_min_score: float = Field(default=0.50, ge=0.0, le=1.0)
    semantic_max_candidates: int = 200
    query_max_chars: int = 300
    page_max_hits: int = 1000

    # ---- 采集礼貌限速 ----
    crawl_target_per_site: int = 8000
    crawl_days: int = 180
    crawl_concurrency: int = 4
    crawl_min_interval: float = 0.3
    crawl_timeout: float = 15.0
    crawl_max_retries: int = 2
    crawl_circuit_threshold: int = 20
    crawl_interaction_timeout: float = 5.0

    # ---- 索引构建 ----
    index_block_size: int = 5000
    embed_batch_size: int = 64
    keep_index_versions: int = 3

    # ---- 热度与聚类 ----
    hotness_cluster_threshold: float = 0.80
    hotness_window_days: int = 7
    hotness_relax_days: int = 30
    hotness_min_social_events: int = 20
    hotness_stale_hours: int = 48

    # ---- 大模型问答 ----
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    # 思考强度（如 deepseek-flash 支持 low/high/max），留空则不传该参数
    llm_effort: str = ""
    llm_enable_thinking: bool | None = None
    llm_max_tokens: int = Field(default=512, ge=64, le=4096)
    llm_context_max_chars: int = 10_000
    llm_history_rounds: int = 8
    llm_connect_timeout: float = 10.0
    llm_read_timeout: float = 30.0
    enable_multi_doc_qa: bool = False

    # ---- Web 服务 ----
    serve_host: str = "127.0.0.1"
    serve_port: int = 8000
    scheduler_interval_hours: float = 6.0
    watch_index: bool = False

    # ---- 路径属性 ----
    @property
    def data_dir(self) -> Path:
        p = self.ir_data_dir
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "news.db"

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def current_file(self) -> Path:
        return self.index_dir / "CURRENT"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models" / "fastembed"

    @property
    def eval_dir(self) -> Path:
        return self.data_dir / "eval"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / ".ingestion.lock"

    @property
    def lock_meta_path(self) -> Path:
        return self.data_dir / ".ingestion.lock.meta.json"

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.index_dir, self.models_dir, self.eval_dir):
            p.mkdir(parents=True, exist_ok=True)

    @property
    def llm_configured(self) -> bool:
        key = (self.llm_api_key or "").strip()
        return bool(key) and key.lower() not in {"your_api_key_here", "changeme", "none", "null"}


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
