"""倒排压缩、跳表交集、位置短语与 BM25F / VSM 评分单元测试。"""

from __future__ import annotations

from ir.index.compression import (
    compression_ratio,
    decode_positions,
    decode_postings,
    encode_positions,
    encode_postings,
    gap_decode,
    gap_encode,
    vb_decode_at,
    vb_encode_number,
)
from ir.index.postings import find_phrase_positions, skip_intersection
from ir.search.scoring import bm25f_scores, vsm_scores


def test_vb_roundtrip_all_sizes():
    for n in [0, 1, 127, 128, 255, 300, 16384, 10_000_000]:
        data = vb_encode_number(n)
        value, offset = vb_decode_at(data, 0)
        assert value == n
        assert offset == len(data)


def test_gap_roundtrip_and_compression_ratio():
    numbers = [3, 7, 20, 21, 1000, 1001, 10_000]
    encoded = gap_encode(numbers)
    assert gap_decode(encoded, len(numbers)) == numbers
    assert compression_ratio(100, len(encoded)) > 1


def test_posting_encoding_roundtrip_with_skip_checkpoints():
    from ir.index.compression import Posting

    postings = [Posting(i * 3, i % 4, i % 7) for i in range(1, 200)]
    blob, raw_size = encode_postings(postings)
    decoded = decode_postings(blob)
    assert decoded == postings
    assert raw_size == len(postings) * 12
    assert len(blob) < raw_size


def test_position_encoding_roundtrip():
    from ir.index.compression import DocPositions

    entries = [DocPositions(i, tuple(range(0, i, 2))) for i in range(1, 80)]
    blob, raw = encode_positions(entries)
    decoded = decode_positions(blob)
    assert decoded == entries
    assert len(blob) < raw


def test_skip_intersection_matches_naive():
    a = list(range(0, 1000, 3))
    b = list(range(0, 1000, 5))
    assert skip_intersection(a, b) == sorted(set(a) & set(b))
    assert skip_intersection([], a) == []


def test_phrase_positions_require_adjacency():
    positions = {"人工": [1, 5], "智能": [2, 9], "发展": [3, 10]}
    assert find_phrase_positions(positions, ["人工", "智能", "发展"]) == [1]
    assert find_phrase_positions(positions, ["智能", "发展"]) == [2, 9]


def test_bm25f_title_weight_beats_body_only(tmp_path):
    settings, repo, manager = _mini_index(tmp_path, include_title_doc=True)
    snapshot = manager.snapshot
    assert snapshot is not None
    scores = bm25f_scores(snapshot.inverted, ["人工智能"])
    rows = {int(r["doc_id"]): r for r in repo.db.query_all("SELECT doc_id, title FROM articles")}
    title_doc = next(d for d, r in rows.items() if "人工智能" in r["title"])
    body_doc = next(d for d, r in rows.items() if "人工智能" not in r["title"])
    assert scores[title_doc] > scores[body_doc]


def test_vsm_scores_are_normalized(tmp_path):
    _settings, _repo, manager = _mini_index(tmp_path, include_title_doc=True)
    scores = vsm_scores(manager.snapshot.inverted, ["人工智能"])
    assert scores
    assert all(0.0 < score <= 1.0 + 1e-6 for score in scores.values())


