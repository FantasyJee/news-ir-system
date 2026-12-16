"""双时间基准、单遍聚类、五维热度公式与缺失互动权重重分配测试。"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from ir.hotness.clustering import (
    EventCluster,
    determine_baseline,
    run_clustering,
    single_pass_cluster,
)
from ir.hotness.scorer import (
    _cross_score,
    _freshness,
    _score_article,
    compute_hotness,
    run_hotness_pipeline,
)
from ir.semantic.vector_store import VectorStore
from ir.storage.db import Database
from ir.storage.repository import Repository, ts_to_iso
from ir.config import Settings

UTC8 = timezone(timedelta(hours=8))


def _row(doc_id, title, source_id, source_name, *, social=True, estimated=False, ts=None, body_len=100):
    return {
        "doc_id": doc_id,
        "title": title,
        "source_id": source_id,
        "source_name": source_name,
        "is_social": 1 if social else 0,
        "published_at_estimated": 1 if estimated else 0,
        "published_ts": ts or int(time.time()) - doc_id * 60,
        "title_len": 10,
        "body_len": body_len,
    }


def _vectors(mapping: dict[int, list[float]]) -> VectorStore:
    ids = sorted(mapping)
    arr = np.array([mapping[i] for i in ids], dtype=np.float32)
    arr = arr / np.linalg.norm(arr, axis=1, keepdims=True)
    return VectorStore(arr, ids)


def test_single_pass_cluster_merges_cross_source_same_event():
    rows = [
        _row(1, "成都大运会开幕式举行", "chinanews", "中新网"),
        _row(2, "成都大运会开幕式举行", "sina", "新浪新闻"),
        _row(3, "成都大运会开幕式举行", "thepaper", "澎湃新闻", estimated=True),
        _row(4, "国际油价震荡上行", "cctv", "央视网", social=False),
    ]
    vectors = _vectors({1: [1, 0, 0], 2: [1, 0, 0], 3: [1, 0, 0], 4: [0, 1, 0]})
    clusters = single_pass_cluster(rows, vectors, threshold=0.8)
    event = max(clusters, key=lambda c: c.doc_count)
    assert event.doc_count == 3
    assert event.source_count == 3
    assert event.is_social is True
    assert event.rep_doc_id in {1, 2}
    assert sum(1 for c in clusters if c.doc_count == 1) == 1


def test_representative_prefers_valid_social_and_longer_body():
    rows = [
        _row(1, "城市地铁新线路开通", "chinanews", "中新网", estimated=True, body_len=900),
        _row(2, "城市地铁新线路开通", "sina", "新浪新闻", social=True, body_len=300),
        _row(3, "城市地铁新线路开通", "cctv", "央视网", social=False, body_len=800),
    ]
    vectors = _vectors({1: [1, 0], 2: [1, 0], 3: [1, 0]})
    clusters = single_pass_cluster(rows, vectors, threshold=0.8)
    cluster = clusters[0]
    assert cluster.rep_doc_id == 2
    assert cluster.is_social is True


def test_all_estimated_cluster_keeps_estimated_representative():
    rows = [
        _row(1, "教育医疗改革新举措", "chinanews", "中新网", social=False, estimated=True, body_len=800),
        _row(2, "教育医疗改革新举措", "sina", "新浪新闻", social=False, estimated=True, body_len=300),
    ]
    vectors = _vectors({1: [1, 0], 2: [1, 0]})
    clusters = single_pass_cluster(rows, vectors, threshold=0.8)
    assert len(clusters) == 1
    assert clusters[0].is_social is False
    assert clusters[0].rep_doc_id == 1


def test_baseline_switches_to_corpus_latest(tmp_path):
    settings = Settings(ir_data_dir=tmp_path / "old", hotness_stale_hours=48)
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    repo = Repository(db)
    old_ts = int(time.time()) - 10 * 86400
    repo.insert_articles(
        [
            {
                "url": "https://example.com/old",
                "url_canonical": "https://example.com/old",
                "source_id": "chinanews",
                "source_name": "中新网",
                "title": "历史新闻标题",
                "body": "历史新闻正文。" * 20,
                "category": "社会",
                "raw_channel": "社会",
                "is_social": 1,
                "published_at": ts_to_iso(old_ts),
                "published_ts": old_ts,
                "published_at_estimated": 0,
                "crawled_at": ts_to_iso(old_ts),
                "crawled_ts": old_ts,
                "content_simhash": 1,
                "title_len": 6,
                "body_len": 140,
            }
        ]
    )
    baseline = determine_baseline(repo, settings)
    assert baseline.mode == "corpus_latest"
    assert baseline.ref_ts == old_ts


def test_baseline_realtime_for_recent_corpus(ctx):
    baseline = determine_baseline(ctx.repo, ctx.settings)
    assert baseline.mode == "realtime"
    assert abs(baseline.ref_ts - int(time.time())) < 60


def test_freshness_estimated_alpha_and_cross_score_formula():
    now = int(time.time())
    assert _freshness(now, False, now) == pytest.approx(1.0)
    assert _freshness(now, True, now) == pytest.approx(0.3)
    cluster = EventCluster(
        doc_ids=[1, 2, 3, 4, 5],
        rep_doc_id=1,
        is_social=True,
        source_ids={"a", "b", "c"},
        source_names={"A", "B", "C"},
        first_published_ts=now,
        latest_published_ts=now,
    )
    expected = 0.6 * (3 - 1) / 4 + 0.4 * math.log1p(5) / math.log1p(20)
    assert _cross_score(cluster) == pytest.approx(expected)
    assert _cross_score(None) == 0.0


def test_missing_raw_interaction_weight_redistribution():
    with_raw = _score_article(cross=1, fresh=1, burst=1, raw=1, local=0)
    without_raw = _score_article(cross=1, fresh=1, burst=1, raw=None, local=0)
    assert with_raw == pytest.approx(95.0)
    assert without_raw == pytest.approx(100.0 * 0.80 / 0.85)
    assert without_raw < with_raw
    assert _score_article(cross=0, fresh=0, burst=0, raw=None, local=0) == 0.0


def test_compute_hotness_persists_and_cluster_hotness_is_max(ctx):
    _baseline, scores = run_hotness_pipeline(ctx.repo, ctx.settings, ctx.snapshot.vectors)
    assert len(scores) == len(ctx.doc_ids)
    rows = ctx.repo.db.query_all(
        "SELECT doc_id, hotness_score, hotness_cross_score, hotness_fresh_score, "
        "hotness_burst_score, hotness_raw_score, hotness_local_score FROM articles"
    )
    for row in rows:
        assert 0.0 <= float(row["hotness_score"]) <= 100.0
        assert row["hotness_cross_score"] is not None
        assert row["hotness_burst_score"] is not None
    clusters = ctx.repo.db.query_all(
        "SELECT cluster_id, hotness_score FROM event_clusters"
    )
    for cluster in clusters:
        members = ctx.repo.get_article_rows_by_clusters([int(cluster["cluster_id"])])
        if members:
            expected = max(float(m["hotness_score"]) for m in members)
            assert float(cluster["hotness_score"]) == pytest.approx(expected, abs=1e-3)


def test_hot_clusters_exclude_estimated_representatives(ctx):
    min_latest = int(time.time()) - 30 * 86400
    rows = ctx.repo.get_hot_clusters(20, min_latest)
    assert rows
    assert all(int(row["published_at_estimated"]) == 0 for row in rows)
