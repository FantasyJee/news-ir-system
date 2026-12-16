"""五维自主热度评分器。

综合跨源事件覆盖度 0.35、时间新鲜度 0.25（采集兜底时间 0.3 倍降权）、
标题核心词突发度 0.20、分站近 30 天 P95 对数归一化原站互动可选 0.15、
本系统本地交互 0.05；原站互动缺失时按其余四维比例重分配权重。
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Any, Sequence

import numpy as np

from ..config import Settings
from ..storage.repository import Repository
from ..text.analyzer import tokenize
from .clustering import Baseline, EventCluster

LOCAL_REFRESH_NOTE = "本地点击与问答计数将在下次热度重算或增量更新后生效"


def _raw_interaction_value(row: Any) -> float | None:
    views = row["raw_views"]
    comments = row["raw_comments"]
    likes = row["raw_likes"]
    shares = row["raw_shares"]
    if all(v is None for v in (views, comments, likes, shares)):
        return None
    values = [
        math.log1p(max(0, int(views or 0))),
        2.0 * math.log1p(max(0, int(comments or 0))),
        1.5 * math.log1p(max(0, int(likes or 0))),
        2.0 * math.log1p(max(0, int(shares or 0))),
    ]
    return float(sum(values))


def _local_score(clicks: int, qa_count: int) -> float:
    return min(1.0, math.log1p(max(0, clicks) + 3 * max(0, qa_count)) / math.log1p(50))


def _freshness(published_ts: int, estimated: bool, ref_ts: int) -> float:
    delta_hours = max(0.0, (ref_ts - published_ts) / 3600.0)
    alpha = 0.3 if estimated else 1.0
    return alpha * (2.0 / (delta_hours + 2.0)) ** 0.8


def _cross_score(cluster: EventCluster | None) -> float:
    if cluster is None:
        return 0.0
    unique_sources = max(1, cluster.source_count)
    doc_count = max(1, cluster.doc_count)
    return 0.6 * (unique_sources - 1) / 4.0 + 0.4 * min(
        1.0, math.log1p(doc_count) / math.log1p(20)
    )


def _burst_score(
    title: str,
    title_df: dict[str, int],
    tf_48h: dict[str, int],
    tf_total: dict[str, int],
    total_docs: int,
    corpus_days: float,
) -> float:
    terms = [t for t in tokenize(title) if t in title_df]
    if not terms:
        return 0.0
    terms = list(dict.fromkeys(terms))

    def idf(t: str) -> float:
        df = title_df.get(t, 0)
        return math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))

    terms.sort(key=idf, reverse=True)
    top = terms[:3]
    contributions: list[float] = []
    for t in top:
        base_daily = tf_total.get(t, 0) / max(1.0, corpus_days)
        ratio = (tf_48h.get(t, 0) + 1.0) / (base_daily + 1.0)
        contributions.append(math.log1p(ratio) / math.log(11.0))
    return min(1.0, sum(contributions) / max(1, len(contributions)))


def _score_article(
    *,
    cross: float,
    fresh: float,
    burst: float,
    raw: float | None,
    local: float,
) -> float:
    if raw is None:
        return 100.0 * (0.35 * cross + 0.25 * fresh + 0.20 * burst + 0.05 * local) / 0.85
    return 100.0 * (0.35 * cross + 0.25 * fresh + 0.20 * burst + 0.15 * raw + 0.05 * local)


def compute_hotness(
    repo: Repository,
    settings: Settings,
    clusters: Sequence[EventCluster],
    baseline: Baseline,
    *,
    now_ts: int | None = None,
) -> dict[int, dict[str, float | None]]:
    """计算全库五维热度并持久化，返回 doc_id -> 分项得分。"""

    now_ts = int(now_ts or time.time())
    rows = repo.get_all_docs_light()
    if not rows:
        return {}

    cluster_of: dict[int, EventCluster] = {}
    for c in clusters:
        for doc_id in c.doc_ids:
            cluster_of[doc_id] = c

    # 标题词项统计
    title_df: dict[str, int] = defaultdict(int)
    tf_total: dict[str, int] = defaultdict(int)
    earliest_ts = baseline.ref_ts
    for row in rows:
        earliest_ts = min(earliest_ts, int(row["published_ts"]))
        for term in tokenize(row["title"]):
            tf_total[term] += 1
        for term in set(tokenize(row["title"])):
            title_df[term] += 1
    corpus_days = max(1.0, (baseline.ref_ts - earliest_ts) / 86400.0)
    tf_48h: dict[str, int] = defaultdict(int)
    for row in rows:
        if int(row["published_ts"]) >= baseline.ref_ts - 2 * 86400:
            for term in tokenize(row["title"]):
                tf_48h[term] += 1

    # 分站原站基础互动 P95 归一化基准（仅统计近 30 天文章，避免历史高值稀释当前热度）
    raw_window_start = baseline.ref_ts - 30 * 86400
    raw_by_source: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if int(row["published_ts"]) < raw_window_start:
            continue
        value = _raw_interaction_value(row)
        if value is not None:
            raw_by_source[row["source_id"]].append(value)
    p95_by_source: dict[str, float] = {}
    for source, values in raw_by_source.items():
        if not values:
            continue
        p95 = float(np.percentile(values, 95)) if len(values) >= 5 else float(max(values))
        if p95 > 0:
            p95_by_source[source] = p95

    results: dict[int, dict[str, float | None]] = {}
    for row in rows:
        doc_id = int(row["doc_id"])
        cluster = cluster_of.get(doc_id)
        cross = _cross_score(cluster)
        fresh = _freshness(
            int(row["published_ts"]), bool(row["published_at_estimated"]), baseline.ref_ts
        )
        burst = _burst_score(
            row["title"], title_df, tf_48h, tf_total, len(rows), corpus_days
        )
        raw_value = _raw_interaction_value(row)
        raw_score: float | None = None
        if raw_value is not None and row["source_id"] in p95_by_source:
            raw_score = min(1.0, raw_value / p95_by_source[row["source_id"]])
        local = _local_score(int(row["local_clicks"]), int(row["local_qa_count"]))
        total = _score_article(
            cross=cross, fresh=fresh, burst=burst, raw=raw_score, local=local
        )
        results[doc_id] = {
            "hotness_score": round(total, 4),
            "hotness_cross_score": round(cross, 6),
            "hotness_fresh_score": round(fresh, 6),
            "hotness_burst_score": round(burst, 6),
            "hotness_raw_score": None if raw_score is None else round(raw_score, 6),
            "hotness_local_score": round(local, 6),
        }

    # 热度计算后重新选定簇代表：取有效社会新闻成员中热度最高者，
    # 并把簇热度同步为该代表文章的热度，保证榜单分值与 hotness_breakdown、详情页一致
    row_by_id = {int(r["doc_id"]): r for r in rows}
    cluster_updates: list[tuple[float, int, int, int]] = []
    for c in clusters:
        cid = getattr(c, "cluster_id", None)
        if cid is None:
            continue
        members = [d for d in c.doc_ids if d in row_by_id]
        if not members:
            continue
        valid_social = [
            d
            for d in members
            if int(row_by_id[d]["is_social"])
            and not int(row_by_id[d]["published_at_estimated"])
        ]
        pool = (
            valid_social
            or [d for d in members if not int(row_by_id[d]["published_at_estimated"])]
            or members
        )
        rep = max(
            pool,
            key=lambda d: (float(results.get(d, {}).get("hotness_score") or 0.0), -int(d)),
        )
        c.rep_doc_id = int(rep)
        rep_score = float(results.get(rep, {}).get("hotness_score") or 0.0)
        cluster_updates.append(
            (rep_score, int(rep), 1 if int(row_by_id[rep]["is_social"]) else 0, int(cid))
        )

    with repo.db.transaction() as conn:
        conn.executemany(
            """
            UPDATE articles SET hotness_score = ?, hotness_cross_score = ?,
                hotness_fresh_score = ?, hotness_burst_score = ?,
                hotness_raw_score = ?, hotness_local_score = ?
            WHERE doc_id = ?
            """,
            [
                (
                    v["hotness_score"],
                    v["hotness_cross_score"],
                    v["hotness_fresh_score"],
                    v["hotness_burst_score"],
                    v["hotness_raw_score"],
                    v["hotness_local_score"],
                    doc_id,
                )
                for doc_id, v in results.items()
            ],
        )
        conn.executemany(
            "UPDATE event_clusters SET hotness_score = ?, rep_doc_id = ?, is_social = ?"
            " WHERE cluster_id = ?",
            cluster_updates,
        )
    _ = now_ts
    return results


def hotness_breakdown_from_row(row: Any) -> dict[str, Any]:
    raw = row["hotness_raw_score"]
    return {
        "cross_source": float(row["hotness_cross_score"] or 0.0),
        "freshness": float(row["hotness_fresh_score"] or 0.0),
        "burstiness": float(row["hotness_burst_score"] or 0.0),
        "raw_interaction": None if raw is None else float(raw),
        "local_interaction": float(row["hotness_local_score"] or 0.0),
        "raw_interaction_applied": raw is not None,
        "local_refresh_note": LOCAL_REFRESH_NOTE,
    }


def run_hotness_pipeline(
    repo: Repository,
    settings: Settings,
    vectors,
    *,
    now_ts: int | None = None,
) -> tuple[Baseline, dict[int, dict[str, float | None]]]:
    from .clustering import run_clustering

    baseline, clusters = run_clustering(repo, settings, vectors, now_ts=now_ts)
    scores = compute_hotness(repo, settings, clusters, baseline, now_ts=now_ts)
    repo.set_meta("hotness_updated_at", baseline.updated_at)
    return baseline, scores
