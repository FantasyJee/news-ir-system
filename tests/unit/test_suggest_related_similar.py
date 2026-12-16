"""Trie 自动补齐、PRF 相关搜索、相似新闻跨源优先与阈值提示测试。"""

from __future__ import annotations

import numpy as np

from ir.index.trie import TrieIndex, build_suggest_trie
from ir.search.related import related_queries
from ir.search.semantic_search import title_overlap


def test_trie_suggest_sources_and_memory_hot(tmp_path):
    trie = TrieIndex()
    trie.insert("人工智能", 100, "corpus_term")
    trie.insert("人工智能大模型", 60, "title_phrase")
    trie.insert("人工", 10, "corpus_term")
    trie.insert("人工智能", 5, "history")
    results = trie.suggest("人工", limit=5)
    texts = [text for text, _source in results]
    assert "人工智能" in texts
    assert "人工智能大模型" in texts
    assert dict(results)["人工智能"] == "history"
    trie.add_hot_word("人工智能")
    results = trie.suggest("人工", limit=5)
    assert dict(results)["人工智能"] == "memory_hot"


def test_build_suggest_trie_roundtrip(tmp_path):
    trie = build_suggest_trie(
        tmp_path,
        [("人工智能", 50), ("新能源汽车", 20), ("大运会", 80)],
        [("人工智能大模型", 10)],
        [("大运会开幕式", 3)],
    )
    loaded = TrieIndex.load(tmp_path)
    assert loaded is not None
    texts = [text for text, _ in loaded.suggest("大运", limit=10)]
    assert "大运会" in texts
    assert "大运会开幕式" in texts
    assert [t for t, _ in trie.suggest("大运", limit=10)] == texts


def test_service_suggest_after_search(ctx):
    ctx.service.search("大运会")
    data = ctx.service.suggest("大运", limit=8)
    assert data["suggestions"]
    assert any(item["source"] == "memory_hot" for item in data["suggestions"])
    assert data["elapsed_ms"] >= 0


def test_related_queries_prf_and_fallback(ctx):
    result = ctx.service.search("人工智能")
    assert len(result["related_queries"]) >= 5
    again = related_queries(
        ctx.snapshot.inverted, ctx.repo, "不存在的查询词", [], limit=8
    )
    assert len(again) >= 5
    assert all("不存在" not in item for item in again)


def test_title_overlap():
    assert title_overlap("成都大运会开幕式", "成都大运会开幕式隆重举行") > 0.5
    assert title_overlap("成都大运会", "国际油价震荡") == 0.0


def test_similar_cross_source_and_self_exclusion(ctx):
    vectors = ctx.snapshot.vectors
    base_id = ctx.doc_ids[0]
    row0 = vectors.row_of(base_id)
    row1 = vectors.row_of(ctx.doc_ids[1])
    row2 = vectors.row_of(ctx.doc_ids[2])
    shared = np.zeros(vectors.dim, dtype=np.float32)
    shared[0] = 1.0
    vectors.embeddings[row0] = shared
    vectors.embeddings[row1] = shared
    vectors.embeddings[row2] = shared * 0.93
    result = ctx.service.similar(base_id, limit=5)
    ids = [item["doc_id"] for item in result["items"]]
    assert base_id not in ids
    assert len(ids) >= 2
    base_source = ctx.repo.get_article(base_id)["source_id"]
    first_source = ctx.repo.get_article(ids[0])["source_id"]
    assert first_source != base_source
    assert all(item["relevance_score"] >= ctx.settings.similar_min_score for item in result["items"])


def test_similar_notice_when_fewer_than_three(ctx):
    ctx.settings.similar_min_score = 0.999
    result = ctx.service.similar(ctx.doc_ids[0], limit=5)
    assert result["notice"]
    assert len(result["items"]) < 3


def test_similar_missing_doc_returns_notice(ctx):
    data = ctx.service.similar(99999999)
    assert data["items"] == []
    assert "不存在" in data["notice"]
