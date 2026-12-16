"""双时间基准判定与单遍增量事件聚类（课程第 7 讲向量聚类应用）。"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from ..config import Settings
from ..semantic.vector_store import VectorStore
from ..storage.repository import Repository, ts_to_iso
from ..text.analyzer import tokenize


@dataclass
class Baseline:
    mode: str
    ref_ts: int
    window_days: int
    baseline_iso: str
    updated_at: str


@dataclass
class EventCluster:
    doc_ids: list[int] = field(default_factory=list)
    rep_doc_id: int = 0
    is_social: bool = False
    source_ids: set[str] = field(default_factory=set)
    source_names: set[str] = field(default_factory=set)
    first_published_ts: int = 0
    latest_published_ts: int = 0
    vector: np.ndarray | None = None
    title_terms: set[str] = field(default_factory=set)
    has_valid_time: bool = False

    @property
    def doc_count(self) -> int:
        return len(self.doc_ids)

    @property
    def source_count(self) -> int:
        return len(self.source_ids)


def determine_baseline(repo: Repository, settings: Settings, now_ts: int | None = None) -> Baseline:
    now_ts = int(now_ts or time.time())
    max_valid = repo.max_valid_published_ts()
    if max_valid is None:
        mode = "realtime"
        ref_ts = now_ts
    elif now_ts - max_valid > settings.hotness_stale_hours * 3600:
        mode = "corpus_latest"
        ref_ts = max_valid
    else:
        mode = "realtime"
        ref_ts = now_ts
    return Baseline(
        mode=mode,
        ref_ts=ref_ts,
        window_days=settings.hotness_window_days,
        baseline_iso=ts_to_iso(ref_ts),
        updated_at=ts_to_iso(now_ts),
    )


def _title_overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _pick_representative(members: list[Any]) -> Any:
    valid = [m for m in members if not int(m["published_at_estimated"])]
    pool = valid or members
    social = [m for m in pool if int(m["is_social"])]
    if social:
        pool = social
    return max(
        pool,
        key=lambda m: (
            int(m["title_len"]) + int(m["body_len"]),
            int(m["published_ts"]),
            -int(m["doc_id"]),
        ),
    )


def single_pass_cluster(
    rows: Sequence[Any],
    vectors: VectorStore | None,
    *,
    threshold: float = 0.80,
) -> list[EventCluster]:
    """单遍增量聚类：标题词项预筛候选簇 + 句向量余弦阈值 0.80。"""

    clusters: list[EventCluster] = []
    term_to_clusters: dict[str, set[int]] = {}
    for row in rows:
        doc_id = int(row["doc_id"])
        title_terms = set(tokenize(row["title"]))
        vec = vectors.vector_of(doc_id) if vectors is not None else None

        candidate_ids: set[int] = set()
        for term in title_terms:
            candidate_ids.update(term_to_clusters.get(term, set()))
        candidate_ids = set(sorted(candidate_ids)[-200:])
        if not candidate_ids and clusters:
            candidate_ids = set(range(max(0, len(clusters) - 30), len(clusters)))

        best_idx = -1
        best_score = -1.0
        for idx in candidate_ids:
            cluster = clusters[idx]
            if vec is not None and cluster.vector is not None:
                score = float(np.dot(vec, cluster.vector))
                if score < threshold:
                    continue
            else:
                score = _title_overlap(title_terms, cluster.title_terms)
                if score < 0.6:
                    continue
            # 分差极小时优先已有更多来源的簇，增强跨源聚合
            score += 1e-4 * cluster.source_count
            if score > best_score:
                best_score = score
                best_idx = idx

        if best_idx >= 0:
            cluster = clusters[best_idx]
            cluster.doc_ids.append(doc_id)
            cluster.source_ids.add(row["source_id"])
            cluster.source_names.add(row["source_name"])
            cluster.first_published_ts = min(cluster.first_published_ts, int(row["published_ts"]))
            cluster.latest_published_ts = max(cluster.latest_published_ts, int(row["published_ts"]))
            cluster.is_social = cluster.is_social or bool(row["is_social"])
            cluster.has_valid_time = cluster.has_valid_time or not bool(
                row["published_at_estimated"]
            )
            cluster.title_terms |= title_terms
            # 新成员入簇后同步更新词项到簇的映射，保证后续文章仍能召回该簇
            for term in title_terms:
                term_to_clusters.setdefault(term, set()).add(best_idx)
        else:
            cluster = EventCluster(
                doc_ids=[doc_id],
                rep_doc_id=doc_id,
                is_social=bool(row["is_social"]),
                source_ids={row["source_id"]},
                source_names={row["source_name"]},
                first_published_ts=int(row["published_ts"]),
                latest_published_ts=int(row["published_ts"]),
                vector=vec,
                title_terms=title_terms,
                has_valid_time=not bool(row["published_at_estimated"]),
            )
            clusters.append(cluster)
            idx = len(clusters) - 1
            for term in title_terms:
                term_to_clusters.setdefault(term, set()).add(idx)

    rows_by_id = {int(r["doc_id"]): r for r in rows}
    for cluster in clusters:
        members = [rows_by_id[d] for d in cluster.doc_ids if d in rows_by_id]
        rep = _pick_representative(members)
        cluster.rep_doc_id = int(rep["doc_id"])
        cluster.is_social = bool(rep["is_social"])
        cluster.vector = vectors.vector_of(cluster.rep_doc_id) if vectors is not None else cluster.vector
    return clusters


def run_clustering(
    repo: Repository,
    settings: Settings,
    vectors: VectorStore | None,
    *,
    now_ts: int | None = None,
) -> tuple[Baseline, list[EventCluster]]:
    baseline = determine_baseline(repo, settings, now_ts)
    days = settings.hotness_window_days
    clusters: list[EventCluster] = []
    for attempt_days in (days, settings.hotness_relax_days):
        start_ts = baseline.ref_ts - attempt_days * 86400
        rows = repo.get_docs_in_window(start_ts, baseline.ref_ts + 86400)
        clusters = single_pass_cluster(
            rows, vectors, threshold=settings.hotness_cluster_threshold
        )
        # 仅含采集兜底时间的簇不得计入社会热点数量，避免放宽窗口误判
        social_clusters = sum(1 for c in clusters if c.is_social and c.has_valid_time)
        baseline.window_days = attempt_days
        if social_clusters >= settings.hotness_min_social_events or attempt_days >= settings.hotness_relax_days:
            break

    payload = []
    for c in clusters:
        payload.append(
            {
                "rep_doc_id": c.rep_doc_id,
                "is_social": c.is_social,
                "doc_count": c.doc_count,
                "source_count": c.source_count,
                "sources_json": json.dumps(sorted(c.source_names), ensure_ascii=False),
                "hotness_score": 0.0,
                "first_published_ts": c.first_published_ts,
                "latest_published_ts": c.latest_published_ts,
                "updated_at": baseline.updated_at,
                "doc_ids": c.doc_ids,
            }
        )
    cluster_ids = repo.replace_clusters(payload)
    for c, cid in zip(clusters, cluster_ids):
        c.cluster_id = cid  # type: ignore[attr-defined]

    repo.set_meta("hotness_time_baseline_mode", baseline.mode)
    repo.set_meta("hotness_time_baseline_at", baseline.baseline_iso)
    repo.set_meta("hotness_window_days", str(baseline.window_days))
    repo.set_meta("hotness_updated_at", baseline.updated_at)
    return baseline, clusters
