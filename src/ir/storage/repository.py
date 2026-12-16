"""统一数据仓储层：文章、事件簇、站点状态、运行历史、查询日志与问答会话。"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Iterator

from ..storage.db import Database
from ..text.channel import SOURCE_BASE_URLS, SOURCE_NAMES

logger = logging.getLogger(__name__)

UTC8 = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(UTC8).isoformat(timespec="seconds")


def ts_to_iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC8).isoformat(timespec="seconds")


class Repository:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------
    # 文章
    # ------------------------------------------------------------------
    def insert_articles(self, articles: Iterable[dict[str, Any]]) -> list[int]:
        """批量写入，返回成功插入的 doc_id 列表；URL 冲突自动忽略。"""

        inserted: list[int] = []
        with self.db.transaction() as conn:
            for a in articles:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO articles (
                        url, url_canonical, source_id, source_name, title, body,
                        category, raw_channel, is_social, published_at, published_ts,
                        published_at_estimated, crawled_at, crawled_ts, content_simhash,
                        raw_views, raw_comments, raw_likes, raw_shares,
                        title_len, body_len
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        a["url"],
                        a["url_canonical"],
                        a["source_id"],
                        a["source_name"],
                        a["title"],
                        a["body"],
                        a.get("category", "综合"),
                        a.get("raw_channel"),
                        1 if a.get("is_social") else 0,
                        a["published_at"],
                        int(a["published_ts"]),
                        1 if a.get("published_at_estimated") else 0,
                        a["crawled_at"],
                        int(a["crawled_ts"]),
                        int(a["content_simhash"]),
                        a.get("raw_views"),
                        a.get("raw_comments"),
                        a.get("raw_likes"),
                        a.get("raw_shares"),
                        int(a.get("title_len", 0)),
                        int(a.get("body_len", 0)),
                    ),
                )
                if cur.rowcount > 0:
                    inserted.append(int(cur.lastrowid))
        return inserted

    def get_existing_canonical(self, urls: Iterable[str]) -> set[str]:
        url_list = list(urls)
        if not url_list:
            return set()
        existing: set[str] = set()
        with self.db.connection() as conn:
            for i in range(0, len(url_list), 500):
                chunk = url_list[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT url_canonical FROM articles WHERE url_canonical IN ({placeholders})",
                    chunk,
                ).fetchall()
                existing.update(r["url_canonical"] for r in rows)
        return existing

    def get_recent_simhashes(self, source_id: str, since_ts: int) -> list[tuple[int, int]]:
        rows = self.db.query_all(
            "SELECT doc_id, content_simhash FROM articles "
            "WHERE source_id = ? AND crawled_ts >= ?",
            (source_id, since_ts),
        )
        return [(int(r["doc_id"]), int(r["content_simhash"])) for r in rows]

    def get_canonical_urls(self, source_id: str | None = None) -> set[str]:
        if source_id:
            rows = self.db.query_all(
                "SELECT url_canonical FROM articles WHERE source_id = ?", (source_id,)
            )
        else:
            rows = self.db.query_all("SELECT url_canonical FROM articles")
        return {r["url_canonical"] for r in rows}

    def get_article(self, doc_id: int) -> sqlite3.Row | None:
        return self.db.query_one("SELECT * FROM articles WHERE doc_id = ?", (doc_id,))

    def get_articles_by_ids(self, doc_ids: list[int]) -> list[sqlite3.Row]:
        if not doc_ids:
            return []
        placeholders = ",".join("?" for _ in doc_ids)
        rows = self.db.query_all(
            f"SELECT * FROM articles WHERE doc_id IN ({placeholders})", tuple(doc_ids)
        )
        by_id = {int(r["doc_id"]): r for r in rows}
        return [by_id[i] for i in doc_ids if i in by_id]

    def _project_articles(self, doc_ids: list[int], columns: str) -> list[sqlite3.Row]:
        # 字段名由下方固定接口给出，分批绑定文档编号以兼容 SQLite 参数数量限制。
        rows = []
        if doc_ids:
            with self.db.connection() as conn:
                for start in range(0, len(doc_ids), 900):
                    batch = doc_ids[start:start + 900]
                    params = ",".join("?" for _ in batch)
                    rows.extend(conn.execute(
                        f"SELECT doc_id, {columns} FROM articles WHERE doc_id IN ({params})",
                        tuple(batch),
                    ))
        return rows

    def get_title_sources(self, doc_ids: list[int]) -> list[sqlite3.Row]:
        return self._project_articles(doc_ids, "title, source_id")

    def get_article_texts(self, doc_ids: list[int]) -> list[sqlite3.Row]:
        return self._project_articles(doc_ids, "title, body")

    def iter_matching_texts(self, ids: list[int], literal: str) -> Iterator[sqlite3.Row]:
        """跨词检索按批流式验原文。无大小写之分的片段先在 SQLite 内精确筛选。"""
        prefilter = bool(literal) and literal.lower() == literal.upper()
        with self.db.connection() as conn:
            for start in range(0, len(ids), 800):
                batch = ids[start:start + 800]
                params = ",".join("?" for _ in batch)
                sql = f"SELECT doc_id, title, body FROM articles WHERE doc_id IN ({params})"
                if prefilter:
                    sql += " AND (instr(title, ?) > 0 OR instr(body, ?) > 0)"
                    batch.extend((literal, literal))
                yield from conn.execute(sql, tuple(batch))

    def count_articles(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS c FROM articles")
        return int(row["c"]) if row else 0

    def count_social(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS c FROM articles WHERE is_social = 1")
        return int(row["c"]) if row else 0

    def count_by_source(self, source_id: str) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS c FROM articles WHERE source_id = ?", (source_id,)
        )
        return int(row["c"]) if row else 0

    def published_time_valid_rate(self) -> float:
        row = self.db.query_one(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN published_at_estimated = 0 THEN 1 ELSE 0 END) AS valid FROM articles"
        )
        if not row or int(row["total"]) == 0:
            return 1.0
        return float(row["valid"] or 0) / float(row["total"])

    def completeness(self) -> dict[str, float]:
        row = self.db.query_one(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN title <> '' THEN 1 ELSE 0 END) AS title_ok, "
            "SUM(CASE WHEN body <> '' THEN 1 ELSE 0 END) AS body_ok, "
            "SUM(CASE WHEN source_name <> '' THEN 1 ELSE 0 END) AS source_ok, "
            "SUM(CASE WHEN url <> '' THEN 1 ELSE 0 END) AS url_ok, "
            "SUM(CASE WHEN published_at_estimated = 0 THEN 1 ELSE 0 END) AS time_ok FROM articles"
        )
        total = int(row["total"]) if row else 0
        if total == 0:
            return {
                "title_rate": 1.0,
                "body_rate": 1.0,
                "source_rate": 1.0,
                "url_rate": 1.0,
                "published_time_valid_rate": 1.0,
            }
        return {
            "title_rate": int(row["title_ok"] or 0) / total,
            "body_rate": int(row["body_ok"] or 0) / total,
            "source_rate": int(row["source_ok"] or 0) / total,
            "url_rate": int(row["url_ok"] or 0) / total,
            "published_time_valid_rate": int(row["time_ok"] or 0) / total,
        }

    # ------------------------------------------------------------------
    # 索引构建读取
    # ------------------------------------------------------------------
    def iter_articles(self, batch_size: int = 5000, only_unindexed: bool = False) -> Iterator[list[sqlite3.Row]]:
        last_id = 0
        where = " AND indexed_version IS NULL" if only_unindexed else ""
        while True:
            rows = self.db.query_all(
                f"SELECT * FROM articles WHERE doc_id > ?{where} ORDER BY doc_id LIMIT ?",
                (last_id, batch_size),
            )
            if not rows:
                break
            last_id = int(rows[-1]["doc_id"])
            yield rows

    def get_unindexed(self, limit: int | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM articles WHERE indexed_version IS NULL ORDER BY doc_id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.query_all(sql)

    def count_unindexed(self) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS c FROM articles WHERE indexed_version IS NULL"
        )
        return int(row["c"]) if row else 0

    def mark_indexed(self, version: str, doc_ids: list[int] | None = None) -> None:
        with self.db.transaction() as conn:
            if doc_ids is None:
                conn.execute("UPDATE articles SET indexed_version = ?", (version,))
            else:
                for i in range(0, len(doc_ids), 500):
                    chunk = doc_ids[i : i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"UPDATE articles SET indexed_version = ? WHERE doc_id IN ({placeholders})",
                        (version, *chunk),
                    )

    def get_docs_in_window(self, start_ts: int, end_ts: int) -> list[sqlite3.Row]:
        return self.db.query_all(
            "SELECT * FROM articles WHERE published_ts >= ? AND published_ts <= ? "
            "ORDER BY published_ts DESC",
            (start_ts, end_ts),
        )

    def get_all_docs_light(self) -> list[sqlite3.Row]:
        return self.db.query_all(
            "SELECT doc_id, title, body, source_id, source_name, category, is_social, "
            "published_ts, published_at_estimated, raw_views, raw_comments, raw_likes, raw_shares, "
            "local_clicks, local_qa_count FROM articles"
        )

    def max_valid_published_ts(self) -> int | None:
        row = self.db.query_one(
            "SELECT MAX(published_ts) AS ts FROM articles WHERE published_at_estimated = 0"
        )
        return int(row["ts"]) if row and row["ts"] is not None else None

    def get_titles_since(self, ts: int) -> list[tuple[int, str]]:
        rows = self.db.query_all(
            "SELECT doc_id, title FROM articles WHERE published_ts >= ?", (ts,)
        )
        return [(int(r["doc_id"]), r["title"]) for r in rows]

    def get_title_terms_stats(self) -> tuple[dict[str, int], int, int]:
        """返回（标题词项文档频次, 文档总数, 最早发布时间戳）。"""

        from ..text.analyzer import tokenize

        rows = self.db.query_all("SELECT title, published_ts FROM articles")
        total_docs = len(rows)
        earliest = min((int(r["published_ts"]) for r in rows), default=0)
        df: dict[str, int] = {}
        for r in rows:
            for term in set(tokenize(r["title"])):
                df[term] = df.get(term, 0) + 1
        return df, total_docs, earliest

    # ------------------------------------------------------------------
    # 事件簇
    # ------------------------------------------------------------------
    def replace_clusters(self, clusters: list[dict[str, Any]]) -> list[int]:
        """清空并重建事件簇，返回按输入顺序的 cluster_id 列表。"""

        ids: list[int] = []
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM event_clusters")
            conn.execute("UPDATE articles SET cluster_id = NULL")
            for c in clusters:
                cur = conn.execute(
                    """
                    INSERT INTO event_clusters (
                        rep_doc_id, is_social, doc_count, source_count, sources_json,
                        hotness_score, first_published_ts, latest_published_ts, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        c["rep_doc_id"],
                        1 if c.get("is_social") else 0,
                        c["doc_count"],
                        c["source_count"],
                        c["sources_json"],
                        float(c.get("hotness_score", 0.0)),
                        c["first_published_ts"],
                        c["latest_published_ts"],
                        c.get("updated_at", now_iso()),
                    ),
                )
                cid = int(cur.lastrowid)
                ids.append(cid)
                doc_ids = c.get("doc_ids", [])
                for i in range(0, len(doc_ids), 500):
                    chunk = doc_ids[i : i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"UPDATE articles SET cluster_id = ? WHERE doc_id IN ({placeholders})",
                        (cid, *chunk),
                    )
        return ids

    def update_cluster_hotness(self, cluster_id: int, hotness: float) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE event_clusters SET hotness_score = ? WHERE cluster_id = ?",
                (hotness, cluster_id),
            )

    def get_hot_clusters(self, limit: int, min_latest_ts: int) -> list[sqlite3.Row]:
        return self.db.query_all(
            """
            SELECT c.*, a.title, a.source_id, a.source_name, a.published_at,
                   a.published_ts, a.published_at_estimated, a.hotness_score AS article_hotness,
                   a.hotness_cross_score, a.hotness_fresh_score, a.hotness_burst_score,
                   a.hotness_raw_score, a.hotness_local_score, a.body, a.url, a.category
            FROM event_clusters c
            JOIN articles a ON a.doc_id = c.rep_doc_id
            WHERE c.is_social = 1 AND a.published_at_estimated = 0
              AND c.latest_published_ts >= ?
            ORDER BY c.hotness_score DESC, c.latest_published_ts DESC, c.cluster_id ASC
            LIMIT ?
            """,
            (min_latest_ts, limit),
        )

    def get_cluster_member_count(self, cluster_id: int) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS c FROM articles WHERE cluster_id = ?", (cluster_id,)
        )
        return int(row["c"]) if row else 0

    def get_cluster_for_doc(self, doc_id: int) -> sqlite3.Row | None:
        return self.db.query_one(
            """
            SELECT c.* FROM event_clusters c
            JOIN articles a ON a.cluster_id = c.cluster_id
            WHERE a.doc_id = ?
            """,
            (doc_id,),
        )

    def get_article_rows_by_clusters(self, cluster_ids: list[int]) -> list[sqlite3.Row]:
        if not cluster_ids:
            return []
        placeholders = ",".join("?" for _ in cluster_ids)
        return self.db.query_all(
            f"SELECT * FROM articles WHERE cluster_id IN ({placeholders})", tuple(cluster_ids)
        )

    # ------------------------------------------------------------------
    # 系统元状态
    # ------------------------------------------------------------------
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.db.query_one("SELECT meta_value FROM system_meta WHERE meta_key = ?", (key,))
        return row["meta_value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO system_meta (meta_key, meta_value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(meta_key) DO UPDATE SET meta_value=excluded.meta_value, "
                "updated_at=excluded.updated_at",
                (key, value, now_iso()),
            )

    def get_meta_many(self, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        placeholders = ",".join("?" for _ in keys)
        rows = self.db.query_all(
            f"SELECT meta_key, meta_value FROM system_meta WHERE meta_key IN ({placeholders})",
            tuple(keys),
        )
        return {r["meta_key"]: r["meta_value"] for r in rows}

    # ------------------------------------------------------------------
    # 站点配置与状态
    # ------------------------------------------------------------------
    def ensure_sources(self) -> None:
        with self.db.transaction() as conn:
            for sid, name in SOURCE_NAMES.items():
                conn.execute(
                    "INSERT OR IGNORE INTO news_sources (source_id, source_name, base_url) VALUES (?,?,?)",
                    (sid, name, SOURCE_BASE_URLS.get(sid, "")),
                )

    def update_source_status(
        self,
        source_id: str,
        *,
        last_status: str,
        last_crawled_at: str | None = None,
        last_published_ts: int | None = None,
        consecutive_failures: int | None = None,
        last_error: str | None = None,
        article_count: int | None = None,
    ) -> None:
        sets = ["last_status = ?"]
        params: list[Any] = [last_status]
        if last_crawled_at is not None:
            sets.append("last_crawled_at = ?")
            params.append(last_crawled_at)
        if last_published_ts is not None:
            sets.append("last_published_ts = ?")
            params.append(last_published_ts)
        if consecutive_failures is not None:
            sets.append("consecutive_failures = ?")
            params.append(consecutive_failures)
        if last_error is not None:
            sets.append("last_error = ?")
            params.append(last_error)
        if article_count is not None:
            sets.append("article_count = ?")
            params.append(article_count)
        params.append(source_id)
        with self.db.transaction() as conn:
            conn.execute(f"UPDATE news_sources SET {', '.join(sets)} WHERE source_id = ?", params)

    def get_sources(self) -> list[sqlite3.Row]:
        return self.db.query_all("SELECT * FROM news_sources ORDER BY source_id")

    def site_counts(self) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            """
            SELECT s.source_id, s.source_name, s.last_crawled_at, s.last_status,
                   s.consecutive_failures,
                   (SELECT COUNT(*) FROM articles a WHERE a.source_id = s.source_id) AS count
            FROM news_sources s ORDER BY s.source_id
            """
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 运行历史
    # ------------------------------------------------------------------
    def start_run(self, run_type: str, notes: str | None = None) -> int:
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO ingestion_runs (run_type, status, started_at, notes) "
                "VALUES (?, 'running', ?, ?)",
                (run_type, now_iso(), notes),
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        status: str,
        *,
        fetched_count: int = 0,
        inserted_count: int = 0,
        duplicate_count: int = 0,
        failed_count: int = 0,
        site_breakdown: dict[str, Any] | None = None,
        index_version: str | None = None,
        notes: str | None = None,
        duration_sec: float | None = None,
    ) -> None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT started_at FROM ingestion_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if duration_sec is None and row:
                try:
                    started = datetime.fromisoformat(row["started_at"])
                    duration_sec = (datetime.now(UTC8) - started).total_seconds()
                except Exception:  # noqa: BLE001
                    duration_sec = None
            conn.execute(
                """
                UPDATE ingestion_runs SET status = ?, finished_at = ?, duration_sec = ?,
                    fetched_count = ?, inserted_count = ?, duplicate_count = ?, failed_count = ?,
                    site_breakdown_json = ?, index_version = ?, notes = COALESCE(?, notes)
                WHERE run_id = ?
                """,
                (
                    status,
                    now_iso(),
                    duration_sec,
                    fetched_count,
                    inserted_count,
                    duplicate_count,
                    failed_count,
                    json.dumps(site_breakdown or {}, ensure_ascii=False),
                    index_version,
                    notes,
                    run_id,
                ),
            )

    def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM ingestion_runs ORDER BY run_id DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in rows]

    def last_crawl_run(self) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM ingestion_runs WHERE run_type IN ('full_crawl','incremental') "
            "ORDER BY run_id DESC LIMIT 1"
        )
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # 查询日志
    # ------------------------------------------------------------------
    def log_query(self, query_norm: str, result_count: int) -> None:
        if result_count <= 0 or not query_norm.strip():
            return
        with self.db.safe_write() as conn:
            if conn is None:
                return
            conn.execute(
                """
                INSERT INTO query_logs (query_norm, hit_count, last_result_count, last_queried_at)
                VALUES (?, 1, ?, ?)
                ON CONFLICT(query_norm) DO UPDATE SET
                    hit_count = hit_count + 1,
                    last_result_count = excluded.last_result_count,
                    last_queried_at = excluded.last_queried_at
                """,
                (query_norm.strip(), result_count, now_iso()),
            )

    def get_query_logs(self) -> list[tuple[str, int]]:
        rows = self.db.query_all(
            "SELECT query_norm, hit_count FROM query_logs ORDER BY hit_count DESC"
        )
        return [(r["query_norm"], int(r["hit_count"])) for r in rows]

    # ------------------------------------------------------------------
    # 本地交互计数（非阻塞容错）
    # ------------------------------------------------------------------
    def increment_clicks(self, doc_id: int) -> None:
        with self.db.safe_write() as conn:
            if conn is not None:
                conn.execute(
                    "UPDATE articles SET local_clicks = local_clicks + 1 WHERE doc_id = ?",
                    (doc_id,),
                )

    def increment_qa_count(self, doc_id: int) -> None:
        with self.db.safe_write() as conn:
            if conn is not None:
                conn.execute(
                    "UPDATE articles SET local_qa_count = local_qa_count + 1 WHERE doc_id = ?",
                    (doc_id,),
                )

    # ------------------------------------------------------------------
    # 问答会话
    # ------------------------------------------------------------------
    def create_qa_session(self, session_id: str, mode: str, doc_ids: list[int]) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO qa_sessions (session_id, mode, reference_doc_ids_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?)",
                (session_id, mode, json.dumps(doc_ids), now_iso(), now_iso()),
            )

    def get_qa_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM qa_sessions WHERE session_id = ?", (session_id,))
        if not row:
            return None
        data = dict(row)
        try:
            data["reference_doc_ids"] = json.loads(data["reference_doc_ids_json"])
        except Exception:  # noqa: BLE001
            data["reference_doc_ids"] = []
        return data

    def get_recent_messages(self, session_id: str, limit: int = 16) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM (SELECT * FROM qa_messages WHERE session_id = ? "
            "ORDER BY msg_id DESC LIMIT ?) ORDER BY msg_id ASC",
            (session_id, limit),
        )
        return [dict(r) for r in rows]

    def append_qa_round(
        self,
        session_id: str,
        question: str,
        answer: str,
        citations: list[int] | None = None,
    ) -> None:
        citations_json = json.dumps(citations or [], ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO qa_messages (session_id, role, content, citations_json, created_at) "
                "VALUES (?, 'user', ?, NULL, ?)",
                (session_id, question, now_iso()),
            )
            conn.execute(
                "INSERT INTO qa_messages (session_id, role, content, citations_json, created_at) "
                "VALUES (?, 'assistant', ?, ?, ?)",
                (session_id, answer, citations_json, now_iso()),
            )
            conn.execute(
                "UPDATE qa_sessions SET updated_at = ? WHERE session_id = ?",
                (now_iso(), session_id),
            )

    # ------------------------------------------------------------------
    # 状态汇总
    # ------------------------------------------------------------------
    def corpus_stats(self) -> dict[str, Any]:
        return {
            "total_articles": self.count_articles(),
            "social_articles": self.count_social(),
            "published_time_valid_rate": self.published_time_valid_rate(),
            "completeness": self.completeness(),
            "site_counts": self.site_counts(),
        }
