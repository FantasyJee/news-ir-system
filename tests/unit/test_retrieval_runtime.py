"""召回缓存、精排、通配符与索引切换的回归测试。"""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np

from ir.search.keyword import KeywordEngine
from ir.search.runtime import SentenceCache
from ir.search.semantic_search import SemanticEngine
from ir.semantic.vector_store import VectorStore


def test_reuse_across_sort_and_page_but_isolate_filters_and_reload(ctx, monkeypatch):
    calls = []
    original = KeywordEngine.search

    def counted(engine, *args, **kwargs):
        calls.append(engine.index)
        return original(engine, *args, **kwargs)

    monkeypatch.setattr(KeywordEngine, "search", counted)
    svc = ctx.service
    first = svc.search("大运会", page_size=1)
    first["expanded_terms"].clear()
    second = svc.search("大运会", page_size=1, page=2)
    assert second["expanded_terms"] and first["items"][0]["doc_id"] != second["items"][0]["doc_id"]
    assert svc.search("大运会", sort="hotness")["total"] == 3
    assert svc.search("大运会", sort="time")["total"] == 3
    assert len(calls) == 1
    assert svc.search("大运会", source="sina")["total"] == 1
    assert svc.search("大运会", scorer="vsm")["total"] == 3
    assert svc.search("大运会", category="科技")["total"] == 0
    ctx.manager.reload()
    assert svc.search("大运会")["total"] == 3
    assert calls[-1] is not calls[0]
    assert dict(ctx.repo.get_query_logs())["大运会"] == 7


def test_parallel_pages_match_serial_order(ctx):
    service = ctx.service
    def ids(sort):
        return [r["doc_id"] for r in service.search("大运会 OR 人工智能", sort=sort)["items"]]
    orders = ["time", "relevance", "hotness"] * 4
    with ThreadPoolExecutor(max_workers=3) as workers:
        observed = list(workers.map(ids, orders))
    assert observed == [ids(s) for s in orders]


def test_full_width_query_and_negation(ctx):
    search = ctx.service.search
    assert search("成？大运会", mode="wildcard")["total"] == 3
    assert search("人工智能＊", mode="wildcard")["total"] >= 2
    assert search("“大运会开幕式”")["total"] == 2
    assert search("（大运会 OR 人工智能） AND NOT 志愿者")["total"] == 4
    assert search("大运会", category="科技")["items"] == []
    negative = search("NOT 人工智能", source="cctv")
    assert negative["total"] == 1
    assert "<mark>" not in negative["items"][0]["snippet"]


def test_phrase_verification_retains_older_documents():
    batches = []
    def get_article_texts(ids):
        batches.append(len(ids))
        return [dict(doc_id=i, title="目标短语" if i in (1, 5101) else "", body="") for i in ids]
    engine = KeywordEngine(None, SimpleNamespace(get_article_texts=get_article_texts))
    assert engine._verify_phrase_candidates("目标短语", set(range(1, 5102))) == {1, 5101}
    assert max(batches) <= 900


def test_filtered_semantics_and_boundary_ties():
    vecs = VectorStore(np.array([[1., 0.]] * 5 + [[0., 1.]]), [6, 2, 3, 5, 8, 11])
    query = np.array([1., 0.])
    assert vecs.search(query, top_k=2) == [(8, 1.), (6, 1.)]
    mask = np.array([False, True, True, True, False, True])
    assert vecs.search(query, allowed_rows=mask, min_score=.5) == [(5, 1.), (3, 1.), (2, 1.)]
    assert vecs.search(query, top_k=0) == []


def test_semantic_rerank_uses_evidence_without_changing_recall(ctx):
    engine = SemanticEngine(ctx.snapshot, ctx.repo, ctx.settings, ctx.embedder)
    old = [(ctx.doc_ids[0], 0.6), (ctx.doc_ids[3], 0.599)]
    revised = engine._rerank("人工智能大模型", old)
    assert revised[0][0] == ctx.doc_ids[3]
    assert {i for i, _ in old} == {i for i, _ in revised}
    assert all(dict(old)[i] <= score <= 1.0 for i, score in revised)


def test_batch_sentence_cache_uses_fresh_query_vector():
    calls = []
    def encode(sentences):
        calls.append(sentences)
        return np.array([[1., 0.] if s == "甲" else [0., 1.] for s in sentences])
    encoder = SimpleNamespace(encode=encode)
    cache = SentenceCache()
    first = cache.scorer(encoder, np.array([1., 0.]), ["甲", "乙", "甲"])
    second = cache.scorer(encoder, np.array([0., 1.]), ["甲", "乙"])
    assert first(["甲", "乙"]) == [1., 0.]
    assert second(["甲", "乙"]) == [0., 1.]
    assert calls == [["甲", "乙"]]

