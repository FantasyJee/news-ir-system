"""覆盖摘要截断、多词定位、候选缓存更新和相似新闻预筛。"""

from __future__ import annotations

import html
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from ir.index.trie import TrieIndex
from ir.search.related import related_queries
from ir.search.semantic_search import SemanticEngine
from ir.search.snippet import make_snippet, semantic_candidates, title_highlight
from ir.semantic.vector_store import VectorStore


def _plain(marked: str) -> str:
    return html.unescape(marked.replace("<mark>", "").replace("</mark>", ""))


def test_snippet_prefers_multi_term_coverage_over_early_isolated_hit():
    body = "成都。" + "跨城交流活动举行。" * 30 + "成都本周开通地铁新线路。" + "沿线居民出行更便捷。" * 30
    marked = make_snippet("", body, ["成都", "地铁"])
    assert "<mark>成都</mark>" in marked and "<mark>地铁</mark>" in marked
    assert 120 <= len(_plain(marked)) <= 180
    assert marked.startswith("…") and marked.endswith("…")


def test_snippet_preserves_tail_anchor_and_html_entities():
    title = '<img src="x"> & ＡＩ ２０２６'
    marked = title_highlight(title, ["amp", "ＡＩ", "2026", "ai", "gt", "quot"])
    assert _plain(marked) == title
    assert "<img" not in marked and "&amp;" in marked
    assert "<mark>ＡＩ</mark> <mark>２０２６</mark>" in marked
    assert marked.count("<mark>") == 2
    tail = make_snippet("", "甲" * 400 + "结尾命中", ["结尾命中"])
    assert tail.endswith("<mark>结尾命中</mark>")
    assert 120 <= len(_plain(tail)) <= 180


def test_semantic_candidates_and_snippet_share_offsets():
    body = "主题导语。" + "甲" * 400 + "。正文末尾才报道地铁通车。" + "反响热烈。" * 50
    terms = ["地铁", "通车"]
    candidates = semantic_candidates(body, terms)
    assert 1 <= len(candidates) <= 2
    assert all(0 < len(s) <= 128 and s in body for s in candidates)
    assert any("地铁通车" in s for s in candidates)

    def scorer(sentences):
        assert sentences == candidates
        return [float("地铁通车" in s) for s in sentences]

    marked = make_snippet("", body, terms, mode="semantic", semantic_scorer=scorer)
    assert "地铁通车" in _plain(marked)
    assert 120 <= len(_plain(marked)) <= 180
    fallback = make_snippet("", body, terms, mode="semantic", semantic_scorer=lambda _: [])
    assert "地铁通车" in _plain(fallback)


def test_semantic_no_literal_match_retains_lead_and_model_choice():
    body = "今日导语。" + "甲" * 350 + "。当地公共交通部门宣布新线路于本周六正式运营。"
    terms = ["地铁通车"]
    candidates = semantic_candidates(body, terms)
    assert candidates[0] == "今日导语。" and "本周六" in candidates[1]
    marked = make_snippet("", body, terms, mode="semantic", semantic_scorer=lambda _: [0.2, 0.9])
    assert "本周六" in marked
    assert semantic_candidates("短讯。", terms) == []


def test_prefix_cache_is_normalized_bounded_and_refreshed_on_hot_update():
    trie = TrieIndex()
    trie.insert("ＡＩ", 200)
    trie.insert("AI芯片", 10)
    trie.insert("ai模型", 5)
    assert trie.suggest("Ａi", 1) == [("ai芯片", "corpus_term")]
    trie.suggest("ai").clear()  # 返回值不可修改缓存
    assert len(trie.suggest("AI")) == 3
    trie.add_hot_word("ＡＩ模型", boost=10)
    assert trie.suggest("ai", 1) == [("ai模型", "memory_hot")]
    for i in range(20):
        trie.insert(f"ai技术{i}", 30)
    assert len(trie.suggest("AI", 100)) == 10
    assert trie.suggest("AI", 0) == []
    assert trie.suggest("新" * 41) == []


def test_feedback_reuses_rows_prioritizes_shared_title_and_honors_limits():
    index = Mock(total_docs=100)
    index.df.return_value = 2
    repo = Mock()
    repo.get_article_texts.return_value = [{"doc_id": 2, "title": "solar energy", "body": "grid"}]
    prefetched = {1: {"doc_id": 1, "title": "solar energy", "body": "noise " * 60}}
    encode = Mock()
    result = related_queries(
        index, repo, "solar", [1, 2], limit=1, prefetched_rows=prefetched,
        phrase_store=Mock(), query_vector_factory=encode,
    )
    assert result == ["energy"]
    repo.get_article_texts.assert_called_once_with([2])
    encode.assert_not_called()
    repo.get_titles_since.assert_not_called()


def test_related_dedup_before_fallback_and_hot_cache_refresh(ctx, monkeypatch):
    store = Mock()
    store.nearest.return_value = [
        ("AI", 1.0), ("ＡＩ", 0.9), ("大 运会", 0.8), ("大运会", 0.7), ("人工智能", 0.6)
    ]
    read = Mock(wraps=ctx.repo.get_titles_since)
    monkeypatch.setattr(ctx.repo, "get_titles_since", read)

    def run(ts):
        return related_queries(
            ctx.snapshot.inverted, ctx.repo, "ai", [],
            phrase_store=store, query_vector=np.ones(4), baseline_ts=ts,
        )

    first = run(123)
    assert len(first) >= 5
    assert len(first) == len({"".join(s.split()) for s in first})
    assert "ＡＩ" not in first and "AI" not in first
    assert run(123) == first
    read.assert_called_once()
    run(124)
    assert read.call_count == 2


def test_similar_uses_projected_titles_and_keeps_below_cosine_threshold():
    # 仅凭余弦 0.45 看似不足，但加上完全一致的标题后，综合分 0.56 达标。
    vectors = VectorStore(np.array([[1, 0], [0.45, 0.89], [0.40, 0.92]]), [1, 2, 3])
    repo = Mock()
    repo.get_article.return_value = {"title": "成都大运会举行", "source_id": "sina"}
    repo.get_title_sources.return_value = [
        {"doc_id": 2, "title": "成都大运会举行", "source_id": "cctv"},
    ]
    engine = SemanticEngine(
        SimpleNamespace(vectors=vectors), repo,
        SimpleNamespace(similar_min_score=0.55, semantic_max_candidates=50),
    )
    result = engine.similar(1)
    assert [item["doc_id"] for item in result["candidates"]] == [2]
    repo.get_title_sources.assert_called_once_with([2])
    repo.get_articles_by_ids.assert_not_called()