def test_incremental_build_merges_only_unindexed_docs(tmp_path):
    """增量构建仅对未入索引文章分词，并与旧主索引合并生成新版本。"""

    import time

    from ir.config import Settings
    from ir.crawler.dedup import canonicalize_url, simhash64
    from ir.index.builder import IndexBuilder
    from ir.index.snapshot import EngineManager
    from ir.semantic.embedder import HashEmbedder
    from ir.storage.db import Database
    from ir.storage.repository import Repository
    from ir.text.analyzer import analyze_document, tokenize

    settings = Settings(
        ir_data_dir=tmp_path / "incremental",
        index_block_size=2,
        hotness_min_social_events=1,
    )
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    repo = Repository(db)
    repo.ensure_sources()
    now = int(time.time())
    counter = {"n": 0}

    def make_doc(title: str, body: str) -> dict:
        i = counter["n"]
        counter["n"] += 1
        analysis = analyze_document(title, body)
        return {
            "url": f"https://example.com/incr/{i}",
            "url_canonical": canonicalize_url(f"https://example.com/incr/{i}"),
            "source_id": "chinanews",
            "source_name": "中新网",
            "title": title,
            "body": body,
            "category": "科技",
            "raw_channel": "科技",
            "is_social": 0,
            "published_at": "2026-12-04T10:00:00+08:00",
            "published_ts": now - i * 60,
            "published_at_estimated": 0,
            "crawled_at": "2026-12-04T10:00:00+08:00",
            "crawled_ts": now - i * 60,
            "content_simhash": simhash64(title + body),
            "raw_views": None,
            "raw_comments": None,
            "raw_likes": None,
            "raw_shares": None,
            "title_len": analysis.title_len,
            "body_len": analysis.body_len,
        }

    repo.insert_articles(
        [
            make_doc("人工智能取得突破", "人工智能技术持续发展，人工智能应用不断落地。"),
            make_doc("城市天气新闻", "今天城市天气晴朗，市民外出活动增多。"),
        ]
    )
    builder = IndexBuilder(settings, repo, embedder=HashEmbedder(settings.embedding_dim))
    first = builder.build(run_hotness=False)
    first_dir = settings.index_dir / first.version
    first_stats = (first_dir / "doc_stats.bin").read_bytes()
    first_postings = (first_dir / "postings.vb").read_bytes()

    repo.insert_articles(
        [
            make_doc("量子计算研究进展", "量子计算研究取得突破，科研团队完成实验验证。"),
            make_doc("地铁新线路开通", "城市地铁新线路今日开通，沿线居民出行更加便利。"),
        ]
    )
    new_term = tokenize("量子计算研究取得突破")[0]

    second = builder.build(incremental=True, run_hotness=False)
    assert second.version != first.version
    assert second.doc_count == 4
    assert second.manifest["incremental"] is True
    assert second.manifest["new_docs"] == 2
    assert second.manifest["base_version"] == first.version

    # 旧版本目录保持不可变
    assert (first_dir / "doc_stats.bin").read_bytes() == first_stats
    assert (first_dir / "postings.vb").read_bytes() == first_postings

    manager = EngineManager(settings)
    snapshot = manager.load_current()
    assert snapshot is not None
    assert snapshot.total_docs == 4
    assert snapshot.inverted.df(new_term) > 0
    assert first.manifest["total_docs"] == 2
    assert repo.count_unindexed() == 0

    # 无新增文章时复用现有索引文件生成派生快照，不再重复分词
    third = builder.build(incremental=True, run_hotness=False)
    assert third.manifest.get("derived_from") == second.version
    assert third.doc_count == 4


def _mini_index(tmp_path, include_title_doc=True):
    import time

    from ir.config import Settings
    from ir.crawler.dedup import canonicalize_url, simhash64
    from ir.index.builder import IndexBuilder
    from ir.index.snapshot import EngineManager
    from ir.semantic.embedder import HashEmbedder
    from ir.storage.db import Database
    from ir.storage.repository import Repository
    from ir.text.analyzer import analyze_document

    settings = Settings(
        ir_data_dir=tmp_path / "mini", hotness_min_social_events=1, index_block_size=2
    )
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    repo = Repository(db)
    now = int(time.time())
    docs = []
    titles = ["人工智能突破", "普通新闻标题"] if include_title_doc else ["普通新闻标题"]
    bodies = [
        "这是一篇关于产业升级的正文，内容与查询词没有直接关系。",
        "这是一篇讨论人工智能的正文，人工智能技术持续发展，人工智能应用不断落地。",
    ]
    for i, (title, body) in enumerate(zip(titles, bodies)):
        analysis = analyze_document(title, body)
        docs.append(
            {
                "url": f"https://example.com/mini/{i}",
                "url_canonical": canonicalize_url(f"https://example.com/mini/{i}"),
                "source_id": "chinanews",
                "source_name": "中新网",
                "title": title,
                "body": body,
                "category": "科技",
                "raw_channel": "科技",
                "is_social": 0,
                "published_at": "2026-12-04T10:00:00+08:00",
                "published_ts": now - i * 60,
                "published_at_estimated": 0,
                "crawled_at": "2026-12-04T10:00:00+08:00",
                "crawled_ts": now,
                "content_simhash": simhash64(title + body),
                "raw_views": None,
                "raw_comments": None,
                "raw_likes": None,
                "raw_shares": None,
                "title_len": analysis.title_len,
                "body_len": analysis.body_len,
            }
        )
    repo.insert_articles(docs)
    builder = IndexBuilder(settings, repo, embedder=HashEmbedder(settings.embedding_dim))
    builder.build(run_hotness=False)
    manager = EngineManager(settings)
    manager.load_current()
    return settings, repo, manager
