"""US4 检索辅助接口集成：自动补齐与相似新闻契约。"""

from __future__ import annotations

import httpx
import pytest

from ir.web.app import create_app

SUGGEST_SOURCES = {"corpus_term", "title_phrase", "history", "memory_hot"}


def _app(ctx):
    return create_app(ctx.settings, embedder=ctx.embedder)


async def _get(app, path: str, **params):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


@pytest.mark.asyncio
async def test_suggest_contract(ctx):
    app = _app(ctx)
    response = await _get(app, "/api/v1/suggest", q="大运", limit=8)
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "大运"
    assert data["suggestions"]
    assert len(data["suggestions"]) <= 10
    assert data["elapsed_ms"] >= 0
    for item in data["suggestions"]:
        assert item["text"]
        assert item["source"] in SUGGEST_SOURCES
    assert any("大运会" == item["text"] for item in data["suggestions"])


@pytest.mark.asyncio
async def test_suggest_limit_and_empty_prefix(ctx):
    app = _app(ctx)
    limited = (await _get(app, "/api/v1/suggest", q="大运", limit=100)).json()
    assert len(limited["suggestions"]) <= 10

    empty = await _get(app, "/api/v1/suggest", q="   ")
    assert empty.status_code == 400
    assert empty.json()["code"] == "MISSING_QUERY"

    too_long = await _get(app, "/api/v1/suggest", q="新" * 51)
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "QUERY_TOO_LONG"


@pytest.mark.asyncio
async def test_similar_contract_and_notice(ctx):
    app = _app(ctx)
    doc_id = ctx.doc_ids[0]
    response = await _get(app, f"/api/v1/articles/{doc_id}/similar", limit=5)
    assert response.status_code == 200
    data = response.json()
    assert data["doc_id"] == doc_id
    assert data["min_similarity"] == pytest.approx(ctx.settings.similar_min_score)
    assert data["elapsed_ms"] >= 0
    assert len(data["items"]) <= 5
    if len(data["items"]) < 3:
        assert data["notice"] == "暂无更多高度相似报道"
    else:
        assert data["notice"] is None
    for item in data["items"]:
        assert item["doc_id"] != doc_id
        assert set(item) >= {
            "doc_id",
            "title",
            "title_highlight",
            "snippet",
            "source_id",
            "source_name",
            "published_at",
            "relevance_score",
            "url",
        }


@pytest.mark.asyncio
async def test_similar_missing_article_404(ctx):
    response = await _get(_app(ctx), "/api/v1/articles/999999/similar")
    assert response.status_code == 404
    assert response.json()["code"] == "ARTICLE_NOT_FOUND"
