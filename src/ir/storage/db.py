"""SQLite（WAL 模式）连接管理、建表初始化与非阻塞容错写封装。"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS articles (
    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    url_canonical TEXT NOT NULL UNIQUE,
    source_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '综合',
    raw_channel TEXT,
    is_social INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL,
    published_ts INTEGER NOT NULL,
    published_at_estimated INTEGER NOT NULL DEFAULT 0,
    crawled_at TEXT NOT NULL,
    crawled_ts INTEGER NOT NULL,
    content_simhash INTEGER NOT NULL,
    raw_views INTEGER,
    raw_comments INTEGER,
    raw_likes INTEGER,
    raw_shares INTEGER,
    title_len INTEGER NOT NULL,
    body_len INTEGER NOT NULL,
    cluster_id INTEGER,
    hotness_score REAL NOT NULL DEFAULT 0.0,
    hotness_cross_score REAL NOT NULL DEFAULT 0.0,
    hotness_fresh_score REAL NOT NULL DEFAULT 0.0,
    hotness_burst_score REAL NOT NULL DEFAULT 0.0,
    hotness_raw_score REAL,
    hotness_local_score REAL NOT NULL DEFAULT 0.0,
    local_clicks INTEGER NOT NULL DEFAULT 0,
    local_qa_count INTEGER NOT NULL DEFAULT 0,
    indexed_version TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_url_canonical ON articles(url_canonical);
CREATE INDEX IF NOT EXISTS idx_articles_source_ts ON articles(source_id, published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_source_crawled ON articles(source_id, crawled_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_social_hot
    ON articles(is_social, published_at_estimated, hotness_score DESC, published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_published_ts ON articles(published_ts DESC);
CREATE INDEX IF NOT EXISTS idx_articles_unindexed ON articles(indexed_version)
    WHERE indexed_version IS NULL;

CREATE TABLE IF NOT EXISTS event_clusters (
    cluster_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rep_doc_id INTEGER NOT NULL,
    is_social INTEGER NOT NULL DEFAULT 0,
    doc_count INTEGER NOT NULL,
    source_count INTEGER NOT NULL,
    sources_json TEXT NOT NULL,
    hotness_score REAL NOT NULL,
    first_published_ts INTEGER NOT NULL,
    latest_published_ts INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_meta (
    meta_key TEXT PRIMARY KEY,
    meta_value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news_sources (
    source_id TEXT PRIMARY KEY,
    source_name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    article_count INTEGER NOT NULL DEFAULT 0,
    last_crawled_at TEXT,
    last_published_ts INTEGER,
    last_status TEXT NOT NULL DEFAULT 'idle',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_sec REAL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    site_breakdown_json TEXT NOT NULL DEFAULT '{}',
    index_version TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS query_logs (
    query_norm TEXT PRIMARY KEY,
    hit_count INTEGER NOT NULL DEFAULT 1,
    last_result_count INTEGER NOT NULL DEFAULT 0,
    last_queried_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS qa_sessions (
    session_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    reference_doc_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS qa_messages (
    msg_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES qa_sessions(session_id)
);

CREATE INDEX IF NOT EXISTS idx_qa_messages_session ON qa_messages(session_id, msg_id);
CREATE INDEX IF NOT EXISTS idx_event_clusters_hot ON event_clusters(is_social, hotness_score DESC);
CREATE INDEX IF NOT EXISTS idx_ingestion_runs_started ON ingestion_runs(started_at DESC);
"""


class Database:
    """轻量 SQLite 封装：每次操作使用独立连接，避免跨线程共享连接问题。"""

    def __init__(self, path: Path | str):
        self.path = Path(path)

    def _connect(self, *, timeout: float = 5.0, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=timeout, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        conn = self._connect()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        conn = self._connect()
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()

    @contextmanager
    def safe_write(self) -> Iterator[sqlite3.Connection | None]:
        """非阻塞容错写：数据库短暂锁或写异常仅记录警告，绝不打断主流程。

        建连失败时同样安全 ``yield None``，避免出现 “generator didn't yield”。
        """

        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect(timeout=0.5, busy_timeout_ms=500)
        except Exception as exc:  # noqa: BLE001 - 建连失败也必须让出上下文
            logger.warning("非阻塞写入建连失败（已忽略，不影响主流程）：%s", exc)
        try:
            yield conn
            if conn is not None:
                conn.commit()
        except Exception as exc:  # noqa: BLE001 - 容错写必须吞掉异常
            logger.warning("非阻塞写入失败（已忽略，不影响主流程）：%s", exc)
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if conn is not None:
                conn.close()
